"""评分与达标判定：优先级加权达标数（Σ 2^priority(test) · 1[预测达标]）。

三个公共入口：
- `weighted_score`：按各 flow **当前计划里的路径**评分；
- `weighted_score_with_paths`：按**给定路径**评分（用于与「已装路径」对比得 Δscore）；
- `predicted_compliance`：逐 flow 的预测达标布尔（供闭环校验「预测 vs 实测」）。

达标口径：某 flow 的全部 test 业务，在其**自身方向**上的最大链路利用率
≤ `utilization_limit`（注意与摆放裕度 `bandwidth_headroom` 是两个阈值）。

**路径覆盖（overrides）**：评分可以接受「假设路径」——
`score_with_state(..., overrides=…)` 与 `flow_meets_utilization(..., path=…)`
允许在**不改动 `FlowPlan.path`** 的前提下评估某条候选路径。局部搜索的「试算」
因此是纯函数，不需要临时改写计划里的路径再改回来（见 `flow/placement.py`）。
调用方负责保证 `state` 的负载与 overrides 一致（局部搜索用增量账本保证）。
"""
from __future__ import annotations

import networkx as nx

from common.algorithms.flow.ledger import CapacityState
from common.algorithms.flow.models import FlowPlan, PlanConfig
from common.algorithms.topology.graph import normalize_path
from common.modeling.flow import FlowKey, service_is_test
from common.modeling.models import Service


def _service_utilization(
    service: Service,
    flow_plan: FlowPlan,
    state: CapacityState,
    path: list[str] | None,
) -> float:
    """单条业务自身方向上的最大链路利用率（只看该业务方向，不含同 flow 反向背景）。"""
    if not path:
        return float("inf")     # 无路径 → 不可能达标
    demand = state.demand([service], path, flow_plan.flow_key[0])
    best = 0.0
    for (link_id, _sign) in demand:
        capacity = state.capacity.get(link_id, 0)
        if capacity > 0:
            best = max(best, state.load.get((link_id, _sign), 0) / capacity)
    return best


def flow_meets_utilization(
    flow_plan: FlowPlan,
    state: CapacityState,
    utilization_limit: float,
    path: list[str] | None = None,
) -> bool:
    """flow 的全部 test 业务是否都预测达标（无 test 视为满足）。

    `path` 是**假设路径**：给了就按它判定（不给则用 `flow_plan.path`）。
    """
    test_services = [s for s in flow_plan.services if service_is_test(s)]
    if not test_services:
        return True
    effective = flow_plan.path if path is None else path
    return all(
        _service_utilization(service, flow_plan, state, effective) <= utilization_limit
        for service in test_services
    )


def score_with_state(
    plans: dict[FlowKey, FlowPlan],
    state: CapacityState,
    utilization_limit: float,
    overrides: dict[FlowKey, list[str] | None] | None = None,
) -> float:
    """优先级加权达标数（硬失败 flow、纯背景 flow、无路径 flow 不计）。

    `overrides`：**假设路径**覆盖表（`flow_key -> 路径`；`None` 表示该 flow 无路径）。
    只影响「按哪条路径判定达标」，**不改动** `FlowPlan.path`；`state` 的负载需与
    overrides 一致（局部搜索用增量账本保证，见 `flow/placement.py`）。
    """
    total = 0.0
    for key, flow_plan in plans.items():
        if flow_plan.flow_class.hard or flow_plan.weight == 0:
            continue
        path = flow_plan.path
        if overrides is not None and key in overrides:
            path = overrides[key]
        if not path:
            continue
        if flow_meets_utilization(flow_plan, state, utilization_limit, path):
            total += flow_plan.weight
    return total


def weighted_score(
    plans: dict[FlowKey, FlowPlan],
    graph: nx.MultiGraph,
    config: PlanConfig | None = None,
) -> float:
    """预测的优先级加权达标数（test flow 自身方向最大利用率 ≤ utilization_limit）。"""
    cfg = config or PlanConfig()
    state = CapacityState.from_graph(graph)
    state.load = state.recompute(plans)
    return score_with_state(plans, state, cfg.utilization_limit)


def weighted_score_with_paths(
    plans: dict[FlowKey, FlowPlan],
    graph: nx.MultiGraph,
    paths: dict[FlowKey, list[str] | None],
    config: PlanConfig | None = None,
) -> float:
    """按给定路径映射评估加权达标数（用于与「当前已装路径」对比得 Δscore）。

    `paths` 里缺失/失效（链路已断、不连续）的 flow 按「无路径」计，不抛异常。
    **不在 `paths` 里的 flow 同样按「无路径」计**（没有给路径就不占容量）。
    本函数**不修改** `plans` 里的路径（用路径覆盖打分，见模块 docstring）。
    """
    cfg = config or PlanConfig()
    state = CapacityState.from_graph(graph)
    overrides: dict[FlowKey, list[str] | None] = {
        key: (normalize_path(graph, key, paths[key]) if paths.get(key) else None)
        for key in plans
    }
    load = state.recompute_with_paths(plans, overrides)
    return score_with_state(
        plans, state.with_load(load), cfg.utilization_limit, overrides=overrides,
    )


def predicted_compliance(
    plans: dict[FlowKey, FlowPlan],
    graph: nx.MultiGraph,
    config: PlanConfig | None = None,
) -> dict[FlowKey, bool]:
    """每个 flow 的预测达标布尔（供闭环校验「预测 vs 实测」）。"""
    cfg = config or PlanConfig()
    state = CapacityState.from_graph(graph)
    state.load = state.recompute(plans)
    return {
        key: flow_meets_utilization(flow_plan, state, cfg.utilization_limit)
        for key, flow_plan in plans.items()
    }
