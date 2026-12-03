"""下发批执行：防抖 → 批内中止探测 → 方向修正 → POST → 节流。

**批内不重算**：一批是一次计划的执行，中途重算等于换计划、把瞬态无限延长。
批内若收到新的可行动事件，直接中止剩余下发，并通过 `on_abort` 回调让上层
重开 epoch（用新快照重规划）。

**方向修正**：flow_key 是**无序**端点对，而仿真器按**提交业务自身**的
src→dst 存路径 → 若该业务的 src 不是 `flow_key[0]`，路径要反着发。
"""
from __future__ import annotations

import logging
import time
from typing import Callable

import networkx as nx

from common.control.dispatch_gate import DispatchBatch
from common.modeling.flow import FlowKey
from common.observability.flow_report import dispatch_report
from common.perception.events import EventSource
from common.simulator.client import SimulatorClient
from common.simulator.executor import PathExecutor

log = logging.getLogger("reroute_loop.dispatcher")


def oriented_path(path: list[str], src_node_id: str, flow_key: FlowKey) -> list[str]:
    """把路径摆成「业务自身的 src→dst」方向。

    flow_key 是**无序**端点对（字典序小的在前），而仿真器按**提交业务自身**的
    src→dst 存路径 → 若该业务的 src 不是 `flow_key[0]`，路径要反着发。
    """
    if src_node_id == flow_key[0]:
        return list(path)
    return list(reversed(path))


class BatchDispatcher:
    """下发批执行器：防抖 → 批内中止探测 → 方向修正 → POST → 节流。

    状态自持：同一 flow 两次改路的最小间隔（防抖）。
    """

    def __init__(
        self,
        client: SimulatorClient,
        events: EventSource,
        *,
        min_switch_interval_s: float = 10.0,
        pace_s: float = 0.1,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        on_abort: Callable[[], None] | None = None,
    ):
        self._executor = PathExecutor(client)
        self._events = events
        self._min_switch_interval_s = min_switch_interval_s
        self._pace_s = pace_s
        self._clock = clock
        self._sleep = sleep
        self._on_abort = on_abort
        self._last_switch: dict[FlowKey, float] = {}

    def dispatch(
        self,
        batch: DispatchBatch,
        graph: nx.MultiGraph,
        current_paths: dict[FlowKey, list[str]] | None = None,
    ) -> tuple[int, list[FlowKey]]:
        """执行一个下发批；返回 (成功下发条数, 成功下发的 flow 键)。

        `current_paths` 是各 flow 的**现状路径**（仅用于日志里给出「旧路径 → 新路径」）。
        """
        applied = 0
        applied_keys: list[FlowKey] = []
        for key, plan_item in batch.entries:
            if not plan_item.path:
                continue
            if self._in_debounce(key):
                log.debug("flow %s 防抖中，跳过", key)
                continue
            if applied and self._events.poll_actionable():
                log.warning("批内收到新事件，中止剩余 %d 条下发", len(batch.entries) - applied)
                if self._on_abort is not None:
                    self._on_abort()
                break
            representative = plan_item.services[0]
            link_ids = oriented_path(
                plan_item.path, representative.src_node_id, key,
            )
            try:
                result = self._executor.execute(
                    representative.service_id, representative.src_node_id,
                    representative.dst_node_id, link_ids, graph=graph,
                )
            except Exception as e:  # noqa: BLE001
                log.warning("flow %s 下发失败，中止本批: %s", key, e)
                break
            self._last_switch[key] = self._clock()
            applied += 1
            applied_keys.append(key)
            report = dispatch_report(
                representative.service_id,
                key,
                (current_paths or {}).get(key, []),
                link_ids,
                repaired=key in batch.repairs,
                result=result.get("result"),
            )
            log.info(report.line, extra=report.extra)
            if self._pace_s > 0:
                self._sleep(self._pace_s)
        return applied, applied_keys

    def _in_debounce(self, key: FlowKey) -> bool:
        """该 flow 是否还在防抖窗口内（距上次改路不足 `min_switch_interval_s`）。"""
        last = self._last_switch.get(key)
        return last is not None and self._clock() - last < self._min_switch_interval_s
