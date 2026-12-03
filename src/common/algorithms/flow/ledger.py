"""规划期容量账本：图 + 单向容量表 + 当前方向负载。

**与 `common/algorithms/topology/capacity.py` 的分工**：后者是**原子记账原语**
（方向需求怎么算、负载怎么加减、装不装得下），本模块是**规划期账本对象**
——把「图 + 容量表 + 当前负载」打包，并在其上提供规划期要用的账本操作。

**账本操作都是「返回新账本」**（`without_flow` / `with_flow` / `with_load`），
便于局部搜索在不污染当前账本的前提下试算候选路径。

**为什么单独成文件**：账本带 NetworkX 图依赖、且承载的是**算法**（增量试算），
与 `flow/models.py` 的「规划域纯模型」不是一类东西。
"""
from __future__ import annotations

from dataclasses import dataclass, field

import networkx as nx

from common.algorithms.topology.capacity import (
    DirKey,
    add_load,
    capacity_map,
    directional_demand,
    fits,
    remove_load,
)
from common.modeling.flow import FlowKey
from common.modeling.models import Service


def _prune_zero(load: dict[DirKey, int]) -> dict[DirKey, int]:
    """去掉值为 0 的方向键。

    减载（`remove_load`）会留下 0 值残键，而全量 `recompute` 从空 dict 重建、
    不会有这些键。抹平后，「增量账本」与「全量账本」的**键集合**也一致，
    于是「增量 == 全量」可以成为可断言的不变量。
    """
    return {k: v for k, v in load.items() if v}


@dataclass
class CapacityState:
    """容量账本：图 + 单向容量表 + 当前方向负载。

    规划期的容量判断都读同一份账本（原先这些参数在六个函数间反复传递），
    负载随贪心放置累积。
    """

    graph: nx.MultiGraph
    capacity: dict[str, int] = field(default_factory=dict)   # link_id -> 单向带宽
    load: dict[DirKey, int] = field(default_factory=dict)    # (link_id, sign) -> 已占带宽

    @classmethod
    def from_graph(cls, graph: nx.MultiGraph) -> "CapacityState":
        """按图建一份空账本（负载为 0）。"""
        return cls(graph=graph, capacity=capacity_map(graph), load={})

    def demand(self, services: list[Service], path: list[str], flow_src: str) -> dict[DirKey, int]:
        """这些业务走这条路径时的方向需求。"""
        return directional_demand(flow_src, services, path, self.graph)

    def add(self, demand: dict[DirKey, int]) -> None:
        """把一份方向需求累加进负载（就地修改）。"""
        add_load(self.load, demand)

    def fits(self, demand: dict[DirKey, int], bandwidth_headroom: float) -> bool:
        """叠加后是否仍不超过 `bw·(1-ρ)`。"""
        return fits(demand, self.load, self.capacity, bandwidth_headroom)

    def with_load(self, load: dict[DirKey, int]) -> "CapacityState":
        """换一份负载（同图同容量表），用于「试算某个候选」而不污染当前账本。"""
        return CapacityState(graph=self.graph, capacity=self.capacity, load=load)

    def without_flow(self, flow_plan, path: list[str] | None = None) -> "CapacityState":
        """基底账本：当前负载**去掉该 flow 自己的占用**（`path` 缺省用计划里的路径）。

        局部搜索用它做「假如这条 flow 换路」的试算基底：换一条路径只改这条 flow
        的占用，其余 flow 的占用不变，所以基底账本 + 新路径占用 = 试算账本，
        无需全量 `recompute`。
        """
        effective = flow_plan.path if path is None else path
        load = dict(self.load)
        if effective:
            remove_load(
                load,
                self.demand(flow_plan.services, effective, flow_plan.flow_key[0]),
            )
        return self.with_load(_prune_zero(load))

    def with_flow(self, flow_plan, path: list[str] | None) -> "CapacityState":
        """账本 + 该 flow 放在 `path` 上的方向占用（试算候选路径用）。"""
        load = dict(self.load)
        if path:
            add_load(
                load,
                self.demand(flow_plan.services, path, flow_plan.flow_key[0]),
            )
        return self.with_load(_prune_zero(load))

    def recompute(self, plans: dict[FlowKey, "FlowPlan"]) -> dict[DirKey, int]:
        """按当前各 flow 的路径重算整份负载（返回新 dict，不改本账本）。"""
        return self.recompute_with_paths(
            plans, {key: flow_plan.path for key, flow_plan in plans.items()},
        )

    def recompute_with_paths(
        self,
        plans: dict[FlowKey, "FlowPlan"],
        paths: dict[FlowKey, list[str] | None],
    ) -> dict[DirKey, int]:
        """按给定路径重算整份负载。

        `paths` 是**完整**的 `flow_key -> 路径` 映射；不在表里的 flow 按「无路径」计
        （不占容量），与 `weighted_score_with_paths` 的口径一致。
        """
        load: dict[DirKey, int] = {}
        for key, flow_plan in plans.items():
            path = paths.get(key)
            if path:
                add_load(
                    load,
                    directional_demand(
                        flow_plan.flow_key[0], flow_plan.services, path, self.graph,
                    ),
                )
        return load
