"""路径放置：两阶段贪心（test 优先 → 背景填位）+ 局部搜索。

放置口径（选择准则以**当下负载账本**为准，见 `docs/common/algorithms/扩展指引.md` §3.2）：
- **并行链路**：候选里每个中间跳的并行链路，按**加上本 flow 后的方向利用率**重选
  （`resolve_parallel`）；首/末跳是主接入，N0 钉死，不动；
- **F3 test flow（方案 A：摊开）**：在装得下的候选里选「叠加后自身方向最大利用率最小」
  的路径，留足余量、抗扰动；都装不下则退到「叠加后利用率最小」的一条，并标记 `degraded`；
- **F1/F2 与纯背景 flow（方案 B：紧凑装箱）**：在装得下的候选里选「叠加后自身方向最大
  利用率最大」的路径，即塞进刚好合适的窄路径，把宽链路留空给之后的大 flow；都装不下则
  退到「叠加后利用率最小」的一条（尽量少挤占 test 链路）；
- **并列**（利用率相同）：按候选原始顺序，即 `path_cost` 升序，保证确定性。

局部搜索对**未预测达标**的 test flow 逐个换候选路径，只要优先级加权达标数提升
就接受（hill-climb）。实现拆成四步，每步只干一件事：

1. `_searchable`：这条 flow 值不值得搜（硬失败 / 纯背景 / 无路径 / 已达标 → 不搜）；
2. `CapacityState.without_flow`：算出「假如这条 flow 换路」的基底账本；
3. `_best_trial`：在候选里逐个试算，挑出分数最高且优于当前分的那个（**纯函数**，
   不改动 `plans`——打分走路径覆盖，见 `flow/scoring.py`）；
4. `local_search`：编排前三步，**唯一对 `flow_plan.path` 的写入就是「采纳」**。

**负载用增量法试算**：换掉一条 flow 的路径只会改变**该 flow 自己**占用的链路方向
负载，其余 flow 的占用不变 → 试算账本 = 基底账本（当前负载 − 该 flow 的占用）+
新路径的占用，无需全量 `recompute`。
"""
from __future__ import annotations

from dataclasses import dataclass

import networkx as nx

from common.algorithms.flow.ledger import CapacityState
from common.algorithms.flow.models import FlowPlan, PlanConfig
from common.algorithms.flow.scoring import flow_meets_utilization, score_with_state
from common.algorithms.topology.graph import link_endpoints
from common.modeling.flow import FlowKey
from common.modeling.path_qos import compose_qos
from common.modeling.qos_checker import check_qos


def placement_order(plans: dict[FlowKey, FlowPlan]) -> list[FlowPlan]:
    """放置顺序 = 谁能先占位：

    1) `flow_class.hard` 升序 → F3(可行) 先放，F1/F2(物理无解) 最后放；
    2) `-weight` 降序 → 优先级加权高的 test flow 先占（weight=Σ2^priority，只算 test）；
    3) 带宽降序 → 同权重时大块先安置，剩下的小块更容易被别的 flow 用上。

    顺序是**确定性**的（不依赖入参顺序），保证规划器纯函数契约。
    """
    return sorted(
        plans.values(),
        key=lambda p: (p.flow_class.hard, -p.weight, p.requirement.bandwidth_bps),
    )


def path_utilization(
    flow_plan: FlowPlan,
    candidate: list[str],
    state: CapacityState,
) -> float:
    """候选路径**自身**各方向上的最大利用率（叠加当前 load）。

    口径：只看该候选经过的链路方向。用全局最大值会在「存在不可避瓶颈」时让
    所有候选并列（都等于那个瓶颈的利用率），使选择退化成「取第一条」。
    """
    demand = state.demand(flow_plan.services, candidate, flow_plan.flow_key[0])
    best = 0.0
    for (link_id, sign), value in demand.items():
        capacity = state.capacity.get(link_id, 0)
        if capacity > 0:
            best = max(best, (state.load.get((link_id, sign), 0) + value) / capacity)
    return best


