"""放置选择准则单测：按当下负载账本选路（决策 1-4）。

- F3（方案 A）：在装得下的候选里选「叠加后利用率最低」；
- F1/F2 与背景（方案 B）：在装得下的候选里选「叠加后利用率最高」（紧凑装箱）；
- 决策 2：并列按候选顺序（即 path_cost 升序）；
- 决策 3：中间跳并行链路按当下账本重选；首/末跳（主接入）钉死；
- 决策 4：都装不下时的 degraded 兜底也按利用率选；
- 惩罚集（实测违约路径）在重选内部生效，不得被并行重选绕过。
"""
import networkx as nx

from common.algorithms.flow.ledger import CapacityState
from common.algorithms.flow.models import FlowClass, FlowPlan, PlanConfig
from common.algorithms.flow.placement import (
    path_utilization,
    place_flow,
    resolve_parallel,
)
from common.algorithms.flow.planner import plan
from common.algorithms.topology.graph import validate_path
from common.modeling.flow import group_services_by_flow
from common.modeling.models import Requirement, Service


def _graph(edges):
    """edges: (lid, u, v, delay_ms, bandwidth_bps)。"""
    g = nx.MultiGraph()
    for lid, u, v, delay, bw in edges:
        g.add_edge(
            u, v, key=lid, link_id=lid, link_type="microwave",
            delay_ms=delay, jitter_ms=0.5, bandwidth_bps=bw,
            ber=1e-6, packet_loss_rate=0.0005, delay=delay,
        )
    return g


def _svc(sid, src, dst, bw, delay=100.0, pri=6):
    return Service(
        service_id=sid, src_node_id=src, dst_node_id=dst,
        priority=pri, category="test",
        requirement=Requirement(
            delay_ms=delay, jitter_ms=10, bandwidth_bps=bw,
            ber=1e-5, packet_loss_rate=0.01,
        ),
    )


def _flow(key, services, candidates):
    return FlowPlan(
        flow_key=key,
        services=services,
        requirement=services[0].requirement,
        weight=2 ** 6,
        flow_class=FlowClass.F3,
        candidates=[list(c) for c in candidates],
    )


def _load_key(lid, tail, head):
    """方向键：与 `capacity._dir_sign` 一致（tail < head → +1，否则 -1）。"""
    return (lid, 1 if tail < head else -1)


# ----------------------------------------------------------------------------- 决策 1/2
def _two_routes():
    """UAV1→UAV2 两条两跳路径：R1 经 GND1，R2 经 GND2，带宽与时延都一样。"""
    return _graph([
        ("L1", "UAV1", "GND1", 1.0, 10_000_000),
        ("L2", "GND1", "UAV2", 1.0, 10_000_000),
        ("L4", "UAV1", "GND2", 1.0, 10_000_000),
        ("L5", "GND2", "UAV2", 1.0, 10_000_000),
    ])


R1 = ["L1", "L2"]
R2 = ["L4", "L5"]


def test_f3_prefers_lower_utilization_over_first_fit():
    """决策 1-A：R1 排第一且装得下，但它已经被占 50%；应选更空的 R2。"""
    g = _two_routes()
    fp = _flow(("UAV1", "UAV2"), [_svc("S1", "UAV1", "UAV2", 1_000_000)], [R1, R2])
    state = CapacityState.from_graph(g)
    state.load = {_load_key("L1", "UAV1", "GND1"): 5_000_000}
    assert place_flow(fp, state, PlanConfig()) == R2


def test_f3_ties_keep_candidate_order():
    """决策 2：利用率并列（都为 0）时取候选顺序靠前者，即 path_cost 更低者。"""
    g = _two_routes()
    fp = _flow(("UAV1", "UAV2"), [_svc("S1", "UAV1", "UAV2", 1_000_000)], [R1, R2])
    state = CapacityState.from_graph(g)
    assert place_flow(fp, state, PlanConfig()) == R1


