"""快照层单元测试：主接入反推（N0）+ 空中节点剔除（N1）。"""
import pytest

from common.perception.snapshot import (
    NON_RELAYABLE_NODE_TYPES,
    SnapshotSource,
    primary_access_map,
    primary_access_of,
    sample_scope,
)
from common.modeling.models import Service


class FakeClient:
    """最小仿真器 client：只提供快照用到的四个 GET。"""

    def __init__(self, nodes, links, services):
        self._nodes = nodes
        self._links = links
        self._services = services

    def get_topology(self, type=None):
        return {"nodes": self._nodes}

    def get_links(self, **kw):
        return {"links": self._links}

    def get_services(self, **kw):
        return {"services": [
            {"serviceId": sid, "status": "running"} for sid in self._services
        ]}

    def get_service(self, sid):
        svc = dict(self._services[sid])
        svc.setdefault("requirement", {
            "delayMs": 100, "jitterMs": 10, "bandwidthBps": 1_000_000,
            "ber": 1e-5, "packetLossRate": 0.01,
        })
        svc.setdefault("path", {"pathId": "P0", "segments": svc.get("segments", [])})
        return svc


def _nodes():
    return [
        {"nodeId": "UAV1", "nodeType": "uav", "ip": "10.1.1.1", "status": "online"},
        {"nodeId": "UAV2", "nodeType": "uav", "ip": "10.1.1.2", "status": "online"},
        {"nodeId": "GND1", "nodeType": "ground", "ip": "10.2.1.1", "status": "online"},
        {"nodeId": "GND2", "nodeType": "ground", "ip": "10.2.1.2", "status": "online"},
        {"nodeId": "AIR1", "nodeType": "air", "ip": "10.3.0.1", "status": "online"},
    ]


def _links():
    def mk(lid, s, d, bw=20_000_000):
        return {
            "linkId": lid, "linkType": "microwave", "srcNodeId": s, "dstNodeId": d,
            "status": "up",
            "params": {"delayMs": 1.0, "jitterMs": 0.5, "bandwidthBps": bw,
                       "ber": 1e-6, "packetLossRate": 0.0005},
        }
    return [
        mk("L1", "UAV1", "GND1"), mk("L2", "GND1", "GND2"), mk("L3", "GND2", "UAV2"),
        mk("L4", "AIR1", "GND2"),
    ]


# --------------------------------------------------------------------------- N1
def test_snapshot_excludes_air_nodes():
    """空中节点是主机、不可中继 → 不进业务图（N1）。"""
    assert "air" in NON_RELAYABLE_NODE_TYPES
    client = FakeClient(
        _nodes(), _links(),
        {"TSV0001": {
            "serviceId": "TSV0001", "serviceType": "data", "srcNodeId": "UAV1",
            "dstNodeId": "UAV2", "priority": 4, "category": "test",
            "segments": [{"type": "link", "id": "L1"}, {"type": "link", "id": "L2"},
                          {"type": "link", "id": "L3"}],
        }},
    )
    snap = SnapshotSource(client).fetch()
    assert "AIR1" not in snap.graph
    assert snap.graph.number_of_nodes() == 4
    # AIR 的接入链路也不在图里
    assert not snap.graph.has_edge("AIR1", "GND2")


# --------------------------------------------------------------------------- N0
def test_primary_access_of_uses_flow_key_orientation():
    """已装路径按 flow_key 归一化后，首/末跳即两端主机的接入链路（N0）。"""
    ends = {"L1": ("UAV1", "GND1"), "L3": ("GND2", "UAV2")}
    # 正向：UAV1 → … → UAV2
    assert primary_access_of(["L1", "L3"], ("UAV1", "UAV2"), ends) == ("L1", "L3")
    # 反向存回（仿真器按提交顺序存）：UAV2 → … → UAV1
    assert primary_access_of(["L3", "L1"], ("UAV1", "UAV2"), ends) == ("L1", "L3")


def test_primary_access_of_returns_none_without_path():
    assert primary_access_of([], ("UAV1", "UAV2"), {}) is None
    assert primary_access_of(["L1"], ("UAV1", "UAV2"), {}) is None


def test_snapshot_computes_primary_access():
    client = FakeClient(
        _nodes(), _links(),
        {"TSV0001": {
            "serviceId": "TSV0001", "serviceType": "data", "srcNodeId": "UAV1",
            "dstNodeId": "UAV2", "priority": 4, "category": "test",
            "segments": [{"type": "link", "id": "L1"}, {"type": "link", "id": "L2"},
                          {"type": "link", "id": "L3"}],
        }},
    )
    snap = SnapshotSource(client).fetch()
    key = ("UAV1", "UAV2")
    assert snap.primary_access[key] == ("L1", "L3")


# --------------------------------------------------------------------------- 快照组装的两个纯函数
def _svc(sid, src, dst, category="test"):
    return Service(
        service_id=sid, src_node_id=src, dst_node_id=dst,
        priority=4, category=category,
    )


def test_primary_access_map_skips_flows_without_usable_path():
    """没有已装路径 / 首跳链路不在图里 → 该 flow 无主接入（不施加 N0 约束）。"""
    flows = {
        ("UAV1", "UAV2"): [_svc("TSV1", "UAV1", "UAV2")],
        ("GND1", "GND2"): [_svc("TSV2", "GND1", "GND2")],
    }
    ends = {"L1": ("UAV1", "GND1"), "L3": ("GND2", "UAV2")}
    out = primary_access_map(
        flows,
        {("UAV1", "UAV2"): ["L1", "L3"], ("GND1", "GND2"): []},
        ends,
    )
    assert out == {("UAV1", "UAV2"): ("L1", "L3")}


def test_test_scope_maps_test_services_to_flow():
    """test 采样范围：serviceId -> flow_key（背景业务不入范围）。"""
    flows = {
        ("UAV1", "UAV2"): [_svc("TSV1", "UAV1", "UAV2"), _svc("BGV1", "UAV1", "UAV2",
                                                              category="background")],
    }
    assert sample_scope(flows) == {"TSV1": ("UAV1", "UAV2")}
