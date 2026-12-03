"""图构建单元测试。"""
from common.modeling.models import Link, Node
from common.algorithms.topology.graph import (
    build_graph,
    node_path_link_options,
    node_path_to_link_ids,
)


def _nodes(*ids):
    return [Node(node_id=i, node_type="uav", status="online") for i in ids]


def _link(lid, s, d, status="up", delay=1.0, bw=8_000_000):
    from common.modeling.models import LinkParams
    return Link(
        link_id=lid, link_type="microwave", src_node_id=s, dst_node_id=d,
        status=status,
        params=LinkParams(delay_ms=delay, jitter_ms=0.5, bandwidth_bps=bw,
                          ber=0.0, packet_loss_rate=0.0),
    )


def test_build_graph_basic():
    G = build_graph(_nodes("A", "B", "C"), [_link("L1", "A", "B"), _link("L2", "B", "C")])
    assert G.number_of_nodes() == 3
    assert G.number_of_edges() == 2


def test_down_link_and_offline_node_excluded():
    nodes = _nodes("A", "B", "C") + [Node(node_id="D", status="offline")]
    links = [
        _link("L1", "A", "B"),
        _link("L2", "B", "C", status="down"),
        _link("L3", "C", "D"),  # D offline
    ]
    G = build_graph(nodes, links)
    assert G.number_of_edges() == 1
    assert G.has_edge("A", "B")


def test_excluded_link_removed():
    G = build_graph(_nodes("A", "B"), [_link("L9", "A", "B")],
                    excluded_link_ids={"L9"})
    assert G.number_of_edges() == 0


def test_excluded_node_removed():
    # EXT001 叶子节点及其入射链路一并剔除
    nodes = _nodes("A", "B", "EXT001")
    links = [_link("L1", "A", "B"), _link("L99001", "EXT001", "A")]
    G = build_graph(nodes, links, excluded_node_ids={"EXT001"})
    assert G.number_of_nodes() == 2
    assert G.number_of_edges() == 1
    assert G.has_edge("A", "B")
    assert not G.has_node("EXT001")


def test_parallel_links_multigraph():
    # 两点间两条并行链路
    G = build_graph(_nodes("A", "B"),
                    [_link("L1", "A", "B"), _link("L2", "A", "B")])
    assert G.number_of_edges() == 2


# --------------------------------------------------------------------------- 并行边择优（N2）
def _parallel_graph():
    """A—B 之间两条并行链路：L1 延迟小但带宽窄，L2 延迟大但带宽宽。"""
    G = build_graph(
        _nodes("A", "B"),
        [_link("L1", "A", "B", delay=1.0, bw=2_000_000),
         _link("L2", "A", "B", delay=5.0, bw=20_000_000)],
    )
    return G


def test_node_path_to_link_ids_prefers_bandwidth_capable_edge():
    """并行边择优：**带宽够用优先、时延次之**（N2）。

    仿真器逐业务校验 `min(路径各链路带宽) ≥ 需求`（`openapi.py:697`），
    按时延最小挑会挑中窄边 → 整条路被静态 QoS 误杀。
    """
    G = _parallel_graph()
    # 需求 10Mbps：L1(2M) 装不下、L2(20M) 装得下 → 应选 L2
    assert node_path_to_link_ids(G, ["A", "B"], prefer_bw=10_000_000) == ["L2"]
    # 不给需求带宽时按时延最小 → L1
    assert node_path_to_link_ids(G, ["A", "B"]) == ["L1"]
    # 需求 1Mbps：两条都装得下 → 仍取时延最小的 L1
    assert node_path_to_link_ids(G, ["A", "B"], prefer_bw=1_000_000) == ["L1"]


def test_node_path_link_options_lists_parallel_alternatives():
    """每一跳的并行备选都要还原出来（折叠后被压掉的备路）。"""
    G = _parallel_graph()
    options = node_path_link_options(G, ["A", "B"], prefer_bw=10_000_000)
    assert options == [["L2", "L1"]]      # 带宽够用的排前面
    options = node_path_link_options(G, ["A", "B"])
    assert options == [["L1", "L2"]]      # 无需求带宽时按时延


def test_node_path_to_link_ids_matches_options_main_pick():
    """`node_path_to_link_ids` = `node_path_link_options` 每跳首项（N2 单一来源）。

    择优规则只有一处实现（`node_path_link_options`），本函数是薄封装，
    二者的主选必须逐跳一致——不一致即说明规则被复制成了两份。
    """
    G = _parallel_graph()
    for prefer_bw in (None, 1_000_000, 10_000_000, 999_999_999):
        options = node_path_link_options(G, ["A", "B"], prefer_bw)
        assert node_path_to_link_ids(G, ["A", "B"], prefer_bw) == [options[0][0]]
