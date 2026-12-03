"""链路索引：`link_id` -> `(u, v)` / 边属性的 O(1) 查表。

**为什么需要**：仿真器的 `linkId` 就是 MultiGraph 的**边 key**（`build_graph` 里
`key=l.link_id`），但 NetworkX **没有**「按 key 直接取边」的 API——`get_edge_data`
要先知道两端节点。于是历史上只能线性扫全图：

```python
for u, v, key in graph.edges(keys=True):   # ← O(E)
    if key == link_id: return (u, v)
```

而这条路径在热路径上被高频调用：
- `link_endpoints` ← `directional_demand`（每 flow 每跳每业务）← `recompute` /
  `place_flow` / 达标判定；
- `edge_data_by_link_id` ← `compose_qos` + `path_cost`（每候选每跳）。

实测（sce10，491 flow / 500 边）：这条 O(E) 扫描占了 `plan()` 全部耗时的
**约 85%**（`plan()` 43.8s → 6.4s，快 6.96x）。改成 O(1) 查表后结果**逐 flow
完全一致**（路径 / 分类 / degraded 三项均相同）。

**缓存放在 `graph.graph['link_index']`**：NetworkX 的图级属性字典是放图元数据的
标准位置，且随图对象一起被丢弃，不会跨快照串味。

**失效前提**：索引在首次访问时构建，之后图必须**只读**。本项目里主图由
`build_graph` 一次性构建、之后只读（已核查 `src/` 下只有 `build_graph` 与
`k_shortest._simple_projection` 会加边，后者建的是**独立的投影图**，与主图无关）。
若将来出现「建好图后再改边」的用法，必须显式 `invalidate_link_index(graph)`。
"""
from __future__ import annotations

import networkx as nx

#: 图级属性字典里的索引键名。
LINK_INDEX_KEY = "link_index"


def link_index(graph: nx.MultiGraph) -> dict[str, tuple[str, str]]:
    """`link_id` -> `(u, v)` 索引；不存在则构建并挂在 `graph.graph` 上。"""
    idx = graph.graph.get(LINK_INDEX_KEY)
    if idx is None:
        idx = {key: (u, v) for u, v, key in graph.edges(keys=True)}
        graph.graph[LINK_INDEX_KEY] = idx
    return idx


def require_link_ends(graph: nx.MultiGraph, link_id: str) -> tuple[str, str]:
    """`link_id` -> `(u, v)`；不在图中抛 `KeyError`（统一文案）。

    链路端点与边属性的查表**只有这一处实现**：`algorithms/topology/graph.py` 的
    `link_endpoints` 与 `modeling/path_qos.py` 的 `edge_data_by_link_id` 都走它。
    """
    try:
        return link_index(graph)[link_id]
    except KeyError:
        raise KeyError(f"链路 {link_id} 不在图中") from None


def invalidate_link_index(graph: nx.MultiGraph) -> None:
    """图被修改后丢弃索引（下次访问自动重建）。

    **当前主图不需要调用**——它构建后只读。留作「建好图后再改边」场景的护栏。
    """
    graph.graph.pop(LINK_INDEX_KEY, None)
