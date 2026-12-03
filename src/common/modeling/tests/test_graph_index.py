"""链路索引（`link_id` -> 端点 / 边属性）单测：O(1) 查表与原语义一致。"""
import networkx as nx
import pytest

from common.algorithms.topology.graph import link_endpoints
from common.modeling.graph_index import (
    LINK_INDEX_KEY,
    invalidate_link_index,
    link_index,
    require_link_ends,
)
from common.modeling.path_qos import edge_data_by_link_id


def _graph():
    G = nx.MultiGraph()
    G.add_edge("s", "a", key="L1", delay=1.0, bandwidth_bps=8_000_000)
    G.add_edge("a", "t", key="L2", delay=2.0, bandwidth_bps=16_000_000)
    G.add_edge("s", "t", key="L3", delay=3.0, bandwidth_bps=32_000_000)
    return G


def test_link_index_maps_ids_to_endpoints():
    G = _graph()
    idx = link_index(G)
    assert idx["L1"] == ("s", "a")
    assert idx["L2"] == ("a", "t")
    assert idx["L3"] == ("s", "t")


def test_link_index_is_cached_on_graph():
    G = _graph()
    first = link_index(G)
    second = link_index(G)
    assert first is second                      # 同一份，不重复构建
    assert G.graph[LINK_INDEX_KEY] is first     # 挂在图上


def test_link_endpoints_uses_index_and_matches_linear_scan():
    G = _graph()
    for lid in ("L1", "L2", "L3"):
        u, v = link_endpoints(G, lid)
        # 与「线性扫全图」的旧语义逐项一致
        expected = next((a, b) for a, b, k in G.edges(keys=True) if k == lid)
        assert (u, v) == expected


def test_link_endpoints_unknown_raises_key_error():
    G = _graph()
    with pytest.raises(KeyError, match="链路 NOPE 不在图中"):
        link_endpoints(G, "NOPE")


def test_edge_data_by_link_id_uses_index():
    G = _graph()
    data = edge_data_by_link_id(G, "L2")
    assert data["bandwidth_bps"] == 16_000_000
    assert data["delay"] == 2.0


def test_edge_data_by_link_id_unknown_raises_key_error():
    G = _graph()
    with pytest.raises(KeyError, match="链路 NOPE 不在图中"):
        edge_data_by_link_id(G, "NOPE")


def test_invalidate_link_index_rebuilds_after_edge_change():
    """图被修改后必须能重建索引（主图当前是只读的，此为护栏）。"""
    G = _graph()
    assert "L4" not in link_index(G)
    G.add_edge("t", "x", key="L4")
    invalidate_link_index(G)
    assert "L4" in link_index(G)
    assert link_endpoints(G, "L4") == ("t", "x")


def test_require_link_ends_is_the_single_lookup_helper():
    """`require_link_ends` 是端点查表的唯一实现，语义与两个调用方一致。"""
    G = _graph()
    for lid in ("L1", "L2", "L3"):
        assert require_link_ends(G, lid) == link_endpoints(G, lid)
    with pytest.raises(KeyError, match="链路 NOPE 不在图中"):
        require_link_ends(G, "NOPE")
