"""已装路径占用聚合单测（`installed_load`）。"""
import networkx as nx

from common.algorithms.topology.capacity import installed_load
from common.modeling.models import Requirement, Service


def _graph():
    """UAV1 —(L1)— GND1 —(L2)— GND2，(L3) 是 UAV1 的第二条接入链路。"""
    g = nx.MultiGraph()
    for node, ntype in (("UAV1", "uav"), ("GND1", "ground"), ("GND2", "ground")):
        g.add_node(node, node_type=ntype)
    for u, v, lid, bw in (("UAV1", "GND1", "L1", 10_000_000),
                          ("GND1", "GND2", "L2", 20_000_000),
                          ("UAV1", "GND2", "L3", 42_000)):
        g.add_edge(u, v, key=lid, link_id=lid, link_type="microwave",
                   delay_ms=1.0, jitter_ms=1.0, bandwidth_bps=bw,
                   ber=1e-6, packet_loss_rate=0.001, delay=1.0)
    return g


def _svc(sid, src, dst, bw):
    return Service(
        service_id=sid, src_node_id=src, dst_node_id=dst,
        requirement=Requirement(
            delay_ms=100, jitter_ms=10, bandwidth_bps=bw,
            ber=1e-5, packet_loss_rate=0.01,
        ),
    )


def test_installed_load_sums_same_direction_and_keeps_endpoints():
    g = _graph()
    flows = {("UAV1", "GND2"): [
        _svc("A", "UAV1", "GND2", 4_000_000),
        _svc("B", "UAV1", "GND2", 3_000_000),
    ]}
    load = installed_load(flows, {("UAV1", "GND2"): ["L1", "L2"]}, g)
    # 同向业务叠加：L1 上 UAV1→GND1 = 4M + 3M
    assert load.load_of("L1", "UAV1", "GND1") == 7_000_000
    assert load.load_of("L1", "GND1", "UAV1") == 0
    # 末跳方向随业务方向
    assert load.load_of("L2", "GND1", "GND2") == 7_000_000
    # flow 数：一条 flow 走两条链路
    assert load.flow_counts == {"L1": 1, "L2": 1}


def test_installed_load_splits_opposite_directions():
    g = _graph()
    flows = {("GND2", "UAV1"): [
        _svc("A", "GND2", "UAV1", 4_000_000),
        _svc("B", "UAV1", "GND2", 3_000_000),
    ]}
    load = installed_load(flows, {("GND2", "UAV1"): ["L2", "L1"]}, g)
    assert load.load_of("L1", "UAV1", "GND1") == 3_000_000
    assert load.load_of("L1", "GND1", "UAV1") == 4_000_000


def test_installed_load_accepts_reversed_installed_path():
    """仿真器存的路径方向可能与本端 flow_key 相反 → 也要算得出占用。"""
    g = _graph()
    flows = {("GND2", "UAV1"): [_svc("A", "GND2", "UAV1", 4_000_000)]}
    load = installed_load(flows, {("GND2", "UAV1"): ["L1", "L2"]}, g)
    assert load.load_of("L1", "GND1", "UAV1") == 4_000_000


def test_installed_load_skips_invalid_paths():
    """链路已断 / 不连续的现状路径跳过，不抛异常。"""
    g = _graph()
    flows = {("UAV1", "GND2"): [_svc("A", "UAV1", "GND2", 4_000_000)]}
    # L404 不在图里 → 路径失效
    load = installed_load(flows, {("UAV1", "GND2"): ["L404"]}, g)
    assert load.by_direction == {}
    assert load.flow_counts == {}
    # 没有路径的 flow 同样跳过
    load2 = installed_load(flows, {("UAV1", "GND2"): []}, g)
    assert load2.by_direction == {}


def test_installed_load_counts_flow_once_per_link():
    g = _graph()
    flows = {
        ("UAV1", "GND2"): [_svc("A", "UAV1", "GND2", 1_000_000)],
        ("GND2", "UAV1"): [_svc("B", "GND2", "UAV1", 1_000_000)],
    }
    load = installed_load(flows, {
        ("UAV1", "GND2"): ["L1", "L2"],
        ("GND2", "UAV1"): ["L2", "L1"],
    }, g)
    assert load.flow_counts == {"L1": 2, "L2": 2}
