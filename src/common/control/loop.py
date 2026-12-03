"""主控制循环：事件/实测驱动的流级重路由（epoch 状态机）。

设计要点（见 `docs/baseline/传统基线选路方案.md` §5.6-§5.9）：

**一个 epoch = 一次冻结快照 + 一次规划 + 一个下发批 + 一次校验。**

1. **触发**（两条路径，都经过合窗）：
   - **事件触发（边沿）**：只认可行动事件（链路状态/参数变化、节点上下线、业务状态变为
     非 running），**忽略自己下发产生的 `service_state_changed(pathChanged=true, status=running)`**，
     否则 POST → 事件 → 重规划 → POST 会自激成死循环（过滤见 `events.py`）；
   - **对账触发（水平，方案 1）**：每 `reconcile_interval_s` 查一次 running 业务列表，凡是
     「running 但尚未被规划过」的 flow（新业务、启动顺序导致漏规划、进程重启后的存量业务）
     都触发一次规划。不依赖事件是否到达或是否被跳过。
   - **安静窗口（方案 2）**：running 业务集合变化后，必须连续静止 `running_settle_s` 才规划，
     避免在业务陆续启动时规划。running 为空时不判收敛，继续等待。
   事件成簇到达时先合窗（`event_coalesce_s`）再规划，避免一条事件簇触发多次全量规划。
2. **规划是纯函数、下发是增量**：同一快照重算结果完全一致（快照见 `snapshot.py`）；
   下发闸门（修复 / Δmin）见 `dispatch_gate.py`，只有「路径失效」（修复）或
   「加权达标数增益 ≥ `min_gain_threshold`」才下发，其余一律不动。
3. **批内不重算**：批是一次计划的执行，中途重算等于换计划、把瞬态无限延长。
   批内若收到新的可行动事件，直接中止剩余下发并用新快照重开 epoch。
4. **批后静置 + 校验**：`batch_settle_s` 后按多个 1s 窗投票，比较「预测达标」与
   「实测达标」；失配的路径进惩罚集（下一轮候选剔除），纠正轮数有上限
   （`corrective_round_limit`），裁决逻辑见 `verifier.py`。
5. **静默期**：收敛后只做低频心跳（`heartbeat_interval_s`），且只对**上一轮预测达标**
   的 flow 检查 —— 物理上救不回来的 flow（F1/F2）不参与判据，否则永远不收敛。

**本文件只保留「相位状态机 + epoch 编排」**；其余各有归属：

| 关注点 | 归属 |
|---|---|
| 感知（事件流 / 冻结快照） | `perception/events.py`、`perception/snapshot.py` |
| 触发标志与计时（合窗 / 心跳 / 强制） | `control/triggers.py::TriggerTracker` |
| 对账与安静窗口 | `control/reconcile.py::ReconcileTracker` |
| 下发批执行（防抖 / 中止 / 方向 / POST） | `control/dispatcher.py::BatchDispatcher` |
| 下发闸门 | `control/dispatch_gate.py` |
| 实测校验与惩罚集 | `control/verifier.py` |
| 规划 | `algorithms/flow/planner.py` |
"""
from __future__ import annotations

import logging
import time
from enum import Enum
from typing import Callable

from common.algorithms.flow.planner import FlowPlan, PlanConfig, plan, predicted_compliance
from common.algorithms.topology.capacity import capacity_map, installed_load
from common.algorithms.topology.graph import link_endpoints
from common.control.config import (
    ConvergenceConfig,
    DispatchConfig,
    OrchestratorConfig,
    PerceptionConfig,
    StartupConfig,
)
from common.control.dispatcher import BatchDispatcher, oriented_path
from common.control.dispatch_gate import DispatchBatch, build_dispatch_batch
from common.control.reconcile import ReconcileTracker
from common.control.triggers import TriggerTracker
from common.control.verifier import PathVerifier
from common.modeling.flow import FlowKey, service_is_test
from common.observability.flow_report import flow_plan_report, flow_state_report
from common.observability.link_report import link_load_report, link_load_summary
from common.perception.events import EventSource
from common.perception.snapshot import NetworkSnapshot, SnapshotSource
from common.simulator.client import SimulatorClient

