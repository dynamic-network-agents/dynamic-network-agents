"""局部搜索的**增量负载**单测：增量必须与全量 `recompute` 严格一致。

`local_search` 试算候选时用「当前负载 − 原路径需求 + 新路径需求」代替全量
`recompute`。本模块锁死两条不变量：
1. 增量结果与全量重算**逐键相等**（含键集合，不允许残留 0 值键）；
2. 局部搜索的最终产出与全量版本**完全相同**。
"""
import networkx as nx

from common.algorithms.flow.ledger import CapacityState
from common.algorithms.flow.models import FlowClass, FlowPlan, PlanConfig
from common.algorithms.flow.placement import _best_trial, local_search
from common.algorithms.flow.scoring import (
    flow_meets_utilization,
    score_with_state,
)
from common.algorithms.topology.capacity import add_load, remove_load
from common.modeling.models import Requirement, Service


def _graph():
    """UAV1 —(L1)— GND1 —(L2)— GND2 —(L3)— UAV2，另有慢一些的备路径 L4/L5。"""
    g = nx.MultiGraph()
    for nd in ("UAV1", "UAV2", "GND1", "GND2", "GND3"):
        g.add_node(nd, node_type="uav" if nd.startswith("UAV") else "ground")

    def e(u, v, lid, delay, bw=10_000_000):
        g.add_edge(
            u, v, key=lid, link_id=lid, link_type="microwave",
            delay_ms=delay, jitter_ms=0.5, bandwidth_bps=bw,
            ber=1e-6, packet_loss_rate=0.0005, delay=delay,
        )

    e("UAV1", "GND1", "L1", 1.0)
    e("GND1", "GND2", "L2", 1.0)
    e("GND2", "UAV2", "L3", 1.0)
    e("UAV1", "GND3", "L4", 2.0)
    e("GND3", "GND2", "L5", 2.0)
    return g


def _svc(sid, src, dst, bw, pri=6):
    return Service(
        service_id=sid, src_node_id=src, dst_node_id=dst,
        priority=pri, category="test",
        requirement=Requirement(
            delay_ms=100, jitter_ms=10, bandwidth_bps=bw,
            ber=1e-5, packet_loss_rate=0.01,
        ),
    )


def _plan(key, services, path, candidates):
    return FlowPlan(
        flow_key=key,
        services=services,
        requirement=services[0].requirement,
        weight=2 ** 6,
        flow_class=FlowClass.F3,
        candidates=list(candidates),
        path=list(path),
    )


def _incremental_load(state, flow_plan, old_path, new_path):
    """复刻 `local_search` 里的增量试算（含 0 值键清理）。"""
    trial = dict(state.load)
    remove_load(trial, state.demand(flow_plan.services, old_path, flow_plan.flow_key[0]))
    add_load(trial, state.demand(flow_plan.services, new_path, flow_plan.flow_key[0]))
    return {k: v for k, v in trial.items() if v}


def test_incremental_load_equals_full_recompute():
    """增量负载与全量 `recompute` 逐键相等（含键集合）。"""
    g = _graph()
    svc = _svc("TSV1", "UAV1", "UAV2", 1_000_000)
    fp = _plan(("UAV1", "UAV2"), [svc], ["L1", "L2", "L3"], [["L4", "L5", "L3"]])

    state = CapacityState.from_graph(g)
    state.load = state.recompute({fp.flow_key: fp})

    # 换到备路径：先按「当前 path」做全量重算，再做增量
    original = fp.path
    fp.path = ["L4", "L5", "L3"]
    full = state.recompute({fp.flow_key: fp})
    fp.path = original

    incr = _incremental_load(state, fp, original, ["L4", "L5", "L3"])

    assert set(full) == set(incr), "键集合必须一致（不允许 0 值残键）"
    assert full == incr


def test_incremental_load_equals_full_recompute_with_multiple_flows():
    """多条 flow 共存时，增量只改本 flow，其余 flow 的占用不变。"""
    g = _graph()
    svc_a = _svc("TSV1", "UAV1", "UAV2", 1_000_000)
    svc_b = _svc("TSV2", "UAV1", "GND3", 2_000_000)
    fp_a = _plan(("UAV1", "UAV2"), [svc_a], ["L1", "L2", "L3"], [["L4", "L5", "L3"]])
    fp_b = _plan(("UAV1", "GND3"), [svc_b], ["L4"], [["L1", "L2"]])
    plans = {fp_a.flow_key: fp_a, fp_b.flow_key: fp_b}

    state = CapacityState.from_graph(g)
    state.load = state.recompute(plans)

    original = fp_a.path
    fp_a.path = ["L4", "L5", "L3"]
    full = state.recompute(plans)
    fp_a.path = original

    incr = _incremental_load(state, fp_a, original, ["L4", "L5", "L3"])

    assert set(full) == set(incr)
    assert full == incr


