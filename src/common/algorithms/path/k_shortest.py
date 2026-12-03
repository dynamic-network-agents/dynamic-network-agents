"""Yen K-最短路径（基于 NetworkX `shortest_simple_paths`）。

`shortest_simple_paths` 不支持 MultiGraph，故先将并行边折叠成简单图
（每对节点保留权重最小的一条），再求 K-最短路径。
"""
from __future__ import annotations

import networkx as nx


def _simple_projection(graph: nx.MultiGraph, weight: str) -> nx.Graph:
    """把 MultiGraph 折叠成简单图：每对节点保留 `weight` 最小的一条边。

    **暂不做投影缓存**（实测：见下）。此函数在每个 flow 的每次 K-最短调用
    都会重建一遍投影图，N 个 flow 就是 N 次 O(V+E) 重建。

    实测（sce05 172 flow / sce10 491 flow，K=10）：
    - 投影重建占 `k_shortest_paths` 总耗时的 **3~4%**；
    - 真正的大头是 `nx.shortest_simple_paths` 内部的 Yen 算法本身
      （「O(1) 链路索引」落地后，`_bidirectional_dijkstra` 占剩余耗时的
      **约 89%**）；
    - 把投影提到 `plan()` 层缓存的实测边际收益仅 **1.01x**。

    **触发优化的条件**（满足任一即值得重做）：
    1. **K-最短本身变快**（换更快的 K-最短实现 / 加启发式剪枝 / K 显著调小）
       → 投影占比随之上升，可能突破 10~20%；
    2. **flow 数与边数同时大幅增长**（如 flow 数上 1000 且边数上 5000）
       → N 次 O(E) 重建的绝对开销开始显著；
    3. profile 实测 `k_shortest_paths` 的总耗时进入闭环关键路径预算
       （当前 `plan()` 在 sce10 上约 5s，闭环 `settle_sec` 默认 10s）。

    **优化方向（按推荐度）**：
    1. **显式传入投影图**——把 `plan()` 里算好的投影图作为参数传给
       `candidate_paths` → `k_shortest_paths`，**不引入任何跨调用缓存**，
       保持「规划器是纯函数」的契约（见 `planner.py` docstring），这是首选；
    2. 退而求其次才用 `functools.lru_cache` 之类的全局缓存，但需先解决
       「缓存键 = 图身份」在图被替换/修改时的失效问题（可参照
       `common/modeling/graph_index.py` 的失效护栏思路）；
    3. **不要**用「就地改写主图、加个投影字段」的方式——会污染主图，
       且主图是只读的（见 `graph_index.py` 的失效前提）。
    """
    simple = nx.Graph()
    simple.add_nodes_from(graph.nodes())
    for u, v, data in graph.edges(data=True):
        w = data.get(weight, 0.0)
        if simple.has_edge(u, v):
            if w < simple[u][v]["weight"]:
                simple[u][v]["weight"] = w
        else:
            simple.add_edge(u, v, weight=w)
    return simple


def k_shortest_paths(
    graph: nx.MultiGraph,
    src: str,
    dst: str,
    k: int,
    weight: str = "delay",
) -> list[list[str]]:
    """返回最多 k 条无环 s-t 路径（节点序列，按权重升序）。

    src == dst、src/dst 不在图中时返回空列表。
    """
    if src == dst or src not in graph or dst not in graph:
        return []
    simple = _simple_projection(graph, weight)
    paths: list[list[str]] = []
    try:
        for path in nx.shortest_simple_paths(simple, src, dst, weight="weight"):
            paths.append(path)
            if len(paths) >= k:
                break
    except nx.NetworkXNoPath:
        pass
    return paths