def resolve_parallel(
    flow_plan: FlowPlan,
    candidate: list[str],
    state: CapacityState,
    excluded: frozenset[tuple[str, ...]] | set[tuple[str, ...]] = frozenset(),
) -> list[str]:
    """按当下账本，为候选的每个**中间跳**重选并行链路。

    同一对节点之间的并行链路各自有独立的方向账本，选哪条直接影响后续 flow 能否装下。
    静态候选里的并行选择只看带宽/时延，这里改为：在带宽够用的并行边中，选「加上本
    flow 后该方向利用率最低」的一条，并列按时延、再按 linkId（确定性）。

    - **首/末跳不动**：它们是两端主机的主接入链路，N0 钉死（仿真器只认首条接入链路）；
    - **各跳独立**：简单路径上每个节点对只出现一次，单跳的方向需求只取决于该跳自身，
      故逐跳取最小利用率，等价于最小化路径的最大利用率（`path_utilization`）；
    - **安全网**：重选后须仍过静态 QoS，且不得落在实测违约的惩罚集里，否则退回原候选。
    """
    resolved = list(candidate)
    graph = state.graph
    requirement = flow_plan.requirement
    for i in range(1, len(candidate) - 1):
        u, v = link_endpoints(graph, candidate[i])
        parallel = graph[u][v]
        options = [
            lid for lid in parallel
            if int(parallel[lid].get("bandwidth_bps", 0)) >= requirement.bandwidth_bps
        ] or list(parallel)
        best_lid, best_key = resolved[i], None
        for lid in options:
            trial = list(resolved)
            trial[i] = lid
            hop_util = 0.0
            capacity = state.capacity.get(lid, 0)
            for (link_id, sign), value in state.demand(
                flow_plan.services, trial, flow_plan.flow_key[0],
            ).items():
                if link_id == lid and capacity > 0:
                    hop_util = max(hop_util, (state.load.get((lid, sign), 0) + value) / capacity)
            key = (hop_util, parallel[lid].get("delay", 0.0), lid)
            if best_key is None or key < best_key:
                best_lid, best_key = lid, key
        resolved[i] = best_lid
    if resolved != candidate and not check_qos(
        compose_qos(resolved, graph), requirement,
    ).feasible:
        return list(candidate)
    if tuple(resolved) in excluded:
        # 重选把候选「拉回」了一条实测违约的路径（如 L2 而非 L2b）→ 退回原候选
        return list(candidate)
    return resolved


def _fits(
    flow_plan: FlowPlan,
    candidate: list[str],
    state: CapacityState,
    config: PlanConfig,
) -> bool:
    demand = state.demand(flow_plan.services, candidate, flow_plan.flow_key[0])
    return state.fits(demand, config.bandwidth_headroom)


def _excluded_of(flow_plan: FlowPlan, config: PlanConfig) -> set[tuple[str, ...]]:
    return config.excluded_paths.get(flow_plan.flow_key) or set()


def _resolved_candidates(
    flow_plan: FlowPlan,
    state: CapacityState,
    config: PlanConfig,
) -> list[list[str]]:
    """候选按当下账本重选并行链路后的版本（顺序即 path_cost 升序）。

    惩罚集在重选内部生效（见 `resolve_parallel`），这里不再二次过滤。
    """
    excluded = _excluded_of(flow_plan, config)
    return [resolve_parallel(flow_plan, c, state, excluded) for c in flow_plan.candidates]


def packing_path(
    flow_plan: FlowPlan,
    state: CapacityState,
    config: PlanConfig,
) -> list[str] | None:
    """F1/F2 与纯背景 flow 的选择（方案 B：紧凑装箱）。

    装得下的候选里选「叠加后自身方向最大利用率最大」者（塞进刚好合适的窄路径，宽链路
    留空）；都装不下则退到「叠加后利用率最小」者，尽量少挤占 test 链路。并列取候选顺序靠前者。

    口径修正（2026-11-25）：利用率只看候选自身链路方向，不看全网最大值。
    """
    fitting: list[tuple[float, list[str]]] = []
    fallback: list[tuple[float, list[str]]] = []
    for candidate in _resolved_candidates(flow_plan, state, config):
        utilization = path_utilization(flow_plan, candidate, state)
        fallback.append((utilization, candidate))
        if _fits(flow_plan, candidate, state, config):
            fitting.append((utilization, candidate))
    if fitting:
        return max(fitting, key=lambda item: item[0])[1]
    if fallback:
        return min(fallback, key=lambda item: item[0])[1]
    return None


