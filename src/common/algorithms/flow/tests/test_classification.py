"""F1/F2/F3 分类单测（`flow_classification.py`）。"""
import networkx as nx

from common.algorithms.flow.classification import (
    classify_flow,
    per_uav_demand,
    uav_access_links,
)
from common.algorithms.flow.models import FlowClass
from common.modeling.models import Requirement, Service


def _graph():
    g = nx.MultiGraph()
    for nd, t in (("UAV1", "uav"), ("UAV2", "uav"),
                  ("GND1", "ground"), ("GND2", "ground")):
        g.add_node(nd, node_type=t)

    def e(u, v, lid, bw):
        g.add_edge(
            u, v, key=lid, link_id=lid, link_type="microwave",
            delay_ms=1.0, jitter_ms=0.5, bandwidth_bps=bw,
            ber=1e-6, packet_loss_rate=0.0005, delay=1.0,
        )

    e("UAV1", "GND1", "L1", 10_000_000)
    e("UAV2", "GND2", "L2", 10_000_000)
    e("GND1", "GND2", "L3", 100_000_000)
    return g


def _svc(sid, src, dst, bw, pri=4, cat="test"):
    return Service(
        service_id=sid, src_node_id=src, dst_node_id=dst,
        priority=pri, category=cat,
        requirement=Requirement(
            delay_ms=100, jitter_ms=10, bandwidth_bps=bw,
            ber=1e-5, packet_loss_rate=0.01,
        ),
    )


def _classify(graph, services):
    return classify_flow(services, uav_access_links(graph), per_uav_demand(services))


def test_classify_f3():
    g = _graph()
    svcs = [_svc("TSV1", "UAV1", "UAV2", 1_000_000)]
    assert _classify(g, svcs) == FlowClass.F3


def test_classify_f1_test_only_over_capacity():
    g = _graph()
    svcs = [_svc("TSV1", "UAV1", "UAV2", 12_000_000)]
    assert _classify(g, svcs) == FlowClass.F1


def test_classify_f2_background_pushes_over():
    g = _graph()
    svcs = [
        _svc("TSV1", "UAV1", "UAV2", 1_000_000),
        _svc("BGV1", "UAV1", "UAV2", 10_000_000, cat="background"),
    ]
    assert _classify(g, svcs) == FlowClass.F2


def test_classify_f1_wins_over_f2_regardless_of_endpoint_order():
    """F1 优先于 F2：同一 flow 的两端分别被判 F1 / F2 时，整体必须是 F1。

    回归用例（顺序依赖 bug）：旧实现按 service 逐条「首个命中即返回」，
    若先访问到 F2 那一端就返回 F2，把另一端的 F1（更严重的物理墙）掩盖掉。

    构造（UAV1/UAV2/UAV3 接入容量均 10M）：
    - (UAV2, 出向) → test-only 5M ≤ 容量，但 test+bg 12M > 容量 → **F2**
    - (UAV1, 入向) → test-only 12M > 容量（5M 来自本 flow + 7M 来自别的 flow）→ **F1**

    被分类的 flow 是 (UAV1,UAV2)；TSV2/UAV3 属于另一个 flow，只参与
    `per_uav_demand` 的 node 级聚合，不参与本 flow 的分类。
    """
    g = _graph()
    g.add_node("UAV3", node_type="uav")
    g.add_edge("UAV3", "GND1", key="L4", link_id="L4", link_type="microwave",
                delay_ms=1.0, jitter_ms=0.5, bandwidth_bps=10_000_000,
                ber=1e-6, packet_loss_rate=0.0005, delay=1.0)
    all_services = [
        # —— flow (UAV1, UAV2)：被分类的对象 ——
        _svc("TSV1", "UAV2", "UAV1", 5_000_000),
        _svc("BGV1", "UAV2", "UAV1", 7_000_000, cat="background"),
        # —— flow (UAV1, UAV3)：只贡献 node 级聚合 ——
        _svc("TSV2", "UAV3", "UAV1", 7_000_000),
    ]
    flow_services = [s for s in all_services if s.service_id in ("TSV1", "BGV1")]
    access = uav_access_links(g)
    demand = per_uav_demand(all_services)

    assert classify_flow(flow_services, access, demand) == FlowClass.F1
    # 交换 test 业务顺序，结论不变（不再依赖遍历顺序）
    assert classify_flow(
        [flow_services[1], flow_services[0]], access, demand,
    ) == FlowClass.F1


