"""网络快照：一次 epoch 内被冻结的「业务 + 拓扑 + 现状路径」视图。

**规划是纯函数**：同一快照重算结果完全一致。所以每个 epoch 开头把规划所需的
全部输入一次性拉齐放进 `NetworkSnapshot`，epoch 内不再回头读仿真器（批内不重算），
避免拿「自己刚造出来的中间态」求最优。

拉取顺序为「先业务后拓扑」：事件轮询发生在快照之前（`Orchestrator.step`），
三者共同构成本 epoch 的冻结视图。
"""
from __future__ import annotations

from dataclasses import dataclass, field

import networkx as nx

from common.algorithms.topology.graph import build_graph, parse_links, parse_nodes
from common.simulator.client import SimulatorClient
from common.modeling.flow import FlowKey, group_services_by_flow, service_is_test
from common.modeling.models import Service, flow_key_of

#: 空中节点（nodeType=air）在仿真器里是**主机**，业务流只能在交换机间转发、
#: 主机只能作首/末锚点（`sim_src/netsim/openapi.py:1864`）。路径里出现 air
#: 会让 via 少一跳 → 1004「路径不合法，缺直连链路」（实测：sce04 的
#: BGV0014 已发布路径3 原样提交即被拒，缺口正是两处 air 中继）。构图阶段剔除（N1）。
NON_RELAYABLE_NODE_TYPES = frozenset({"air"})


@dataclass
class NetworkSnapshot:
    """一个 epoch 的冻结输入：图、按 flow 分组的业务、现状路径、test 采样范围。"""

    graph: nx.MultiGraph
    flows: dict[FlowKey, list[Service]]          # flow_key -> 组内业务
    current_paths: dict[FlowKey, list[str]]      # flow_key -> 现状路径（可能为空）
    test_service_flow: dict[str, FlowKey]        # test 业务 serviceId -> flow_key
    #: flow_key -> (源主接入 linkId, 宿主接入 linkId)（N0）；拿不到已装路径则无此项
    primary_access: dict[FlowKey, tuple[str, str]] = field(default_factory=dict)


def installed_path(services: list[Service]) -> list[str]:
    """flow 的现状路径：取组内第一条非空路径（同 flow 业务共用一条路径）。"""
    for service in services:
        if service.path is not None and service.path.link_ids:
            return service.path.link_ids
    return []


def primary_access_of(
    path_links: list[str],
    key: FlowKey,
    link_ends: dict[str, tuple[str, str]],
) -> tuple[str, str] | None:
    """由**已装路径**反推该 flow 的 (源主接入, 宿主接入) 链路 id（N0）。

    仿真器把 flow 的入口/出口交换机钉在两端主机的**首条接入链路**上
    （`sim_src/netsim/sdncommon.py:267,311-313`），装路径时又校验
    `via[0]==entry`、`via[-1]==exit`（`sim_src/netsim/ctrl.py:113-116`）
    → **已装路径的首/末跳就是这两条接入链路**。

    不用 `/links` 的返回顺序去推主接入：那个接口是**按 labKey 排序**的
    （`sim_src/netsim/openapi.py:206`），与场景文件里的链路顺序无关（N3）。

    方向：已装路径在仿真器里按 flow 的 ip1 侧存放，可能与本端 `flow_key`
    相反 → 用首跳链路的端点判断哪一端是 `flow_key[0]`。
    """
    if not path_links:
        return None
    ends = link_ends.get(path_links[0])
    if ends is None:
        return None
    if key[0] in ends:
        return (path_links[0], path_links[-1])
    if key[1] in ends:
        return (path_links[-1], path_links[0])
    return None


def primary_access_map(
    flows: dict[FlowKey, list[Service]],
    current_paths: dict[FlowKey, list[str]],
    link_ends: dict[str, tuple[str, str]],
) -> dict[FlowKey, tuple[str, str]]:
    """由**已装路径**反推每个 flow 的 (源主接入, 宿主接入) 链路 id（N0）。

    反推规则见 `primary_access_of`。拿不到已装路径 / 首跳链路不在图里 → 该 flow
    没有主接入（候选侧不施加 N0 约束）。
    """
    out: dict[FlowKey, tuple[str, str]] = {}
    for key in flows:
        access = primary_access_of(current_paths.get(key, []), key, link_ends)
        if access is not None:
            out[key] = access
    return out


def sample_scope(flows: dict[FlowKey, list[Service]]) -> dict[str, FlowKey]:
    """test 业务 `serviceId -> flow_key`（校验器的采样范围）。"""
    return {
        service.service_id: key
        for key, svcs in flows.items()
        for service in svcs
        if service_is_test(service)
    }


class SnapshotSource:
    """从仿真器拉取 `NetworkSnapshot`。"""

    def __init__(
        self,
        client: SimulatorClient,
        *,
        excluded_link_ids: set[str] | None = None,
        excluded_node_ids: set[str] | None = None,
    ):
        self._client = client
        self._excluded_link_ids = excluded_link_ids or set()
        self._excluded_node_ids = excluded_node_ids or set()

    def fetch(self) -> NetworkSnapshot:
        """拉 running 业务详情 + 拓扑/链路，组装成冻结快照。"""
        services = self._running_services()
        graph, link_ends = self._build_graph()
        flows = group_services_by_flow(services)
        current_paths = {key: installed_path(svcs) for key, svcs in flows.items()}
        return NetworkSnapshot(
            graph=graph,
            flows=flows,
            current_paths=current_paths,
            test_service_flow=sample_scope(flows),
            primary_access=primary_access_map(flows, current_paths, link_ends),
        )

    def running_flow_map(self) -> dict[str, tuple[str, str]]:
        """轻量对账：running 业务 `serviceId -> flow 键`（只用业务列表，不拉详情）。

        flow 键与 `Service.flow_key` 同口径（无序端点对，见 `flow_key_of`）。供控制
        循环判断「是否有 running 业务尚未被规划」，不触发完整快照的详情拉取。
        """
        out: dict[str, tuple[str, str]] = {}
        for s in self._client.get_services().get("services", []):
            if s.get("status") != "running":
                continue
            out[s["serviceId"]] = flow_key_of(s["srcNodeId"], s["dstNodeId"])
        return out

    def _running_services(self) -> list[Service]:
        """拉 running 业务的完整详情（含 requirement/path/actual）。"""
        summaries = self._client.get_services().get("services", [])
        running_ids = [s["serviceId"] for s in summaries if s.get("status") == "running"]
        return [Service.from_dict(self._client.get_service(sid)) for sid in running_ids]

    def _build_graph(self) -> tuple[nx.MultiGraph, dict[str, tuple[str, str]]]:
        # 拓扑接口的 links 不带 params；链路 QoS 参数须从 /links 列表取
        raw_nodes = self._client.get_topology()["nodes"]
        raw_links = self._client.get_links().get("links", [])
        nodes = parse_nodes(raw_nodes)
        links = parse_links(raw_links)
        # N1：剔除不可中继的节点类型（air 是主机，不能作中间跳）
        excluded = set(self._excluded_node_ids)
        excluded |= {
            n["nodeId"] for n in raw_nodes
            if n.get("nodeType") in NON_RELAYABLE_NODE_TYPES
        }
        graph = build_graph(nodes, links, self._excluded_link_ids, excluded)
        # 链路端点表（含 down 链路，用于判断已装路径的方向）
        link_ends = {
            str(l["linkId"]): (str(l["srcNodeId"]), str(l["dstNodeId"]))
            for l in raw_links if l.get("linkId")
        }
        return graph, link_ends