log = logging.getLogger("reroute_loop")

__all__ = [
    "ConvergenceConfig",
    "DispatchConfig",
    "Orchestrator",
    "OrchestratorConfig",
    "PerceptionConfig",
    "Phase",
    "StartupConfig",
    "Trigger",
    "oriented_path",
]


class Phase(Enum):
    IDLE = "idle"            # 静默：等事件 / 等心跳
    SETTLING = "settling"    # 批已下发，等数据面稳定
    VERIFYING = "verifying"  # 采样比较「预测 vs 实测」


class Trigger(Enum):
    """IDLE 阶段开新 epoch 的触发原因（判定顺序即优先级）。"""

    FORCED = "forced"        # 显式 force / 批内被新事件中止
    EVENT = "event"          # 可行动事件合窗到期
    RECONCILE = "reconcile"  # 对账：running 但未规划的 flow
    HEARTBEAT = "heartbeat"  # 静默期心跳命中实测违约


def _measured_of(services: list) -> tuple[int, int]:
    """一组业务的实测达标计数 (达标数, 有实测数据的业务数)。

    没有实测数据（`actual` 为空或 `qos_meet` 未给出）的不计入分母。
    """
    met = total = 0
    for service in services:
        actual = getattr(service, "actual", None)
        if actual is None or actual.qos_meet is None:
            continue
        total += 1
        met += 1 if actual.qos_meet else 0
    return met, total