def test_classify_checks_both_directions_of_same_node():
    """同一个 UAV 的出向/入向要分别判定（flow 内业务可双向）。

    UAV1 出向 test-only 仅 1M（不超容），入向 test-only 12M（超容）→ 必须判 F1。
    若只按「节点」判一次、或只判其中一个方向，会漏掉入向的 F1。
    """
    g = _graph()
    svcs = [
        _svc("TSV1", "UAV1", "UAV2", 1_000_000),
        _svc("TSV2", "UAV2", "UAV1", 12_000_000),
    ]
    assert _classify(g, svcs) == FlowClass.F1


def test_classify_ignores_duplicate_direction_pairs():
    """同一 (节点,方向) 被多条业务重复触达时，判定只算一次。

    两条同向 test 业务触达同一个 (节点,方向)：重复求值不改变结论。
    """
    g = _graph()
    svcs = [
        _svc("TSV1", "UAV1", "UAV2", 6_000_000),
        _svc("TSV2", "UAV1", "UAV2", 6_000_000),
    ]
    # UAV1 出向 test-only = 12M > 容量 10M → F1
    assert _classify(g, svcs) == FlowClass.F1


def test_classify_no_test_service_is_f3():
    """纯背景 flow 没有要保的业务，判 F3（不参与容量优化）。"""
    g = _graph()
    svcs = [_svc("BGV1", "UAV1", "UAV2", 50_000_000, cat="background")]
    assert _classify(g, svcs) == FlowClass.F3


def test_access_links_pick_widest_adjacent_link():
    """一个 UAV 有多条接入链路时取最粗那条（判 F1/F2 的乐观上界口径）。"""
    g = _graph()
    g.add_edge("UAV1", "GND2", key="L9", link_id="L9", link_type="microwave",
                delay_ms=1.0, jitter_ms=0.5, bandwidth_bps=50_000_000,
                ber=1e-6, packet_loss_rate=0.0005, delay=1.0)
    access = uav_access_links(g)
    assert access["UAV1"] == ("L9", 50_000_000)
    assert access["UAV2"] == ("L2", 10_000_000)


def test_per_uav_demand_splits_test_only_and_all():
    """test-only 与 test+bg 两档需求分开统计；无需求的业务不计入。"""
    svcs = [
        _svc("TSV1", "UAV1", "UAV2", 1_000_000),      # UAV1 出向 / UAV2 入向
        _svc("BGV1", "UAV1", "UAV2", 2_000_000, cat="background"),
        _svc("TSV2", "UAV2", "UAV1", 3_000_000),      # UAV2 出向 / UAV1 入向
    ]
    demand = per_uav_demand(svcs)
    # 出向：UAV1 只有 TSV1 的 1M（test-only）；UAV2 有 TSV2 的 3M
    assert demand.out_test_only["UAV1"] == 1_000_000
    assert demand.out_all["UAV1"] == 3_000_000       # TSV1 1M + BGV1 2M
    assert demand.out_test_only["UAV2"] == 3_000_000
    assert demand.out_all["UAV2"] == 3_000_000
    # 入向：UAV2 有 TSV1 的 1M + BGV1 的 2M；UAV1 有 TSV2 的 3M
    assert demand.in_test_only["UAV2"] == 1_000_000
    assert demand.in_all["UAV2"] == 3_000_000
    assert demand.in_test_only["UAV1"] == 3_000_000
    assert demand.in_all["UAV1"] == 3_000_000
    # 缺键返回 0（defaultdict 口径）
    assert demand.out_test_only["UAV3"] == 0
