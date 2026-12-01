"""NetworkX 图构建：把节点/链路模型转成时变无向图 G(t)。

规则（对齐仿真器与 CLAUDE.md）：
- 只收 status=up 链路 + status=online 节点；
- 并行链路用 nx.MultiGraph（两点间可能多条 linkId 不同的链路）；
- 剔除外部引接节点 EXT001（合成的"外部引接点"，非业务端点，业务路径永不穿越）；
- 边属性携带 5 项链路参数 + delay 权重（最短路径用）。

注：EXT001 是建网时合成的叶子节点（nodeId 固定为 `EXT001`，仅一条光纤连
第一个地面节点），业务 src/dst 都是 UAV/AIR，本就不会穿越它；这里按 nodeId
显式剔除，避免把 1Gbps 光纤误当可用的业务链路。

**并行链路的择优规则（N2）**：仿真器允许同一对节点之间有多条链路（骨干
fiber+satcom 双路、簇内 mesh 环边×最近邻边撞车）。`node_path_to_link_ids`
原先只按 `delay` 取最小者，会挑中「时延最小但带宽更窄」的那条 → 静态 QoS
的 `min(bw) < 需求` 把整条路误杀，而另一条并行边其实可行。现在改为
**带宽够用优先、时延次之**。
"""
from __future__ import annotations

import networkx as nx

from common.modeling.flow import FlowKey
from common.modeling.models import Link, Node


def build_graph(
    nodes: list[Node],
    links: list[Link],
    excluded_link_ids: set[str] | frozenset[str] = frozenset(),
    excluded_node_ids: set[str] | frozenset[str] = frozenset(),
) -> nx.MultiGraph:
    G = nx.MultiGraph()

    online_ids = {n.node_id for n in nodes if n.online and n.node_id not in excluded_node_ids}
    for n in nodes:
        if n.online and n.node_id not in excluded_node_ids:
            G.add_node(
                n.node_id,
                name=n.name,
                node_type=n.node_type,
                ip=n.ip,
                status=n.status,
            )

    for l in links:
        if not l.up:
            continue
        if l.link_id in excluded_link_ids:
            continue
        # 两端节点不得为被剔除的外部引接节点，且必须在线、已入图
        if l.src_node_id in excluded_node_ids or l.dst_node_id in excluded_node_ids:
            continue
        if l.src_node_id not in online_ids or l.dst_node_id not in online_ids:
            continue
        p = l.params
        G.add_edge(
            l.src_node_id,
            l.dst_node_id,
            key=l.link_id,
            link_id=l.link_id,
            link_type=l.link_type,
            delay_ms=p.delay_ms if p else 0.0,
            jitter_ms=p.jitter_ms if p else 0.0,
            bandwidth_bps=p.bandwidth_bps if p else 0,
            ber=p.ber if p else 0.0,
            packet_loss_rate=p.packet_loss_rate if p else 0.0,
            delay=p.delay_ms if p else 0.0,  # 最短路径权重
        )

    return G


def parse_nodes(raw: list[dict]) -> list[Node]:
    return [Node.from_dict(n) for n in raw]


def parse_links(raw: list[dict]) -> list[Link]:
    return [Link.from_dict(l) for l in raw]


def link_endpoints(graph: nx.MultiGraph, link_id: str) -> tuple[str, str]:
    """返回链路两端节点 (u, v)。找不到抛 KeyError。"""
    for u, v, key in graph.edges(keys=True):
        if key == link_id:
            return (u, v)
    raise KeyError(f"链路 {link_id} 不在图中")

def _pick_parallel(
    options: list[tuple[str, dict]],
    prefer_bw: int | None,
) -> str:
    """并行链路里挑一条：**带宽够用优先，其次时延最小**（N2）。

    `prefer_bw` 是本 flow 的需求带宽。仿真器逐业务校验 `min(路径各链路带宽)
    ≥ 需求`（`sim_src/netsim/openapi.py:697`），若按时延最小挑到一条窄边，
    静态 QoS 会把整条路误杀，而另一条并行边可能可行。
    """
    pool = options
    if prefer_bw is not None:
        fitting = [(k, d) for k, d in options
                   if int(d.get("bandwidth_bps", 0)) >= prefer_bw]
        if fitting:
            pool = fitting
    return min(pool, key=lambda kv: kv[1].get("delay", 0.0))[0]