def _local_search_full_recompute(plans, graph, config):
    """对照实现：试算负载用**全量 `recompute`**（优化前的原逻辑）。"""
    state = CapacityState.from_graph(graph)
    state.load = state.recompute(plans)
    best = score_with_state(plans, state, config.utilization_limit)
    for _ in range(config.local_search_rounds):
        improved = False
        for flow_plan in plans.values():
            if flow_plan.flow_class.hard or flow_plan.weight == 0 or not flow_plan.path:
                continue
            if flow_meets_utilization(flow_plan, state, config.utilization_limit):
                continue
            original_path = flow_plan.path
            best_candidate = None
            best_score = best
            best_load = None
            for candidate in flow_plan.candidates:
                if candidate == original_path:
                    continue
                flow_plan.path = candidate
                trial_load = state.recompute(plans)
                score = score_with_state(
                    plans, state.with_load(trial_load), config.utilization_limit,
                )
                if score > best_score + 1e-9:
                    best_score, best_candidate, best_load = score, candidate, trial_load
                flow_plan.path = original_path
            if best_candidate is not None and best_load is not None:
                flow_plan.path = best_candidate
                best, state.load = best_score, best_load
                improved = True
        if not improved:
            break
    return best


def _make_plans():
    """两条 flow **同向**挤 GND1→GND2 的 L2（各 6M，合计 12M > 10M 带宽）。

    两者都不达标 → 局部搜索会尝试换到备路径 L4/L5，**确实触发决策分支**
    （否则两版都无动作，对照用例无效）。
    """
    svc_a = _svc("TSV1", "UAV1", "UAV2", 6_000_000)
    svc_b = _svc("TSV2", "UAV1", "GND2", 6_000_000)
    fp_a = _plan(("UAV1", "UAV2"), [svc_a], ["L1", "L2", "L3"],
                 [["L1", "L2", "L3"], ["L4", "L5", "L3"]])
    fp_b = _plan(("UAV1", "GND2"), [svc_b], ["L1", "L2"],
                 [["L1", "L2"], ["L4", "L5"]])
    return {fp_a.flow_key: fp_a, fp_b.flow_key: fp_b}


def test_local_search_incremental_matches_full_recompute_variant():
    """局部搜索的最终产出：增量版与全量版必须**完全一致**（路径 + 分数）。"""
    g = _graph()
    cfg = PlanConfig(utilization_limit=1.0, local_search_rounds=3)

    plans_incr = _make_plans()
    score_incr = local_search(plans_incr, g, cfg)

    plans_full = _make_plans()
    score_full = _local_search_full_recompute(plans_full, g, cfg)

    assert score_incr == score_full
    for key in plans_incr:
        assert plans_incr[key].path == plans_full[key].path, f"flow {key} 路径不一致"


def test_local_search_does_not_drop_paths():
    """局部搜索不得把任何 flow 的路径置空。"""
    g = _graph()
    plans = _make_plans()
    cfg = PlanConfig(utilization_limit=1.0, local_search_rounds=3)
    local_search(plans, g, cfg)
    assert all(p.path for p in plans.values())


def test_best_trial_does_not_mutate_plans():
    """试算候选**不得**改动 plans 里的路径（打分走路径覆盖，不临时改 path）。

    重构前试算靠「临时写 `flow_plan.path` → 打分 → 改回来」实现，中途异常会留下
    污染；现在试算是纯函数，这里锁死该性质。
    """
    g = _graph()
    plans = _make_plans()
    cfg = PlanConfig(utilization_limit=1.0, local_search_rounds=3)
    before = {key: list(p.path) for key, p in plans.items()}

    state = CapacityState.from_graph(g)
    state.load = state.recompute(plans)
    flow_plan = next(iter(plans.values()))
    incumbent = score_with_state(plans, state, cfg.utilization_limit)

    trial = _best_trial(flow_plan, state.without_flow(flow_plan), plans, cfg, incumbent)

    assert {key: list(p.path) for key, p in plans.items()} == before
    if trial is not None:
        assert trial.path != flow_plan.path