class Orchestrator:
    """epoch 状态机：IDLE（触发）→ SETTLING（静置）→ VERIFYING（校验）→ …"""

    def __init__(
        self,
        client: SimulatorClient,
        config: OrchestratorConfig,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.client = client
        self.config = config
        self._clock = clock
        self._sleep = sleep
        # —— 感知与裁决组件（各自持有自己的状态）——
        self.events = EventSource(
            client,
            page_limit=config.perception.event_page_limit,
            skip_history=config.perception.skip_history,
        )
        self.snapshots = SnapshotSource(
            client,
            excluded_link_ids=config.perception.excluded_link_ids,
            excluded_node_ids=config.perception.excluded_node_ids,
        )
        self.verifier = PathVerifier(
            client,
            window_count=config.convergence.verify_window_count,
            required_votes=config.convergence.verify_required_votes,
            corrective_round_limit=config.convergence.corrective_round_limit,
        )
        # —— 协作对象（各自状态自持）——
        self.triggers = TriggerTracker(
            coalesce_s=config.convergence.event_coalesce_s,
            heartbeat_interval_s=config.convergence.heartbeat_interval_s,
        )
        self.reconcile = ReconcileTracker(
            self.snapshots,
            interval_s=config.startup.reconcile_interval_s,
            settle_s=config.startup.running_settle_s,
        )
        self.dispatcher = BatchDispatcher(
            client,
            self.events,
            min_switch_interval_s=config.dispatch.min_switch_interval_s,
            pace_s=config.dispatch.batch_pace_s,
            clock=clock,
            sleep=sleep,
            on_abort=self.triggers.request_epoch,
        )
        # —— 状态机 ——
        self.phase = Phase.IDLE
        self._settle_deadline = 0.0
        self.batch_count = 0

    # ------------------------------------------------------------------ 主循环
    def step(self, force: bool = False) -> int:
        """推进一次状态机；返回本次下发的 POST 条数（0 = 未动网）。"""
        actionable = self.events.poll_actionable()
        now = self._clock()
        if actionable:
            self.triggers.note_actionable(now)
            if self.phase is Phase.SETTLING:
                log.warning(
                    "静置期内收到 %d 个可行动事件，中止本批并重开 epoch", len(actionable),
                )
                self.phase = Phase.IDLE
                self.triggers.request_epoch()
                return 0

        self.reconcile.observe(now)

        if self.phase is Phase.SETTLING:
            if now < self._settle_deadline:
                return 0
            self.phase = Phase.VERIFYING
            self.verifier.begin_round(now)

        if self.phase is Phase.VERIFYING:
            return self._verify(now)

        # IDLE：决定要不要开新 epoch
        trigger = self._epoch_trigger(now, force)
        if trigger is None:
            return 0
        return self._start_epoch(trigger)

    # ------------------------------------------------------------------ 触发判定
    def _epoch_trigger(self, now: float, force: bool) -> Trigger | None:
        """IDLE 阶段的触发判定：返回触发原因（None = 本轮不动网）。

        判定顺序即优先级：**强制 > 事件合窗 > 对账 > 心跳**。

        心跳分支在此**更新心跳计时并做一次实测探测**（无论是否命中违规）——
        心跳是「按间隔探测」，不是「命中才探测」。
        """
        if force or self.triggers.force_epoch:
            return Trigger.FORCED
        if self.triggers.event_ready(now):
            return Trigger.EVENT
        if (self.reconcile.due(now)
                and now - self.triggers.last_actionable >= self.config.convergence.event_coalesce_s):
            return Trigger.RECONCILE
        if self.triggers.heartbeat_due(now):
            if self.verifier.heartbeat_violation():
                return Trigger.HEARTBEAT
        return None

    def _start_epoch(self, trigger: Trigger) -> int:
        """按触发原因开一个新 epoch（先清理该触发对应的状态，再跑 epoch）。"""
        if trigger is Trigger.FORCED:
            log.info("强制开新 epoch")
            self.triggers.consume_force()
            self.triggers.clear_pending()
            # 纠正轮状态沿用（上一轮校验要求纠正）
            return self._run_epoch(corrective=self.verifier.corrective_pending)
        if trigger is Trigger.EVENT:
            log.info("事件合窗命中：%d 个可行动事件，开新 epoch", len(self.events.poll_actionable()))
            self.triggers.clear_pending()
            self.verifier.reset_correction()
            return self._run_epoch()
        if trigger is Trigger.RECONCILE:
            log.info(
                "对账命中：%d 条 running flow 尚未规划，开新 epoch",
                len(self.reconcile.uncovered_flows()),
            )
            self.verifier.reset_correction()
            return self._run_epoch()
        # Trigger.HEARTBEAT
        log.info("心跳命中：上一轮预测达标的 flow 出现实测违约，开新 epoch")
        self.verifier.reset_correction()
        return self._run_epoch()

    def run(self) -> None:
        log.info("reroute_loop 启动，轮询间隔 %.1fs", self.config.perception.poll_interval_s)
        # 不做启动时的强制首轮规划：业务可能尚未 running，首轮会规划空集并误判收敛。
        # 首轮由对账触发（见 `ReconcileTracker.due`）：业务 running 且集合静止后才规划。
        while True:
            try:
                self.step()
            except KeyboardInterrupt:
                log.info("收到中断，退出")
                break
            except Exception as e:  # noqa: BLE001
                log.error("step 异常: %s", e)
            self._sleep(self.config.perception.poll_interval_s)

    # ------------------------------------------------------------------ epoch
    def _run_epoch(self, corrective: bool = False) -> int:
        """冻结快照 → 规划 → 过闸门 → 下发批（可能为空 = 收敛，不动网）。"""
        if self.batch_count >= self.config.dispatch.max_batches_per_run:
            log.warning(
                "已达全场批次预算 %d，停止主动优化（仅保留事件触发的修复）",
                self.config.dispatch.max_batches_per_run,
            )
            return 0

        snapshot = self.snapshots.fetch()
        self._log_snapshot(snapshot)
        self.reconcile.mark_planned(snapshot.flows)
        self.verifier.set_test_scope(snapshot.test_service_flow)
        plans, predicted, batch = self._plan_batch(snapshot, corrective)

        if not batch.entries:
            log.info(
                "epoch 收敛：changed=%d repair=%d Δscore=%.1f (Δmin=%.1f)，不下发",
                len(batch.changed), len(batch.repairs), batch.score_gain,
                self.config.dispatch.min_gain_threshold,
            )
            self.phase = Phase.IDLE
            return 0

        applied, applied_keys = self.dispatcher.dispatch(
            batch, snapshot.graph, snapshot.current_paths,
        )
        if applied == 0:
            self.phase = Phase.IDLE
            return 0

        self.verifier.record_dispatch(plans, predicted, applied_keys)
        self.batch_count += 1
        self.phase = Phase.SETTLING
        self._settle_deadline = self._clock() + self.config.convergence.batch_settle_s
        log.info(
            "epoch 下发 %d/%d 条 flow（repair=%d, Δscore=%.1f），静置 %.1fs 后校验",
            applied, len(batch.entries), len(batch.repairs), batch.score_gain,
            self.config.convergence.batch_settle_s,
        )
        return applied

    def _plan_batch(
        self, snapshot: NetworkSnapshot, corrective: bool,
    ) -> tuple[dict[FlowKey, FlowPlan], dict[FlowKey, bool], DispatchBatch]:
        """规划 + 过闸门 → (plans, predicted, batch)。

        规划是纯函数（同一快照重算同结果）；下发是增量——闸门在
        `dispatch_gate.build_dispatch_batch`。
        """
        plan_config = PlanConfig(
            candidate_path_count=self.config.perception.candidate_path_count,
            bandwidth_headroom=self.config.perception.bandwidth_headroom,
            link_cost_weights=self.config.perception.link_cost_weights,
            excluded_paths=self.verifier.penalized_paths,
        )
        plans = plan(
            snapshot.flows, snapshot.graph, plan_config, snapshot.primary_access,
        )
        predicted = predicted_compliance(plans, snapshot.graph, plan_config)
        self._log_plan(plans, predicted)
        batch = build_dispatch_batch(
            plans, snapshot.current_paths, snapshot.graph, plan_config,
            min_gain=self.config.dispatch.min_gain_threshold,
            restrict_to_keys=set(self.verifier.penalized_paths) if corrective else None,
        )
        return plans, predicted, batch

    # ------------------------------------------------------------------ 日志
    def _log_snapshot(self, snapshot: NetworkSnapshot) -> None:
        """epoch 开始：把「仿真器现状」逐 flow 落到日志。

        每行含：flow 键、service 清单（**含 test / background 标记**与优先级）、
        现状路径、实测达标 n-of-m。
        """
        services = [s for svcs in snapshot.flows.values() for s in svcs]
        test_count = sum(1 for s in services if service_is_test(s))
        log.info(
            "epoch 快照：flow=%d 业务=%d（test=%d background=%d）",
            len(snapshot.flows), len(services), test_count, len(services) - test_count,
            extra={
                "epoch_flow_count": len(snapshot.flows),
                "epoch_service_count": len(services),
                "epoch_test_service_count": test_count,
                "epoch_background_service_count": len(services) - test_count,
            },
        )
        for key in sorted(snapshot.flows):
            svcs = snapshot.flows[key]
            report = flow_state_report(
                key,
                [
                    {
                        "id": s.service_id,
                        "kind": "test" if service_is_test(s) else "background",
                        "priority": s.priority,
                    }
                    for s in svcs
                ],
                snapshot.current_paths.get(key, []),
                _measured_of(svcs),
            )
            log.info(report.line, extra=report.extra)

        self._log_link_load(snapshot)

    def _log_link_load(self, snapshot: NetworkSnapshot) -> None:
        """epoch 开始：逐链路打「带宽 + 现状占用」。

        **占用口径**：各 flow 的**需求带宽之和**按方向累加到**已装路径**上
        （与容量账本 `directional_demand` 同口径，见
        `common/algorithms/topology/capacity.py::installed_load`）——
        是**模型占用**，不是实测吞吐（公开 API 不提供链路级实测流量）。

        链路**全双工**：两个方向是独立令牌桶，各自与带宽比较，**不相加**；
        占用 > 带宽即「超容」（对应节点级接入链路的容量墙）。

        现状路径失效（链路已断/不连续）的 flow 直接跳过，不算负载。
        """
        graph = snapshot.graph
        load = installed_load(snapshot.flows, snapshot.current_paths, graph)
        capacity = capacity_map(graph)
        link_types = {
            link_id: data.get("link_type", "?")
            for _u, _v, link_id, data in graph.edges(keys=True, data=True)
        }

        reports = []
        over_capacity: list[dict] = []
        used_count = 0
        max_util = 0.0
        max_util_link = ""
        for link_id in sorted(capacity):
            end_a, end_b = link_endpoints(graph, link_id)
            bandwidth = capacity[link_id]
            load_ab = load.load_of(link_id, end_a, end_b)
            load_ba = load.load_of(link_id, end_b, end_a)
            if load_ab or load_ba:
                used_count += 1
            reports.append(link_load_report(
                link_id, link_types.get(link_id, "?"), end_a, end_b, bandwidth,
                load_ab, load_ba, load.flow_counts.get(link_id, 0),
            ))
            for direction, value in ((f"{end_a}→{end_b}", load_ab),
                                     (f"{end_b}→{end_a}", load_ba)):
                if bandwidth <= 0:
                    continue
                util = value / bandwidth
                if util > 1.0:
                    over_capacity.append(
                        {"link_id": link_id, "direction": direction, "util": util},
                    )
                if util > max_util:
                    max_util = util
                    max_util_link = f"{link_id} {direction}"

        summary = link_load_summary(
            len(capacity), used_count, over_capacity, max_util, max_util_link,
        )
        log.info(summary.line, extra=summary.extra)
        for report in reports:
            log.info(report.line, extra=report.extra)

    def _log_plan(
        self, plans: dict[FlowKey, FlowPlan], predicted: dict[FlowKey, bool],
    ) -> None:
        """规划完成：分类分布 + 逐 flow 的决策结果。"""
        class_counts: dict[str, int] = {}
        for plan_item in plans.values():
            name = plan_item.flow_class.value
            class_counts[name] = class_counts.get(name, 0) + 1
        ok = sum(1 for value in predicted.values() if value)
        log.info(
            "规划完成：flow=%d 预测达标=%d 分类分布=%s",
            len(plans), ok, class_counts,
            extra={
                "plan_flow_count": len(plans),
                "plan_predicted_ok": ok,
                "plan_class_counts": class_counts,
            },
        )
        for key in sorted(plans):
            plan_item = plans[key]
            report = flow_plan_report(
                key,
                plan_item.flow_class.value,
                plan_item.weight,
                len(plan_item.candidates),
                plan_item.path,
                predicted.get(key, False),
                plan_item.degraded,
            )
            log.info(report.line, extra=report.extra)

    # ------------------------------------------------------------------ 校验
    def _verify(self, now: float) -> int:
        """采样期满则裁决：失配进惩罚集并（有轮次时）重开纠正 epoch。"""
        outcome = self.verifier.verify(now)
        if outcome is None:
            return 0
        self.phase = Phase.IDLE
        if outcome.corrective_round:
            self.triggers.request_epoch()
            log.info(
                "校验失配 %d 个 flow（%s），进入第 %d 轮纠正",
                len(outcome.mismatches), outcome.mismatches, outcome.corrective_round,
            )
            return 0
        if outcome.mismatches:
            log.warning(
                "校验失配 %d 个 flow（%s）但已达纠正上限，收敛为 best-effort",
                len(outcome.mismatches), outcome.mismatches,
            )
        else:
            log.info("epoch 完成：实测与预测一致")
        return 0
