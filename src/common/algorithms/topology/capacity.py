"""方向性链路容量记账（全双工 TBF，按方向）。

仿真器 `apply_link` 对链路两端各挂一个 `rate=bw` 的 TBF，A→B 与 B→A 是
两个独立令牌桶，所以容量必须**按方向**记账，不能把两方向加总后对一个 bw。

方向键 `(link_id, sign)`：sign 由该跳 `(tail, head)` 按节点 id 字典序定
（`tail < head` → +1，否则 -1）。两个方向各自与 `bw*(1-rho)` 比较。

口径：容量记账用**求和**（同 flow 多业务叠加在同一链路上，负载相加），
与静态 QoS 判定用的漏斗带宽 `B=min b` 不同，勿混用。

**两种负载视图**（同一套记账原语，两种键）：

| 视图 | 函数 | 键 | 用途 |
|---|---|---|---|
| 规划期 | `directional_demand` + `CapacityState` | `(link_id, sign)` | 贪心放置 / 局部搜索试算 |
| 快照期 | `installed_load` | `(link_id, tail, head)` | **已装路径**的现状占用（观测日志） |
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

import networkx as nx

from common.algorithms.topology.graph import link_endpoints, normalize_path
from common.modeling.flow import FlowKey
from common.modeling.models import Service

DirKey = tuple[str, int]


def capacity_map(graph: nx.MultiGraph) -> dict[str, int]:
    """link_id -> 单方向带宽（bps）。"""
    out: dict[str, int] = {}
    for _u, _v, key, data in graph.edges(keys=True, data=True):
        out[key] = int(data.get("bandwidth_bps", 0))
    return out


def _dir_sign(tail: str, head: str) -> int:
    return 1 if tail < head else -1


def directional_demand(
    flow_src: str,
    services: list[Service],
    path: list[str],
    graph: nx.MultiGraph,
) -> dict[DirKey, int]:
    """flow 在 path 各链路上的方向需求（bps，含 test 与 background）。

    `flow_src` 是 flow 的名义源（无序对里字典序较小者）；服务方向与之相反时
    按反向遍历 path。

    **这里是「并发负载求和」的唯一口径**：同一 flow 的多条业务同时发流、共用
    同一条链路，同向负载相加（跨业务、跨 flow 都一样，见 `add_load`）。与之
    相对，`common/modeling/flow.py` 的 `flow_requirement` 取 max——那是「逐业务
    漏斗判定」的聚合，两者不是一回事（详见 flow.py 模块 docstring）。
    """
    total: dict[DirKey, int] = defaultdict(int)
    for s in services:
        bps = int(s.requirement.bandwidth_bps) if s.requirement else 0
        if bps <= 0:
            continue
        reverse = s.src_node_id != flow_src
        seq = list(reversed(path)) if reverse else list(path)
        current = s.src_node_id
        for lid in seq:
            u, v = link_endpoints(graph, lid)
            if current not in (u, v):
                raise ValueError(
                    f"路径与业务 {s.service_id} 不连续：{current} 不在 {lid} 端点 ({u}, {v})"
                )
            tail = current
            head = v if u == current else u
            total[(lid, _dir_sign(tail, head))] += bps
            current = head
    return dict(total)


def _apply(load: dict[DirKey, int], demand: dict[DirKey, int], sign: int) -> None:
    """按 `sign`（+1 累加 / -1 扣减）把一份方向需求作用到负载上。"""
    for k, v in demand.items():
        load[k] = load.get(k, 0) + sign * v


def add_load(load: dict[DirKey, int], demand: dict[DirKey, int]) -> None:
    """把一份方向需求累加进负载。"""
    _apply(load, demand, 1)


def remove_load(load: dict[DirKey, int], demand: dict[DirKey, int]) -> None:
    """把一份方向需求从负载里扣掉。"""
    _apply(load, demand, -1)


def fits(
    demand: dict[DirKey, int],
    load: dict[DirKey, int],
    capacity: dict[str, int],
    rho: float = 0.2,
) -> bool:
    """方向需求叠加后是否不超过 `bw*(1-rho)`。"""
    for (lid, sign), d in demand.items():
        cap = capacity.get(lid, 0) * (1.0 - rho)
        if load.get((lid, sign), 0) + d > cap:
            return False
    return True


def utilization(
    load: dict[DirKey, int],
    capacity: dict[str, int],
) -> dict[DirKey, float]:
    out: dict[DirKey, float] = {}
    for (lid, sign), v in load.items():
        cap = capacity.get(lid, 0)
        out[(lid, sign)] = (v / cap) if cap > 0 else 0.0
    return out


def max_utilization(load: dict[DirKey, int], capacity: dict[str, int]) -> float:
    """负载的最大方向利用率（空负载返回 0.0）。"""
    best = 0.0
    for (lid, _sign), v in load.items():
        cap = capacity.get(lid, 0)
        if cap > 0:
            best = max(best, v / cap)
    return best


@dataclass
class InstalledLoad:
    """**已装路径**上的链路占用（快照期观测用）。

    - `by_direction`：键 `(link_id, tail, head)` → 该方向已占带宽（bps）；
      方向用端点显式表达，日志里能直接读成「谁→谁」。
    - `flow_counts`：`link_id` → 经过该链路的 flow 数（不分方向）。

    与规划期账本（`CapacityState.load`，键是 `(link_id, sign)`）是**同一份
    数字的两种视图**：口径一致（并发负载求和、按方向记账），只是键不同。
    """

    by_direction: dict[tuple[str, str, str], int] = field(default_factory=dict)
    flow_counts: dict[str, int] = field(default_factory=dict)

    def load_of(self, link_id: str, tail: str, head: str) -> int:
        """某链路某方向的占用（无记录返回 0）。"""
        return self.by_direction.get((link_id, tail, head), 0)


def installed_load(
    flows: dict[FlowKey, list[Service]],
    paths: dict[FlowKey, list[str] | None],
    graph: nx.MultiGraph,
) -> InstalledLoad:
    """按**已装路径**算出的方向负载（与容量账本同口径）。

    与 `directional_demand` 用同一套记账原语，差别只有两点：

    1. 键的方向用**端点显式表达** `(link_id, tail, head)`（便于按「谁→谁」展示）；
    2. 路径不合法（链路已断/不连续）时**跳过该 flow**，不抛异常 ——
       快照期的现状路径本来就可能失效，那属于「修复」范畴，不是记账错误。

    负载是**需求侧**的（各业务 `requirement.bandwidth_bps` 之和），
    **不是实测吞吐**；仿真器公开 API 不提供链路级实测流量。
    """
    out = InstalledLoad()
    for key, services in flows.items():
        path = paths.get(key)
        if not path:
            continue
        normalized = normalize_path(graph, key, path)
        if normalized is None:
            continue
        demand = directional_demand(key[0], services, normalized, graph)
        if not demand:
            continue
        used_links: set[str] = set()
        for (link_id, sign), bps in demand.items():
            u, v = link_endpoints(graph, link_id)
            if sign > 0:                       # sign=+1 ⇒ tail < head
                tail, head = (u, v) if u < v else (v, u)
            else:                              # sign=-1 ⇒ tail > head
                tail, head = (v, u) if u < v else (u, v)
            slot = (link_id, tail, head)
            out.by_direction[slot] = out.by_direction.get(slot, 0) + bps
            used_links.add(link_id)
        for link_id in used_links:
            out.flow_counts[link_id] = out.flow_counts.get(link_id, 0) + 1
    return out