def test_f3_degraded_picks_lowest_utilization_and_marks():
    """决策 4：都装不下 → degraded，取叠加后利用率最低的一条（不是候选首位）。"""
    g = _two_routes()
    fp = _flow(("UAV1", "UAV2"), [_svc("S1", "UAV1", "UAV2", 9_000_000)], [R1, R2])
    state = CapacityState.from_graph(g)
    # R1 占 3M（叠加 9M 后 1.2），R2 占 1M（叠加后 1.0）：两条都超 bw·(1-ρ)=8M
    state.load = {
        _load_key("L1", "UAV1", "GND1"): 3_000_000,
        _load_key("L4", "UAV1", "GND2"): 1_000_000,
    }
    assert place_flow(fp, state, PlanConfig(bandwidth_headroom=0.2)) == R2
    assert fp.degraded is True


def test_background_packs_into_tightest_fitting_path():
    """方案 B：纯背景 flow 塞进装得下的里面利用率最高者，宽链路留空。"""
    g = _two_routes()
    fp = _flow(("UAV1", "UAV2"), [_svc("S1", "UAV1", "UAV2", 1_000_000)], [R1, R2])
    fp.weight = 0
    fp.flow_class = FlowClass.F3
    state = CapacityState.from_graph(g)
    state.load = {_load_key("L1", "UAV1", "GND1"): 5_000_000}
    # R1 已占 5M（叠加后 0.6），R2 空（0.1）：B 应选更满的 R1
    assert place_flow(fp, state, PlanConfig()) == R1


def test_hard_flow_packs_and_falls_back_to_least_loaded_when_nothing_fits():
    """方案 B 的 F2：装得下则紧凑装箱；都装不下则退到利用率最低者（少挤占 test）。"""
    g = _two_routes()
    fp = _flow(("UAV1", "UAV2"), [_svc("S1", "UAV1", "UAV2", 9_000_000)], [R1, R2])
    fp.flow_class = FlowClass.F2
    state = CapacityState.from_graph(g)
    state.load = {
        _load_key("L1", "UAV1", "GND1"): 3_000_000,
        _load_key("L4", "UAV1", "GND2"): 1_000_000,
    }
    assert place_flow(fp, state, PlanConfig(bandwidth_headroom=0.2)) == R2


def test_path_utilization_counts_only_candidate_directions():
    """利用率只看候选经过的方向：不经过的已占链路不计入。"""
    g = _two_routes()
    fp = _flow(("UAV1", "UAV2"), [_svc("S1", "UAV1", "UAV2", 1_000_000)], [R1, R2])
    state = CapacityState.from_graph(g)
    state.load = {_load_key("L5", "GND2", "UAV2"): 9_000_000}
    assert path_utilization(fp, R1, state) == 0.1
    assert path_utilization(fp, R2, state) == 1.0


# ----------------------------------------------------------------------------- 决策 3
def _parallel_middle():
    """UAV1 -L1- GND1 =[P_a delay1 / P_b delay5]= GND2 -L3- UAV2；
    首跳另有并行备选 L1b（零负载），用来验证首跳被钉死。"""
    return _graph([
        ("L1", "UAV1", "GND1", 1.0, 10_000_000),
        ("L1b", "UAV1", "GND1", 1.0, 10_000_000),
        ("P_a", "GND1", "GND2", 1.0, 10_000_000),
        ("P_b", "GND1", "GND2", 5.0, 10_000_000),
        ("L3", "GND2", "UAV2", 1.0, 10_000_000),
    ])


def test_parallel_hop_follows_load_not_delay():
    """决策 3：P_a 时延更小，但已占 80%；重选应选空闲的 P_b。"""
    g = _parallel_middle()
    fp = _flow(("UAV1", "UAV2"), [_svc("S1", "UAV1", "UAV2", 1_000_000)], [["L1", "P_a", "L3"]])
    state = CapacityState.from_graph(g)
    state.load = {_load_key("P_a", "GND1", "GND2"): 8_000_000}
    assert resolve_parallel(fp, ["L1", "P_a", "L3"], state) == ["L1", "P_b", "L3"]


