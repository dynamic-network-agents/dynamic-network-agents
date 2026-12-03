"""容量账本（`flow/models.py::CapacityState`）单测。

锁死两条不变量：
1. **增量账本 == 全量账本**：`without_flow` + `with_flow` 的结果与
   `recompute_with_paths` 逐键相等（含键集合，不允许残留 0 值键）；
2. **缺省即无路径**：`recompute_with_paths` 里不在表中的 flow 不占容量。
"""
import networkx as nx

from common.algorithms.flow.ledger import CapacityState
from common.algorithms.flow.models import FlowClass, FlowPlan
from common.modeling.models import Requirement, Service


def _graph():
    """UAV1 —L1— GND1 —L2— GND2 —L3— UAV2，另有备路径 L4/L5。"""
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


def _plan(key, services, path):
    return FlowPlan(
        flow_key=key, services=services, requirement=services[0].requirement,
        weight=2 ** 6, flow_class=FlowClass.F3, candidates=[], path=list(path),
    )


def _plans():
    """两条 flow：A 走 L1/L2/L3，B 走 L1/L2（共用 L2 方向）。"""
    svc_a = _svc("TSV1", "UAV1", "UAV2", 1_000_000)
    svc_b = _svc("TSV2", "UAV1", "GND2", 2_000_000)
    fp_a = _plan(("UAV1", "UAV2"), [svc_a], ["L1", "L2", "L3"])
    fp_b = _plan(("UAV1", "GND2"), [svc_b], ["L1", "L2"])
    return {fp_a.flow_key: fp_a, fp_b.flow_key: fp_b}


def test_without_flow_removes_only_that_flow_demand():
    g = _graph()
    plans = _plans()
    state = CapacityState.from_graph(g)
    state.load = state.recompute(plans)

    base = state.without_flow(plans[("UAV1", "UAV2")])

    rest = {k: p for k, p in plans.items() if k != ("UAV1", "UAV2")}
    assert base.load == state.recompute(rest)


def test_without_flow_plus_with_flow_equals_full_recompute():
    """增量账本（去旧占用 + 加新占用）必须与全量重算逐键相等。"""
    g = _graph()
    plans = _plans()
    state = CapacityState.from_graph(g)
    state.load = state.recompute(plans)

    key = ("UAV1", "UAV2")
    new_path = ["L4", "L5", "L3"]
    trial = state.without_flow(plans[key]).with_flow(plans[key], new_path)

    full = state.recompute_with_paths(plans, {key: new_path, ("UAV1", "GND2"): ["L1", "L2"]})

    assert set(trial.load) == set(full), "键集合必须一致（不允许 0 值残键）"
    assert trial.load == full


def test_with_flow_does_not_mutate_source_state():
    g = _graph()
    plans = _plans()
    state = CapacityState.from_graph(g)
    state.load = state.recompute(plans)
    before = dict(state.load)

    state.with_flow(plans[("UAV1", "UAV2")], ["L4", "L5", "L3"])

    assert state.load == before


def test_recompute_with_paths_treats_missing_flow_as_no_path():
    """不在路径表里的 flow 不占容量（与 `weighted_score_with_paths` 口径一致）。"""
    g = _graph()
    plans = _plans()
    state = CapacityState.from_graph(g)

    only_b = state.recompute_with_paths(plans, {("UAV1", "GND2"): ["L1", "L2"]})

    assert only_b == state.recompute({("UAV1", "GND2"): plans[("UAV1", "GND2")]})
    assert set(only_b) != set(state.recompute(plans))