def place_flow(
    flow_plan: FlowPlan,
    state: CapacityState,
    config: PlanConfig,
) -> list[str] | None:
    """给一个 flow 选一条路径（不写回 `flow_plan.path`，由调用方决定）。"""
    if flow_plan.flow_class.hard or flow_plan.weight == 0:
        # F1/F2（物理无解：接入段 test-only 或 test+bg 已超容）与纯背景 flow：
        # 不参与 test 的容量竞争，紧凑装箱（方案 B），把宽链路留给 test
        return packing_path(flow_plan, state, config)

    # F3 test flow（决策1-A）：装得下的候选里，选叠加后利用率最低的；并列取候选顺序靠前者
    resolved = _resolved_candidates(flow_plan, state, config)
    fitting = [
        (path_utilization(flow_plan, c, state), c)
        for c in resolved if _fits(flow_plan, c, state, config)
    ]
    if fitting:
        return min(fitting, key=lambda item: item[0])[1]
    if resolved:
        # 都装不下 → 退化：取叠加后利用率最低的一条并打标记（调用方会看到 degraded）。
        # 此时该 flow 的并发负载可能超过链路容量，实测大概率不达标；
        # 静态判定本身仍是通过的（瓶颈带宽 ≥ 单业务需求），所以不能直接判死。
        flow_plan.degraded = True
        return min(
            ((path_utilization(flow_plan, c, state), c) for c in resolved),
            key=lambda item: item[0],
        )[1]
    return None


@dataclass(frozen=True)
class _Trial:
    """一次候选试算的结果：采纳后的路径、分数、以及当时的账本。"""

    path: list[str]
    score: float
    state: CapacityState


def _searchable(
    flow_plan: FlowPlan,
    state: CapacityState,
    config: PlanConfig,
) -> bool:
    """这条 flow 值不值得做局部搜索。

    不搜的情况：硬失败（F1/F2 物理无解，换路只是浪费动作预算）、纯背景
    （权重 0，不计达标数）、没有路径、**已经达标**（已达标的 flow 不动）。
    """
    if flow_plan.flow_class.hard or flow_plan.weight == 0 or not flow_plan.path:
        return False
    return not flow_meets_utilization(flow_plan, state, config.utilization_limit)


def _best_trial(
    flow_plan: FlowPlan,
    base_state: CapacityState,
    plans: dict[FlowKey, FlowPlan],
    config: PlanConfig,
    incumbent_score: float,
) -> _Trial | None:
    """在候选路径里试算，挑出分数最高且优于 `incumbent_score` 的那个。

    `base_state` 是「去掉这条 flow 自身占用」的**基底账本**：候选的并行重选与
    试算都基于它（其余 flow 的占用不变）。

    **纯函数**：不修改 `plans` 里的任何路径——打分走 `score_with_state` 的
    路径覆盖（`overrides`），不需要临时改写 `flow_plan.path` 再改回来。

    并行链路同样按「去掉本 flow 自身占用后」的账本重选（`resolve_parallel`），
    与放置阶段口径一致；实测违约的惩罚集同样生效。
    """
    excluded = _excluded_of(flow_plan, config)
    original_path = flow_plan.path
    best: _Trial | None = None
    best_score = incumbent_score
    for candidate in flow_plan.candidates:
        trial_path = resolve_parallel(flow_plan, candidate, base_state, excluded)
        if trial_path == original_path:
            continue
        trial_state = base_state.with_flow(flow_plan, trial_path)
        score = score_with_state(
            plans, trial_state, config.utilization_limit,
            overrides={flow_plan.flow_key: trial_path},
        )
        if score > best_score + 1e-9:
            best_score = score
            best = _Trial(path=trial_path, score=score, state=trial_state)
    return best


def local_search(
    plans: dict[FlowKey, FlowPlan],
    graph: nx.MultiGraph,
    config: PlanConfig,
) -> float:
    """对未预测达标的 test flow 换候选路径，提升优先级加权达标数（hill-climb）。

    **负载用增量法试算**：换掉一条 flow 的路径，只会改变**该 flow 自己**占用的
    链路方向负载，其余 flow 的占用不变 → 试算账本 = 基底账本（当前负载 − 该 flow
    的占用，`CapacityState.without_flow`）+ 新路径的占用（`with_flow`），
    无需全量 `recompute`。

    数学上等价：`load` 就是各 flow 需求的求和，换一条路径只是替换其中一项。

    **只接受单调改进**：候选的分数必须严格优于当前分数（`+1e-9` 容差）才被采纳；
    轮数上限 `local_search_rounds`，一轮里没有改进就停。

    **纯函数**：不读「已装路径」，同一份输入必得同一输出。
    """
    state = CapacityState.from_graph(graph)
    state = state.with_load(state.recompute(plans))
    best = score_with_state(plans, state, config.utilization_limit)
    for _ in range(config.local_search_rounds):
        improved = False
        for flow_plan in plans.values():
            if not _searchable(flow_plan, state, config):
                continue
            trial = _best_trial(
                flow_plan, state.without_flow(flow_plan), plans, config, best,
            )
            if trial is None:
                continue
            flow_plan.path = trial.path        # ← 唯一的写点：采纳
            state = trial.state
            best = trial.score
            improved = True
        if not improved:
            break
    return best
