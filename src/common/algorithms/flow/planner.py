"""流级优先级加权选路器（FPCB 贪心版）—— 公共门面。

决策单位是 flow（无序端点对）；目标：最大化 Σ 2^priority(test) · 1[test 达标]。
约束：静态 QoS（用 flow 需求交集判定，等价于逐业务判定）+ 方向容量。

分类（数学建模 §6.5）：
- F1：接入链路 test-only 超容（物理无解，牺牲）
- F2：接入链路 test 放得下、test+background 超容（背景诱因，接入段实际硬失败，牺牲）
- F3：可行（正常分配）

分配顺序：F3 按权重降序先占位（高优先级先，方案 A：选最空的路径）；纯背景 flow 后填位，
F1/F2 只给一条静态可行路径（方案 B：紧凑装箱，选刚好合适的窄路径，把宽链路留给 test）。

**规划器是纯函数**：输出只取决于 `(flows, graph, config)`，不看"当前已装路径"。
这样同一份快照重算两次必然得到同一结果；闭环把"要不要下发"交给调用方的
Δscore 闸门（`common/control/dispatch_gate.py`），而不是让规划器去猜稳定性。实测：
把 incumbent 喂进贪心（现状优先）在 big 场景上既更差也不稳定（sce05 592→384），
因此不采用。

模块分工（实现细节见各子模块）：
- `models.py`：规划域纯模型（`FlowClass` / `FlowPlan` / `PlanConfig`）
- `ledger.py`：规划期容量账本（`CapacityState`）
- `classification.py`：F1/F2/F3 分类（按端点接入链路方向需求）
- `candidates.py`：路径归一化 + K-最短候选生成
- `scoring.py`：达标判定与优先级加权评分
- `placement.py`：两阶段贪心放置 + 局部搜索
"""
from __future__ import annotations

import networkx as nx
import logging

from common.algorithms.flow.candidates import candidate_paths, normalize_path
from common.algorithms.flow.classification import (
    UavDemand,
    classify_flow,
    per_uav_demand,
    uav_access_links,
)
from common.algorithms.flow.ledger import CapacityState
from common.algorithms.flow.models import (
    FlowClass,
    FlowPlan,
    PlanConfig,
)
from common.algorithms.flow.placement import local_search, place_flow, placement_order
from common.algorithms.flow.scoring import (
    flow_meets_utilization,
    predicted_compliance,
    weighted_score,
    weighted_score_with_paths,
)
from common.modeling.flow import FlowKey, flow_requirement, flow_weight
from common.modeling.models import Service

log = logging.getLogger("planner")

__all__ = [
    # —— 数据模型 ——
    "CapacityState",
    "FlowClass",
    "FlowPlan",
    "PlanConfig",
    "UavDemand",
    # —— 分类 ——
    "classify_flow",
    "per_uav_demand",
    "uav_access_links",
    # —— 候选 ——
    "candidate_paths",
    "normalize_path",
    # —— 评分 ——
    "flow_meets_utilization",
    "predicted_compliance",
    "weighted_score",
    "weighted_score_with_paths",
    # —— 放置 ——
    "local_search",
    "place_flow",
    # —— 主入口 ——
    "plan",
]


def plan(
    flows: dict[FlowKey, list[Service]],
    graph: nx.MultiGraph,
    config: PlanConfig | None = None,
    primary_access: dict[FlowKey, tuple[str, str]] | None = None,
) -> dict[FlowKey, FlowPlan]:
    """为每个 flow 选一条路径；返回 flow_key -> FlowPlan。

    纯函数：同一 `(flows, graph, config, primary_access)` 必然得到同一结果
    （无随机性）。是否下发由调用方按「修复失效路径 / Δscore ≥ Δmin」决定
    （见 `common/control/dispatch_gate.py`）。

    `primary_access`：flow_key -> `(源主接入 linkId, 宿主接入 linkId)`（N0）。
    仿真器把 flow 的入口/出口交换机钉在主机**首条接入链路**上，提交路径的
    首/末跳不符会被拒（1004「路径必须从入口交换机 sN 开始」）。给了就作为
    候选过滤条件；没给（拿不到已装路径）则不施加该约束。
    """
    cfg = config or PlanConfig()
    access = uav_access_links(graph)
    all_services = [s for services in flows.values() for s in services]
    demand = per_uav_demand(all_services)
    primary_access = primary_access or {}

    # ---- 阶段一：为每条 flow 建计划对象 + 生成候选路径 ----
    # 无任何带 requirement 业务的 flow 直接不参与优化（requirement 为 None）。
    # 候选 = K-最短路径里**静态 QoS 硬过滤**后按链路代价升序的路径；
    # 静态判定的带宽口径是「逐业务漏斗判定」的等价聚合（flow.py 的 max），
    # 不是并发负载的求和（求和在 capacity.py 的容量账本里做）。
    plans: dict[FlowKey, FlowPlan] = {}
    for key, services in flows.items():
        requirement = flow_requirement(services)
        if requirement is None:
            continue
        flow_plan = FlowPlan(
            flow_key=key,
            services=services,
            requirement=requirement,
            weight=flow_weight(services),
            flow_class=classify_flow(services, access, demand),
        )
        flow_plan.candidates = candidate_paths(
            graph, key, requirement, cfg, access=primary_access.get(key),
        )
        if not flow_plan.candidates:
            log.warning("flow %s 没有候选路径", key)
        plans[key] = flow_plan

    # ---- 阶段二：贪心放置（先 test 后背景，边放边记负载）----
    # 容量账本：图 + 每条链路的**单向**容量 + 当前已占方向负载（初始全 0）。
    # 容量取自图上的运行期 bandwidth_bps（来自 get_links()），不是 linkTypes.json 标称值；
    # 仿真器 >1000Mbps 会封顶（sim_src/netsim/sdncommon.py 的 _bw_mbit）。
    state = CapacityState.from_graph(graph)
    # 放置顺序 = 谁能先占位（见 `placement_order`：硬失败最后、权重高的先占、同权重大块先放）
    for flow_plan in placement_order(plans):
        # place_flow：F3 test flow 取「装得下」的候选里叠加后利用率最低者（方案 A），
        # 都装不下则取利用率最低者并打 degraded；F1/F2 与纯背景 flow 取「装得下」的
        # 候选里利用率最高者（方案 B，紧凑装箱），都装不下则取利用率最低者。
        chosen = place_flow(flow_plan, state, cfg)
        if chosen is None:
            log.warning("flow %s 没有可用候选路径, 不放置", flow_plan.flow_key)
            continue          # 连静态可行候选都没有 → 该 flow 不分配路径

        flow_plan.path = chosen
        # 逐 flow 的放置结果由闭环的「规划完成」块统一打（见 `control/loop.py`），
        # 这里降为 DEBUG，避免同一信息打两遍。
        log.debug(
            "flow %s 放置路径 %s%s",
            flow_plan.flow_key, chosen, "（退化）" if flow_plan.degraded else "",
        )
        # 把该 flow 的方向需求（按业务**求和**、按方向记账）累加进账本，
        # 后面的 flow 就自动避开已被占用的链路方向。
        state.add(state.demand(flow_plan.services, chosen, flow_plan.flow_key[0]))

    # ---- 阶段三：局部搜索（hill-climb）----
    # 对预测不达标的 test flow 逐个换候选路径；改一条路径要重算整份负载
    # （recompute），只有优先级加权达标数提升才接受。
    if cfg.enable_local_search:
        local_search(plans, graph, cfg)
    return plans