def node_path_link_options(
    graph: nx.MultiGraph,
    node_path: list[str],
    prefer_bw: int | None = None,
) -> list[list[str]]:
    """节点路径每一跳的**并行备选链路**（按择优顺序，首项是主选）。

    仿真器允许同一对节点之间有多条链路（骨干 fiber+satcom 双路；簇内 mesh
    的环边与最近邻边撞车也会产生并行）。Yen K-最短在 MultiGraph 上要先折叠
    成简单图，折叠会把并行边压成一条 —— 这里把备选**还原**出来，候选生成
    再展开成"单跳替换"变体，让备路真正能被选中（N2）。
    """
    options: list[list[str]] = []
    for i in range(len(node_path) - 1):
        u, v = node_path[i], node_path[i + 1]
        if not graph.has_edge(u, v):
            raise KeyError(f"节点 {u} 与 {v} 之间无链路")
        items = list(graph[u][v].items())
        ordered = sorted(items, key=lambda kv: (
            0 if (prefer_bw is not None
                   and int(kv[1].get("bandwidth_bps", 0)) >= prefer_bw) else 1,
            kv[1].get("delay", 0.0),
        ))
        options.append([k for k, _ in ordered])
    return options


def node_path_to_link_ids(
    graph: nx.MultiGraph,
    node_path: list[str],
    prefer_bw: int | None = None,
) -> list[str]:
    """节点路径 -> 链路 id 序列；每跳在并行链路中择优（带宽够用优先、时延次之）。"""
    link_ids: list[str] = []
    for i in range(len(node_path) - 1):
        u, v = node_path[i], node_path[i + 1]
        if not graph.has_edge(u, v):
            raise KeyError(f"节点 {u} 与 {v} 之间无链路")
        link_ids.append(_pick_parallel(list(graph[u][v].items()), prefer_bw))
    return link_ids


def normalize_path(
    graph: nx.MultiGraph,
    flow_key: FlowKey,
    path: list[str] | tuple[str, ...] | None,
) -> list[str] | None:
    """把路径归一化成 `flow_key[0] → flow_key[1]` 方向；不连续/链路缺失返回 None。

    仿真器存的 flow 路径方向取决于最后一次提交的顺序，可能与本端约定相反；
    容量记账（`directional_demand`）要求路径从 `flow_key[0]` 起步，故先归一化。

    （原在 `common/algorithms/flow/candidates.py`，移到这里是因为它只依赖图
    本身，`common/perception` 也要用（推导主接入链路），而 perception 只允许
    依赖 `common/modeling` + `common/algorithms.topology`。）
    """
    if not path:
        return None
    link_ids = list(path)
    if not validate_path(graph, link_ids, flow_key[0], flow_key[1]):
        return link_ids
    if not validate_path(graph, link_ids[::-1], flow_key[0], flow_key[1]):
        return link_ids[::-1]
    return None


def validate_path(graph: nx.MultiGraph, link_ids: list[str], src: str, dst: str) -> list[str]:
    """校验链路序列是否从 src 连续贯通到 dst；返回问题列表（空 = 合法）。"""
    problems: list[str] = []
    if not link_ids:
        return ["空路径"]
    current = src
    for lid in link_ids:
        try:
            u, v = link_endpoints(graph, lid)
        except KeyError:
            problems.append(f"链路 {lid} 不存在或已断开")
            continue
        if current not in (u, v):
            problems.append(f"链路 {lid} 与前一跳不连续（当前节点 {current}）")
        current = v if u == current else u
    if current != dst:
        problems.append(f"路径终点 {current} != 目的 {dst}")
    return problems