def test_access_hops_are_pinned():
    """首/末跳是主接入（N0 钉死），即使并行备选更空闲也不换。"""
    g = _parallel_middle()
    fp = _flow(("UAV1", "UAV2"), [_svc("S1", "UAV1", "UAV2", 1_000_000)], [["L1", "P_a", "L3"]])
    state = CapacityState.from_graph(g)
    state.load = {_load_key("L1", "UAV1", "GND1"): 8_000_000}
    resolved = resolve_parallel(fp, ["L1", "P_a", "L3"], state)
    assert resolved[0] == "L1" and resolved[-1] == "L3"


def test_parallel_resolution_rejects_qos_breaking_alternative():
    """安全网：更空闲的并行边若破坏静态 QoS（时延超标），退回原候选。"""
    g = _graph([
        ("L1", "UAV1", "GND1", 1.0, 10_000_000),
        ("P_a", "GND1", "GND2", 1.0, 10_000_000),
        ("P_slow", "GND1", "GND2", 500.0, 10_000_000),
        ("L3", "GND2", "UAV2", 1.0, 10_000_000),
    ])
    fp = _flow(("UAV1", "UAV2"), [_svc("S1", "UAV1", "UAV2", 1_000_000, delay=100.0)],
               [["L1", "P_a", "L3"]])
    state = CapacityState.from_graph(g)
    state.load = {_load_key("P_a", "GND1", "GND2"): 8_000_000}
    assert resolve_parallel(fp, ["L1", "P_a", "L3"], state) == ["L1", "P_a", "L3"]


def test_parallel_resolution_skips_insufficient_bandwidth():
    """带宽不够需求的并行边不进入重选池（与 N2 的带宽优先口径一致）。"""
    g = _graph([
        ("L1", "UAV1", "GND1", 1.0, 10_000_000),
        ("P_a", "GND1", "GND2", 1.0, 10_000_000),
        ("P_narrow", "GND1", "GND2", 1.0, 1_000_000),
        ("L3", "GND2", "UAV2", 1.0, 10_000_000),
    ])
    fp = _flow(("UAV1", "UAV2"), [_svc("S1", "UAV1", "UAV2", 5_000_000)], [["L1", "P_a", "L3"]])
    state = CapacityState.from_graph(g)
    state.load = {_load_key("P_a", "GND1", "GND2"): 4_000_000}
    assert resolve_parallel(fp, ["L1", "P_a", "L3"], state) == ["L1", "P_a", "L3"]


# ----------------------------------------------------------------------------- 惩罚集
def test_parallel_resolution_cannot_revive_penalized_path():
    """实测违约的路径（P_a 版）不得被并行重选拉回：候选 P_b 版应保留。

    回归用例：此前惩罚集只在静态候选上过滤，并行重选会把 P_b 版重选回 P_a 版，
    纠正轮原地打转（`tests/test_reroute_loop.py::test_verify_mismatch_*` 捕获到）。
    """
    g = _parallel_middle()
    fp = _flow(("UAV1", "UAV2"), [_svc("S1", "UAV1", "UAV2", 1_000_000)], [["L1", "P_b", "L3"]])
    state = CapacityState.from_graph(g)
    state.load = {_load_key("P_b", "GND1", "GND2"): 8_000_000}
    excluded = {("L1", "P_a", "L3")}
    assert resolve_parallel(fp, ["L1", "P_b", "L3"], state, excluded) == ["L1", "P_b", "L3"]


# ----------------------------------------------------------------------------- 确定性
def test_plan_is_deterministic_and_paths_are_valid():
    """纯函数契约：同输入两次 plan() 结果一致，且每条路径都连续合法。"""
    g = _two_routes()
    flows = group_services_by_flow([
        _svc("S1", "UAV1", "UAV2", 3_000_000),
        _svc("S2", "UAV2", "UAV1", 3_000_000),
    ])
    cfg = PlanConfig(candidate_path_count=4, bandwidth_headroom=0.2)
    first = plan(flows, g, cfg)
    second = plan(flows, g, cfg)
    assert {k: v.path for k, v in first.items()} == {k: v.path for k, v in second.items()}
    for fp in first.values():
        assert fp.path is not None
        assert validate_path(g, fp.path, fp.flow_key[0], fp.flow_key[1]) == []
