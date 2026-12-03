"""候选路径：路径归一化 + K-最短候选生成（静态 QoS 硬过滤 + 代价排序）。

候选来源是 Yen K-最短（`k_shortest_paths`），逐条做静态 QoS 合成与判定
（`compose_qos` + `check_qos`），**不满足需求硬过滤**，剩余按链路代价升序排列。

两条来自仿真器实测的硬约束（N0 / N1）：

- **N0 主接入约束**：仿真器把每条 flow 的**入口交换机**钉在源主机**首条接入
  链路**上（`sim_src/netsim/sdncommon.py:267,311-313`），并校验提交的路径
  首跳必须是该交换机（`sim_src/netsim/ctrl.py:113-116`，否则 1004「路径必须
  从入口交换机 sN 开始」）。候选生成时用 `access` 过滤掉首/末跳不符的路径。
- **N1 空中节点约束**：`air` 节点在仿真器里是**主机**（与 uav 同类），
  业务流只能在交换机间转发、主机只能作首/末锚点（`openapi.py:1864`）。
  路径里出现 air 会让 via 少一跳 → 1004「缺直连链路」。air 节点已在
  `common/perception/snapshot.py` 构图阶段剔除，这里不再重复处理。
"""
from __future__ import annotations

import networkx as nx

from common.algorithms.flow.models import PlanConfig
from common.algorithms.topology.graph import (
    node_path_link_options,
    normalize_path,
    validate_path,
)
from common.algorithms.path.k_shortest import k_shortest_paths
from common.modeling.flow import FlowKey
from common.modeling.link_quality import path_cost
from common.modeling.models import Requirement
from common.modeling.path_qos import compose_qos
from common.modeling.qos_checker import check_qos

__all__ = ["candidate_paths", "normalize_path", "validate_path"]
# `normalize_path` / `validate_path` 的**实现**在 `common/algorithms/topology/graph.py`
#（只依赖图本身），此处重导出以保持本模块的公共 API 面不变。


def candidate_paths(
    graph: nx.MultiGraph,
    flow_key: FlowKey,
    requirement: Requirement,
    config: PlanConfig,
    access: tuple[str, str] | None = None,
) -> list[list[str]]:
    """该 flow 的静态可行候选路径（按链路代价升序）。

    实测违约过的路径（`config.excluded_paths`）优先剔除；若剔除后一条不剩，
    则忽略惩罚回退——flow 彻底失去路径比走一条实测违约的路更糟。

    `access` = `(源主接入 linkId, 宿主接入 linkId)`（N0）；给了就要求候选的
    首/末跳必须是它们，否则仿真器会拒（1004「路径必须从入口交换机 sN 开始」）。
    拿不到主接入时传 None（不施加该约束）。
    """
    excluded = config.excluded_paths.get(flow_key) or set()
    feasible = _feasible_candidates(
        graph, flow_key, requirement, config, excluded, access,
    )
    if not feasible and excluded:
        feasible = _feasible_candidates(
            graph, flow_key, requirement, config, set(), access,
        )
    return feasible


def _variants(options: list[list[str]], limit: int) -> list[list[str]]:
    """把每一跳的并行备选展开成"单跳替换"变体（主选 + 备选）。

    Yen K-最短在 MultiGraph 上要先折叠成简单图，折叠会把并行边压成一条
    （`k_shortest.py:11-22`），备路因此不可见（N2）。这里把每跳的备选还原
    出来：主选路径一条，加上"某一跳换成备选"的变体各一条（总量有上限），
    让备路真正能作为候选参与静态 QoS 判定与代价排序。
    """
    base = [o[0] for o in options]
    out = [base]
    for hop, opts in enumerate(options):
        for alt in opts[1:]:
            if len(out) >= limit:
                return out
            variant = list(base)
            variant[hop] = alt
            out.append(variant)
    return out


def _feasible_candidates(
    graph: nx.MultiGraph,
    flow_key: FlowKey,
    requirement: Requirement,
    config: PlanConfig,
    skip: set[tuple[str, ...]],
    access: tuple[str, str] | None = None,
) -> list[list[str]]:
    """K-最短 → 跳过被排除的 → 静态 QoS 硬过滤 → 按代价升序。"""
    scored: list[tuple[float, list[str]]] = []
    seen: set[tuple[str, ...]] = set()
    for node_path in k_shortest_paths(
        graph, flow_key[0], flow_key[1], config.candidate_path_count,
    ):
        options = node_path_link_options(
            graph, node_path, requirement.bandwidth_bps,
        )
        for link_ids in _variants(options, config.max_parallel_variants):
            key = tuple(link_ids)
            if key in seen:
                continue
            seen.add(key)
            if key in skip:
                continue
            # N0：首/末跳必须是主接入链路，否则仿真器拒（1004）
            if access is not None:
                if link_ids[0] != access[0] or link_ids[-1] != access[1]:
                    continue
            if not check_qos(compose_qos(link_ids, graph), requirement).feasible:
                continue
            scored.append((path_cost(link_ids, graph, config.link_cost_weights), link_ids))
    scored.sort(key=lambda item: item[0])
    return [link_ids for _, link_ids in scored]
