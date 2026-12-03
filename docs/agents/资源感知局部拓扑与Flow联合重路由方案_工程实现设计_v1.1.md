# 资源感知局部拓扑与 Flow 联合重路由方案（工程实现设计）

> **⚠️ 本文档已被 [v2.0](资源感知局部拓扑与Flow联合重路由方案_工程实现设计_v2.0.md) 取代，保留作历史记录。**
>
> v1.1 是一份独立于代码的设计稿，与后续服务器实测确认的事实存在 8 处冲突
> （最关键的一条：v1.1 主张"候选生成器可切换接入边"，而仿真器把 flow 的入口/出口
> 钉死在两端主机的首条接入链路上 → 换接入边必然 1004）。
> **后续施工一律以 v2.0 为准。**
>
> 版本：v1.1（历史）  
> 日期：2026-11-30  
> 适用项目：中国电科“网信杯”B03「资源受限环境下通信网络资源管控」  
> 定位：面向现有仿真器公开 API 的智能体侧工程设计，不修改官方仿真器。
> v1.1 修订重点：补充 UAV 多接入边与接入瓶颈动态判定；明确同 Flow QoS 带宽约束聚合与实际发送负载聚合的区别；将 background 恒定码率业务纳入资源账本。

---

## 1. 目标与设计结论

### 1.1 要解决的问题

网络事件导致业务路径故障、QoS 违约或链路拥塞时，需要为受影响 Flow 重新生成候选路径。若直接在全图上为每个 Flow 搜索大量路径，再对所有候选组合进行联合枚举，会出现搜索空间膨胀；若只对受影响 Flow 独立选路，又可能忽略其他 Flow 对候选链路的占用，甚至把原本健康的 Flow 挤入违约状态。

本方案采用以下组合：

1. **全局状态、全局资源账本**：始终维护完整拓扑、全部活动 Flow、全部链路负载估计。局部搜索不能裁剪掉全局资源占用信息。
2. **局部拓扑搜索**：以目标 Flow 当前路径、故障/拥塞链路、替代走廊和资源竞争关系构造局部搜索图，减少候选路径生成范围。
3. **稳定链路段压缩**：将符合条件的稳定链路段压缩为 `SuperEdge`，但保留底层链路序列及资源状态；最终下发前必须展开成真实 `linkId`。
4. **资源影响 Flow 扩展**：从目标 Flow 出发，逐层发现与候选链路共享资源的其他 Flow，只把具有潜在迁移收益的 Flow 纳入联合优化。
5. **全局规划、局部差异下发**：规划时考虑所有 Flow；执行时只提交相对当前路径确实发生变化的 Flow。
6. **分层混合求解**：正常情况采用单 Flow 快速选路；多 Flow 竞争或局部方案收益不足时，触发小规模联合优化。

### 1.2 设计边界

智能体的控制能力受官方公开 API 限制。当前公开控制动作是：

```http
POST /api/open/v1/services/{serviceId}/path
```

因此，本文所说的资源管控最终都必须落实为路径调整。方案不假设智能体可以直接修改带宽分配、队列调度、准入控制或无线频谱配置。

仿真器公开接口提供拓扑、节点、链路、业务、事件和时间查询；路径提交支持 `type=link` 的严格逐跳链路段，以及 `type=node` 的必经节点段。工程实现统一使用 `type=link`，确保并行链路身份明确、路径可复现。

### 1.3 核心原则

**稳定不等于空闲，局部不等于孤立，全局规划不等于全量下发。**

- 稳定链路可能仍然承载大量 Flow，不能因为稳定就从资源账本中移除。
- 局部拓扑只限制“在哪里搜索新路径”，不能限制“哪些 Flow 的负载要被计算”。
- 联合优化可以只调整少量 Flow；其他 Flow 保持当前路径，作为固定负载参与计算。

---

## 2. 仿真器约束与建模口径

本节区分官方接口事实、项目场景分析结论和需要实验校准的模型假设。字段与接口语义以官方发布文档为准；场景结构结论以项目场景脚本特征梳理为依据。

### 2.1 网络与业务对象

- 节点类型：`uav`、`ground`、`air`。业务源、目的端点为 UAV；ground/air 作为中继节点。
- 链路为无向链路，使用唯一 `linkId` 标识。链路类型包括 `fiber`、`satcom`、`vhf`、`uhf`、`microwave`、`5g`。
- 链路参数包括 `delayMs`、`jitterMs`、`bandwidthBps`、`ber`、`packetLossRate`，并有 `up/down` 状态。
- 业务类型包括 `data`、`image`、`voice`、`video`；业务状态包括 `pending/running/stopped/finished/failed`。
- `actual` 是最近 1 秒统计，包含实测时延、抖动、有效带宽、误码/损坏百分比、丢包率及 QoS 判定信息。

### 2.2 优化单位必须是 Flow

仿真器内部按源/目的 IP 对共享路径。同一 UAV 源宿对的多个 Service 不是彼此独立的路由对象：为其中一个 Service 设置路径，会改变该源宿对共享的路径。

因此内部模型应分成两层：

- `Flow`：路由决策实体，具有唯一 `flow_id`、`src_node_id`、`dst_node_id`、当前链路序列和成员 Service。
- `Service`：QoS 约束实体，保留业务类型、类别、优先级、需求、实测指标和状态。

同一 Flow 下所有运行中的 Service 都必须校验。Flow 的硬 QoS 约束可快速聚合为最严格约束：对上限型指标取最小值，对带宽下限取最大值：

\[
D_f^{max}=\min_{s\in f}D_s,\quad J_f^{max}=\min_{s\in f}J_s
\]
\[
BER_f^{max}=\min_{s\in f}BER_s,\quad L_f^{max}=\min_{s\in f}L_s,\quad B_f^{min}=\max_{s\in f}B_s
\]

这组聚合约束适合快速过滤，但实现中仍应保留逐 Service 的校验结果，以便解释具体哪个业务约束失败。特别注意：带宽约束取最大值仅用于“同一路径能否分别满足各成员 QoS 下限”的硬约束过滤；ResourceLedger 中的真实/估计承载负载必须按同时发送的 Service 速率聚合，不能把最大值当成总流量。

### 2.3 静态 QoS 与运行时 QoS 分开处理

按仿真器路径校验口径，候选链路序列 \(P\) 的静态合成指标为：

\[
D(P)=\sum_{e\in P}d_e,\qquad J(P)=\sqrt{\sum_{e\in P}j_e^2}
\]
\[
B(P)=\min_{e\in P}b_e,\qquad L(P)=1-\prod_{e\in P}(1-l_e)
\]
\[
BER(P)\approx\sum_{e\in P}ber_e
\]

候选路径生成阶段先用这些公式做硬约束过滤。静态通过不等于运行时实测一定通过；运行时还要持续检查 `actual`。项目场景分析指出，链路仿真中的抖动配置可能使实测平均时延相对静态合成值出现偏差，因此应通过实测数据校准预测模型，不应把静态公式当作完整的运行时性能模型。

### 2.4 资源负载估计必须保留不确定性

链路 `bandwidthBps` 是链路参数；业务 `requirement.bandwidthBps` 是 QoS 下限；`actual.effBwBps` 是接收侧有效带宽观测。这三者不能直接等同。

建议把负载估计细化到 **Service 观测、Flow 汇总、链路聚合** 三层，而不是把一个 Flow 的 QoS 带宽门限直接当成流量。

对于同一 Flow 内的成员 Service，若能够取得各 Service 独立的发送速率，Flow 的实际 offered load 应按成员业务发送速率求和：

\[
\hat r_f(t)=\sum_{s\in f}\hat r_s(t),\qquad
\hat r_s(t)=\alpha r_s^{obs}(t)+(1-\alpha)\hat r_s(t-1)
\]

如果只能取得 `actual.effBwBps`，必须先验证它是否为每个 Service 独立的接收侧有效吞吐；该字段是最近 1 秒的接收侧观测，不等于发送端 offered load。对同 Flow 多 Service 求和之前，必须通过实验确认统计是否独立，避免重复计量。项目场景分析还指出，background 业务按 `requirement.bandwidthBps` 恒定码率产生负载，test 业务的发送速率则与需求带宽及发送端 `rate_headroom` 等实现有关。因此，优先从场景业务定义和运行期发送统计建立发送速率估计；缺少观测时可使用业务发送配置作代理，并标注估计来源和置信度。

**不要混淆两种聚合口径：**

- 同一 Flow 的路径 QoS 带宽约束：同一条路径必须分别满足每个成员 Service 的带宽下限，因此快速硬约束可取最大值 \(B_f^{min}=\max_s B_s^{min}\)。这不是 Flow 的总负载。
- 同一 Flow 的资源占用：多个成员 Service 同时发送时，链路上承载的是它们的聚合发送流量，通常应按各 Service 发送速率求和；不能用上述最大 QoS 下限代替。

链路估计负载：

\[
\hat L_e=\sum_{f:e\in P_f}\hat r_f,\qquad \hat U_e=\frac{\hat L_e}{b_e}
\]

这里的 \(b_e\) 是当前链路 `bandwidthBps`。利用率是规划用估计量，不应解释为仿真器精确的队列占用率。场景分析显示，基线骨干光纤容量通常较宽裕，而带宽劣化后的簇内 microwave/5g 链路可能成为主要容量瓶颈；但 TBF 限速、队列深度、突发行为和接收侧吞吐映射仍需运行实验校准。

### 2.5 UAV 接入链路与接入瓶颈分析

业务端点只能是 UAV，ground/air 节点只承担中继。业务路径通常具有如下结构：

\[
UAV_s \rightarrow GND \rightarrow \cdots \rightarrow GND \rightarrow UAV_d
\]

但不能把它进一步简化成“每个 UAV 永远只有一条接入链路”。项目场景脚本特征梳理显示，UAV-ground 接入使用异构链路类型池，常见结构包含主接入（microwave/5g）与副接入（satcom/vhf/uhf），并且 UAV 可连接不同 ground 邻居。应从当前拓扑快照逐个 UAV 构建接入边集合：

\[
A(u)=\{e\mid e=(u,g),\ g\in Ground,\ status(e)=up\}
\]

对一个具体 Flow，源端和目的端的接入边必须纳入候选路径、QoS、负载和故障分析。源端/目的端接入链路不是“图外固定成本”，它们是可用链路资源的一部分；在存在多个接入邻居或异构并行接入时，重路由可能通过切换接入边改变路径性能和资源占用。

**接入瓶颈判定应按快照动态进行：**

1. 若 UAV 当前只有一条可用接入边，则该边在当前快照下可能构成该 UAV 的接入割边；应计算它承载的全部 Flow/Service 负载。
2. 若 UAV 有多条可用接入边，则不能直接判定为不可绕过瓶颈；应比较不同接入边的状态、静态 QoS、容量、风险和共享负载。
3. 若多条接入边都不可用，或每条可用接入边都无法满足某些业务的硬 QoS/容量条件，则标记为接入侧受限。
4. 即使接入侧带宽无法满足全部业务，也仍可能通过切换接入边或优化中间路径改善时延、抖动、丢包和部分业务的 QoS。

对 UAV \(u\) 的接入负载，应从所有经过其接入边的 Flow 汇总，而不是只统计某一个源宿 Flow：

\[
\hat L^{access}_{u,e}=\sum_{f:e\in P_f}\hat r_f
\]

如果同一 UAV 参与多个不同目的端 Flow，它们会共同竞争该 UAV 的接入资源。源端与目的端都应建立接入资源账本。链路 API 将链路描述为无向链路，但带宽是否按方向独立、是否为共享双向容量，需通过仿真器实现或实验确认；在确认前应分别记录方向负载，并对共享容量模型保留配置开关，不能擅自假定全双工或半双工。

**需求可行性与真实负载也要分开：**

- 若要判断同一 Flow 下所有 Service 的带宽下限能否同时满足，路径瓶颈带宽至少应不小于成员业务带宽下限的最大值；如果这些 Service 同时持续发送，则链路容量还必须能够承载它们的聚合 offered load。
- 对 UAV 接入边的全局可行性判断，还要叠加经过该接入边的其他 Flow，而不能只看单个 Flow。
- `requirement.bandwidthBps` 是 QoS 下限/业务发送配置的重要输入，不是任意时刻的实测流量；`actual.effBwBps` 是接收侧观测，也不能未经校准就当作链路发送占用。

建议为每个 Flow 输出以下接入诊断状态：

| 状态 | 判定含义 | 优化动作 |
|---|---|---|
| `ACCESS_OK` | 至少存在满足静态 QoS 且资源风险可接受的接入组合 | 正常生成端到端候选 |
| `ACCESS_CONSTRAINED` | 接入边可用，但容量/质量/竞争风险较高 | 优先比较异构接入与接入负载迁移 |
| `ACCESS_CUT` | 当前快照下仅剩一条可用接入边，且其状态/容量形成割边约束 | 不反复搜索无法绕过的接入边；仍优化中间路径 |
| `ACCESS_UNREACHABLE` | 当前没有可用接入边或端到端不可达 | 等待链路恢复/拓扑变化，或尝试其他可用接入邻居 |
| `ACCESS_UNKNOWN` | 负载方向、容量语义或观测数据不足 | 保留不确定性，避免作出不可逆的过度迁移 |

以上状态是智能体内部诊断标签，不是仿真器 API 字段。


---

## 3. 总体软件架构

建议采用模块化单体/单进程架构起步，先把状态、算法、执行闭环做扎实，不急于拆成多个微服务。模块之间通过明确的数据对象和接口协作。

```text
                 ┌──────────────────────────┐
                 │       API Adapter        │
                 │ topology / links / svc   │
                 │ events / time / path    │
                 └────────────┬─────────────┘
                              │
                 ┌────────────▼─────────────┐
                 │   State & Event Manager  │
                 │ snapshot / delta / cache │
                 │ event coalescing         │
                 └────────────┬─────────────┘
                              │
          ┌───────────────────▼───────────────────┐
          │             Network Model             │
          │ Nodes / Links / Flows / Services      │
          │ NetworkX MultiGraph + ResourceLedger  │
          └──────────────┬───────────────┬────────┘
                         │               │
            ┌────────────▼──────┐  ┌─────▼────────────┐
            │ Local Topology    │  │ QoS & Load Model │
            │ contraction       │  │ static / measured│
            │ corridor builder  │  │ estimation       │
            └────────────┬──────┘  └─────┬────────────┘
                         └───────┬───────┘
                                 │
                    ┌────────────▼────────────┐
                    │ Candidate Path Engine   │
                    │ K paths / detour / prune│
                    └────────────┬────────────┘
                                 │
                    ┌────────────▼────────────┐
                    │ Scope & Joint Optimizer │
                    │ impacted-flow expansion│
                    │ price + greedy / beam  │
                    └────────────┬────────────┘
                                 │
                    ┌────────────▼────────────┐
                    │ Deployment Coordinator  │
                    │ diff / order / idempot. │
                    │ submit / reconcile     │
                    └────────────┬────────────┘
                                 │
                    ┌────────────▼────────────┐
                    │ Metrics / LLM Advisor   │
                    │ explain / priority hint │
                    │ audit / experiment      │
                    └─────────────────────────┘
```

### 3.1 模块职责

| 模块 | 主要职责 | 不应承担的职责 |
|---|---|---|
| API Adapter | HTTP 鉴权、超时、重试、分页、JSON 解析 | 不做路由决策 |
| State & Event Manager | 快照同步、事件游标、事件合窗、状态版本 | 不直接提交路径 |
| Network Model | 节点/链路/Flow/Service 领域对象 | 不把资源估计和拓扑混为一体 |
| QoS & Load Model | 静态 QoS、实测 QoS、负载估计、风险指标 | 不假设估计值是精确真实流量 |
| Local Topology Builder | 局部子图、稳定段压缩、绕行走廊 | 不删除全局资源账本数据 |
| Candidate Path Engine | 生成候选、去重、硬约束过滤 | 不直接调用 API |
| Scope & Joint Optimizer | 资源影响 Flow 扩展、联合选路 | 不负责 HTTP 重试 |
| Deployment Coordinator | 规划差异、提交顺序、确认、对账 | 不重新定义优化目标 |
| Metrics / LLM Advisor | 解释、建议优先级、实验记录 | 不进入毫秒级热路径替代确定性算法 |

LLM 应放在控制平面，负责对复杂事件给出解释、辅助优先级判断或生成可审计建议。候选路径搜索、QoS 过滤、负载计算和最终路径选择由确定性算法完成，保证时延、可复现性和安全边界。

---

## 4. 核心数据结构

推荐保留 NetworkX `MultiGraph` 作为拓扑算法层，同时维护自有领域对象和资源账本。不要让 NetworkX 图对象成为唯一事实来源。

### 4.1 Node 与 LinkResource

```python
@dataclass
class Node:
    node_id: str
    node_type: str          # uav / ground / air
    status: str             # online / offline
    ip: str | None = None

@dataclass
class LinkResource:
    link_id: str
    src: str
    dst: str
    link_type: str
    status: str             # up / down
    delay_ms: float
    jitter_ms: float
    bandwidth_bps: int
    ber: float
    packet_loss_rate: float
    estimated_load_bps: float = 0.0
    estimated_utilization: float = 0.0
    active_flows: set[str] = field(default_factory=set)
    stability_score: float = 0.0
    risk_score: float = 0.0
    last_change_ts_us: int | None = None
```

`MultiGraph` 的边 key 使用 `link_id`，从而保留同一节点对之间的并行链路身份。所有候选路径统一表示为 `list[str]`，即 `linkId` 序列，而不是只保存节点序列。

### 4.2 Flow 与 Service

```python
@dataclass
class Service:
    service_id: str
    src_node_id: str
    dst_node_id: str
    service_type: str
    category: str
    status: str
    priority: int
    requirement: dict
    actual: dict | None

@dataclass
class Flow:
    flow_id: str              # 建议由 src/dst 稳定生成
    src_node_id: str
    dst_node_id: str
    service_ids: list[str]
    current_path: list[str]   # linkId 序列
    estimated_rate_bps: float
    priority: int
    qos_summary: dict
    current_qos_state: str
    last_path_change_ts_us: int | None = None
    path_cooldown_until_ts_us: int | None = None
```

Flow 的稳定键应与仿真器的源/目的 IP 对语义一致。若同一对 UAV 存在多个 Service，必须合并到一个 Flow；不要把 `serviceId` 当成 Flow ID。

### 4.3 ResourceLedger

```python
@dataclass
class ResourceLedger:
    link_load_bps: dict[str, float]
    link_utilization: dict[str, float]
    link_to_flows: dict[str, set[str]]
    flow_to_links: dict[str, set[str]]
    uncertainty: dict[str, float]
    version: int
```

资源账本保存全网所有链路，不随局部拓扑构建而裁剪。一次规划应基于同一状态版本的快照，避免一部分 Flow 使用新状态、另一部分 Flow 使用旧状态。

### 4.4 SuperEdge 与 LocalTopology

```python
@dataclass
class SuperEdge:
    superedge_id: str
    src: str
    dst: str
    base_link_ids: list[str]   # 有序底层 linkId
    aggregate_metrics: dict
    internal_link_ids: list[str]
    min_stability: float
    max_risk: float

@dataclass
class LocalTopology:
    graph: "nx.MultiGraph"
    superedges: dict[str, SuperEdge]
    included_link_ids: set[str]
    boundary_nodes: set[str]
    topology_version: int
```

`SuperEdge` 不是仿真器中的真实链路，不能提交给 API。它只是算法内部的压缩表示。候选路径最终必须展开为底层 `linkId` 列表，再重新计算 QoS 与负载。

---

## 5. 稳定链路段压缩：如何压缩而不丢信息

### 5.1 不采用“稳定链路直接删除”

直接删除稳定链路会带来两个问题：

1. 稳定链路可能是低风险、低代价的优质通路，删除后反而迫使搜索走更差的路径。
2. 稳定链路可能承载大量其他 Flow。即使它不需要重搜，也必须参与资源竞争计算。

因此使用**拓扑收缩（Topology Contraction）**：把一段满足条件的链路序列折叠成一条超级边，保留完整底层映射。

### 5.2 压缩候选条件

链路段同时满足以下条件时，才考虑压缩：

- 底层链路全部 `up`，两端节点在线。
- 链路在最近观察窗口内参数变化少，稳定性达到阈值。
- 估计利用率低于软阈值，且不属于高负载/高竞争链路。
- 中间节点没有需要保留的分支，或分支不会因压缩而被隐藏。
- 不会把并行链路压成无法区分的单一通道。
- 不属于当前重点故障/拥塞区域，也不是需要精细控制的瓶颈链路。

以下对象不压缩或只允许极谨慎压缩：down 链路、offline 节点相邻链路；高利用率或负载估计不确定性高的链路；近期参数频繁变化的链路；并行链路组中的不同 `linkId`；目标 Flow 当前正在绕行的关键链路；会掩盖关键分支或改变路径选择粒度的节点。

### 5.3 超级边指标聚合

对底层链路序列 \(E_s\)：

\[
D_s=\sum_{e\in E_s}d_e,\quad J_s=\sqrt{\sum_{e\in E_s}j_e^2}
\]
\[
B_s=\min_{e\in E_s}b_e,\quad L_s=1-\prod_{e\in E_s}(1-l_e)
\]
\[
BER_s\approx\sum_{e\in E_s}ber_e
\]

除聚合 QoS 外，还应保留每条底层链路的负载、风险、稳定性和 `linkId`。**超级边的聚合容量不是可分配资源**；某个 Flow 使用超级边时，资源账本必须将该 Flow 的负载计入超级边覆盖的每一条底层链路。

### 5.4 压缩与展开

- 构建局部图时：把可压缩链路段替换成 `SuperEdge`。
- 路径搜索时：候选结果可能包含普通 `linkId` 和 `superedge_id`。
- 候选归一化时：将 `superedge_id` 展开为 `base_link_ids`。
- QoS 校验、负载评估、路径去重和 API 下发：全部使用展开后的底层 `linkId` 序列。

建议为 `SuperEdge` 保存 `topology_version`。链路参数或状态发生变化后，相关超级边失效并重建，避免使用过期聚合指标。

---

## 6. 局部拓扑构建

### 6.1 三层局部搜索区域

**核心层**：目标 Flow 当前路径上的链路和节点；故障链路、劣化链路、拥塞链路；故障/拥塞链路两端的邻域；从故障点两侧出发的替代走廊。

**资源影响层**：使用核心层候选链路的其他活动 Flow；这些 Flow 的当前路径；这些 Flow 的少量备选路径所涉及的链路。

**扩展层**：能够通过迁移释放关键瓶颈资源的 Flow；当前路径 QoS 健康但占用关键链路、且迁移后全局收益可能明显的 Flow。扩展深度和新增 Flow 数量受预算约束。

### 6.2 局部图生成策略

优先使用以下顺序：

1. **当前路径邻域**：从目标 Flow 当前路径出发，保留路径节点及其一跳邻域。
2. **故障/拥塞绕行走廊**：定位问题链路两端，在局部图中搜索替代连接，再与当前路径的前后缀拼接。
3. **资源影响链路**：加入候选链路上其他 Flow 的当前路径和相关备选路径。
4. **全局兜底**：局部候选不足、局部不可达或局部目标无改善时，在完整拓扑上执行受限 K 路径搜索。

不要只按 hop 数裁剪图。部分场景中路径可能天然为多跳，过严的跳数上限会把有效路径排除。可使用“相对当前路径增加不超过 H 跳”作为软约束，并为严重违约/故障 Flow 放宽。

### 6.3 局部拓扑伪代码

```python
def build_local_topology(target_flows, global_state, budget):
    selected_links = set()
    selected_nodes = set()
    selected_flows = set(target_flows)

    # 核心层：当前路径、问题链路、局部邻域
    for flow_id in target_flows:
        flow = global_state.flows[flow_id]
        selected_links.update(flow.current_path)
        selected_nodes.update(nodes_on_path(flow.current_path))

    problem_links = detect_problem_links(global_state)
    selected_links.update(problem_links)
    selected_nodes.update(endpoints_of(selected_links))
    selected_links.update(one_hop_neighborhood_edges(
        selected_nodes, global_state.topology
    ))

    # 为目标 Flow 生成初始绕行候选
    for flow_id in target_flows:
        candidates = generate_corridor_candidates(
            flow_id, selected_links, global_state, k=4
        )
        selected_links.update(links_in(candidates))

    # 资源影响扩展
    for depth in range(budget.max_expansion_depth):
        related = flows_using_links(selected_links, global_state.ledger)
        new_flows = rank_migration_candidates(
            related - selected_flows, selected_links, global_state
        )[:budget.max_new_flows_per_layer]
        if not new_flows:
            break

        for flow_id in new_flows:
            selected_flows.add(flow_id)
            selected_links.update(global_state.flows[flow_id].current_path)
            candidates = generate_local_candidates(
                flow_id, selected_links, global_state, k=3
            )
            selected_links.update(links_in(candidates))

    local_graph, superedges = contract_stable_segments(
        selected_links, global_state
    )
    return LocalTopology(
        graph=local_graph,
        superedges=superedges,
        included_link_ids=selected_links,
        boundary_nodes=selected_nodes,
        topology_version=global_state.version,
    ), selected_flows
```

实现时，`flows_using_links` 必须通过全局 `link_to_flows` 索引查询，不能只查询局部图中显式出现的 Flow。

---

## 7. 候选路径生成与过滤

### 7.1 候选来源

每个目标 Flow 初始生成 3–4 条候选，建议包含：

1. 当前路径（作为 baseline，即使当前 QoS 不达标也保留）；
2. 静态时延较优路径；
3. 避开高拥塞链路的路径；
4. 与已有候选低重叠的备选路径。

局部候选不足时，再调用完整拓扑上的 K 最短路径作为兜底。候选上限初始设为 4，必要时扩展到 6–8；这只是实验起始值，最终应由场景规模和时延预算确定。

### 7.2 候选路径过滤顺序

对每条候选依次执行：

1. 路径连续性检查；
2. 所有链路 `up`、所有节点 `online` 检查；
3. 展开所有 SuperEdge，得到真实 `linkId` 序列；
4. 静态 QoS 硬约束检查；
5. 对同一 Flow 下每个运行中 Service 分别检查 QoS；
6. 检查链路带宽瓶颈及资源负载风险；
7. 与已有候选计算 linkId 集合重叠率，去除高度重复路径；
8. 计算综合成本并排序。

候选多样性按链路集合计算：

\[
Overlap(P_i,P_j)=\frac{|E(P_i)\cap E(P_j)|}{|E(P_i)\cup E(P_j)|}
\]

高度重叠路径只保留成本更优的一条，但应注意：两条路径即使节点序列相同，也可能因并行链路 `linkId` 不同而具有不同资源和故障特征，不能仅按节点序列去重。

### 7.3 候选成本

建议先采用可解释的线性/分段成本：

\[
C_f(P)=w_d\widetilde D(P)+w_j\widetilde J(P)+w_rRisk(P)+w_cCongestion(P)+w_sSwitchCost(P)
\]

其中：`D/J` 为归一化静态时延和抖动；`Risk` 为近期状态变化、参数波动和链路故障风险；`Congestion` 为路径经过链路的负载风险；`SwitchCost` 为相对当前路径的切换惩罚。

硬 QoS 约束必须先过滤，不能通过调低成本权重让硬约束不合格路径胜出。路径切换还应设置冷却时间或最小收益门槛，防止振荡。

---

## 8. 资源影响 Flow 扩展与联合优化

### 8.1 为什么不能只优化受影响 Flow

目标 Flow 的新路径可能经过其他 Flow 已经占用的链路。只优化目标 Flow，可能出现：新路径虽静态 QoS 合格但运行时资源风险很高；多个目标 Flow 同时迁入同一条替代链路；原本健康的 Flow 被挤压而产生新的 QoS 违约；只绕开局部瓶颈，却没有迁移真正能释放瓶颈资源的竞争 Flow。

因此规划时要把全部 Flow 作为全局状态的一部分；但只有部分 Flow 需要生成候选和参与决策。

### 8.2 资源影响 Flow 选择

对每条核心候选链路，查询其 `active_flows`。对竞争 Flow 计算迁移价值：

\[
Benefit(f)=\lambda_1CongestionRelief(f)+\lambda_2QoSImprovement(f)+\lambda_3Priority(f)-\lambda_4CandidateCost(f)-\lambda_5SwitchRisk(f)
\]

重点考虑：当前路径是否经过高风险/高利用率链路；当前 Flow 是否已 QoS 违约；该 Flow 对瓶颈链路负载的贡献比例；是否存在可行替代路径；迁移后是否会把负载转移到另一个瓶颈；当前路径是否处于切换冷却期。

健康 Flow 默认不动，但不应绝对锁死。如果它迁移能够明显释放瓶颈资源，且迁移后自身和其他 Flow 仍满足 QoS，可作为联合优化对象。`background` 业务可能影响链路负载；是否纳入迁移应结合实际仿真行为与评测指标验证。

### 8.3 全局目标函数

建议使用字典序目标，避免用一个加权和掩盖关键业务违约：

1. 修复不可达路径和节点/链路故障影响；
2. 减少 test Flow 的 QoS 违约数量；
3. 降低 test Flow 的 QoS 违约程度和持续时间；
4. 提升全体运行 Flow 的 QoS 满足情况；
5. 降低链路拥塞风险和负载估计超限程度；
6. 保护原本健康 Flow，减少不必要迁移；
7. 最后优化端到端时延、抖动和切换次数。

规划必须保留当前路径作为 baseline。当前路径即使 QoS 不达标，也应允许作为“暂不调整”的基准选项；否则优化器可能被迫把 Flow 分配到更差路径。

### 8.4 求解策略：价格迭代 + 贪心增量调整

第一阶段不做所有 Flow 候选的笛卡尔积枚举。建议采用两段式启发式。

**步骤 A：链路价格迭代，产生全局初始分配**

\[
C_f(P)=C_{base}(P)+\sum_{e\in P}\pi_e\hat r_f
\]
\[
\pi_e^{t+1}=\max(0,\pi_e^t+\eta(\hat L_e-\rho b_e))
\]

拥塞越严重，链路价格越高，Flow 越倾向于选择其他路径。该方法是启发式，不保证离散多商品路由的全局最优，也不保证每轮严格容量可行。

**步骤 B：贪心增量调整**

- 先将全部 Flow 放在当前路径上，形成 baseline。
- 按故障程度、QoS 违约、优先级和迁移收益排序。
- 对进入优化集合的 Flow，依次尝试候选路径。
- 每次只接受使全局字典序目标改善、且不会造成不可接受新违约的变更。
- 接受后立即更新资源账本，再评估下一个 Flow。
- 多轮迭代，直到无明显改善或达到预算。

### 8.5 Beam Search 与 OR-Tools 的升级条件

当贪心容易陷入局部最优时，可在小范围内使用 Beam Search：Beam Width 初始 5–10；深度初始 5–10 个 Flow 决策；每个状态只扩展少数高价值 Flow 和候选；对相同或近似相同的路径分配状态去重；设置明确时间预算。

OR-Tools CP-SAT 可作为后期升级：当候选集合稳定、负载模型经过校准后，再将每个 Flow 的候选路径选择建模为 0/1 变量。当前阶段不建议一开始就引入复杂整数规划。

### 8.6 UAV 接入资源与跨 Flow 竞争联合建模

接入资源不能只在单 Flow 路径校验中处理。一个 UAV 可能同时参与多个不同的源宿 Flow；这些 Flow 即使目的 UAV 不同，也可能共享同一条 UAV-ground 接入边。因此联合规划至少维护两类反向索引：

- `link_to_flows[linkId]`：任意链路上的活动 Flow；
- `uav_to_access_links[uavId]` / `access_link_to_flows[linkId]`：UAV 接入边及其承载 Flow。

构建候选时，对每个 Flow 的源 UAV 和目的 UAV 分别识别接入候选。候选路径必须明确记录使用了哪一条接入 `linkId`，不能只保留 ground 节点序列。若某 UAV 有多个接入邻居，候选生成器应允许在局部搜索中切换接入边；若仅剩单条可用接入边，则把它作为固定接入约束，而不是无休止地产生绕行候选。

接入负载的增量更新应与普通链路使用同一套 ResourceLedger：Flow 从旧路径切换到新路径时，从旧路径的每条底层链路（含接入边）扣除该 Flow 的估计负载，再向新路径每条链路增加负载。若同 Flow 下 Service 速率发生变化，则更新 Flow 汇总速率并刷新其全路径负载。background Service 即使不计分，也必须进入该负载计算；项目场景分析指出 background 业务按配置带宽恒定码率产生流量，是重要的背景负载来源。

联合优化的可行性检查分两层：

1. **路径/Service 层**：候选路径静态 QoS 对同 Flow 每个运行中 Service 分别校验。
2. **资源/链路层**：把所有 Flow（包括未选入优化集合的固定 Flow）以及同 Flow 的成员 Service 聚合负载计入每条底层链路，检查估计利用率、过载风险和不确定性。

因此，不应简单地把 `sum(requirement.bandwidthBps)` 直接当作静态 API 的单个 Flow QoS 门限，也不能只用 `max(requirement.bandwidthBps)` 计算链路总负载。前者是成员业务的 QoS 需求聚合，后者是资源竞争中的 offered load 聚合，两者用途不同。

### 8.7 联合优化伪代码

```python
def optimize_scope(scope, state, config):
    # 全部 Flow 当前路径构成全局 baseline
    assignment = {fid: f.current_path for fid, f in state.flows.items()}
    ledger = build_ledger(assignment, state)

    # 对选入 scope 的 Flow 生成候选；未选 Flow 保持固定
    candidates = scope.candidates
    prices = initialize_link_prices(state, ledger)

    for _ in range(config.price_iterations):
        assignment = price_guided_assignment(
            assignment, candidates, prices, state
        )
        ledger = build_ledger(assignment, state)
        prices = update_prices(prices, ledger, state, config)

    ordered_flows = sort_by_impact_and_priority(scope.flow_ids, state)
    for _ in range(config.greedy_rounds):
        improved = False
        for fid in ordered_flows:
            best = assignment[fid]
            best_score = evaluate_global_objective(assignment, state)
            for path in candidates[fid]:
                trial = assignment.copy()
                trial[fid] = path
                trial_score = evaluate_global_objective(trial, state)
                if is_acceptable_improvement(
                    best_score, trial_score, fid, path, state, config
                ):
                    best, best_score = path, trial_score
            if best != assignment[fid]:
                assignment[fid] = best
                ledger = build_ledger(assignment, state)
                improved = True
        if not improved:
            break

    return build_deployment_plan(assignment, state)
```

实际实现应避免每次 `copy()` 全量大对象，可用增量账本更新和可回滚变更记录；上面的伪代码强调流程，不是性能最优实现。

---

## 9. 事件驱动闭环与执行协调

### 9.1 事件合窗

官方事件接口通过 `sinceTsUs` 游标轮询，接口文档要求智能体轮询间隔不大于 10 秒。事件可能在很短时间内连续发生，因此不能每收到一条事件就立即完整规划。

处理流程：

1. 轮询事件并按 `tsUs/eventId` 去重；
2. 将事件归并到短时间合窗；
3. 同一窗口内更新节点、链路和业务状态；
4. 对同一链路的多次参数变化保留最新状态，同时记录变化轨迹；
5. 合窗结束后只触发一次规划；
6. 若规划期间又出现关键故障事件，标记当前规划结果过期并重新评估。

合窗时长不是官方固定值，应通过场景脚本事件间隔、API 延迟和网络稳定时间实验确定。不要把项目自定的合窗参数写成仿真器官方要求。

`node_move` 在当前发布环境中的行为需按项目已验证问题谨慎处理：如果事件未真正改变节点位置或链路集合，不应仅凭事件类型触发大规模重规划；以实际节点/链路状态快照变化为准。

### 9.2 规划状态机

```text
IDLE
  │ 收到事件 / 周期检查
  ▼
COLLECTING
  │ 合窗结束、状态同步完成
  ▼
ANALYZING
  │ 识别目标 Flow、故障与拥塞
  ▼
PLANNING
  │ 局部拓扑、候选生成、联合优化
  ▼
VALIDATING
  │ 重新校验状态版本、QoS、链路连续性
  ▼
DEPLOYING
  │ 分批提交路径变更
  ▼
VERIFYING
  │ 查询路径与实际 QoS、核对 source
  ├── 收敛 ──► IDLE
  └── 未收敛/状态变化 ──► COLLECTING 或 PLANNING
```

每次规划生成 `plan_id`，记录输入状态版本、触发事件、候选路径、目标函数变化和执行结果。

### 9.3 路径提交顺序

公开 API 没有批量事务提交能力，因此不能假设多个 Flow 的路径同时生效。建议：

1. 优先提交故障导致不可达或严重 QoS 违约的 Flow；
2. 对需要先迁出瓶颈、再迁入瓶颈的迁移，按资源释放顺序提交；
3. 每次提交后记录 `requestId`、响应、`effectiveTsUs`；
4. 对超时请求使用相同幂等 `requestId` 并按接口要求携带 `X-Retry-Of` 重试标识；
5. 发生 1005 频控时退避，不进行紧密循环重试；
6. 对每个已受理的变更查询路径，确认实际路径与计划一致；
7. 如果执行中链路状态变化，取消剩余过期动作并重新规划。

提交时选择该 Flow 下一个有效 Service 作为 API 入口即可，但必须理解路径影响的是整个源宿 Flow。建议优先选择仍在运行的 test Service 作为提交入口，同时确保同 Flow 所有 Service 的约束均已验证。

### 9.4 对账与回滚

仿真器返回 `accepted` 代表受理并执行，不代表运行时 QoS 已经达标。执行后需要：

- 查询路径接口，确认 `segments` 与期望 `linkId` 序列一致；
- 查询 Service 状态，观察最近 1 秒 `actual`；
- 区分 `path.source=agent` 与 `path.source=system`，避免把仿真器自动重算的路径误认为智能体动作；
- 若新路径实测变差，重新规划；不要盲目回滚到已知故障路径；
- 若 API 返回 rejected，记录 reason 和状态版本，刷新状态后再决策。

---

## 10. 参数初值与预算控制

以下均为**工程实验起点，不是官方参数**。

| 参数 | 初始建议 | 说明 |
|---|---:|---|
| 目标 Flow 候选数 K | 4 | 不足时扩展到 6–8 |
| 资源影响 Flow 候选数 | 2–4 | 先少量探索 |
| 局部扩展深度 | 2–3 层 | 防止扩展失控 |
| 每层新增 Flow 上限 | 3–5 | 按迁移收益排序 |
| Beam Width | 5–10 | 仅在贪心效果不足时启用 |
| 价格迭代次数 | 20–30 | 需结合时间预算测量 |
| 贪心轮数 | 5–10 | 连续无改善则提前停止 |
| 软安全利用率 \(\rho\) | 0.8 | 仅作为初始风险线，需校准 |
| 最小切换收益 | 5% | 对健康 Flow 可提高门槛 |
| 单次规划预算 | 0.5–2 秒 | 按实际运行环境测量调整 |

预算控制优先级：先保障故障 Flow 的可达性；再保障 test Flow QoS；再考虑释放拥塞链路资源；最后做健康 Flow 的性能微调。达到时间预算时，应返回当前最优可行方案，而不是继续搜索到超时。

---

## 11. 工程目录建议

```text
agent/
  app/
    main.py
    config.py
  adapters/
    simulator_client.py       # HTTP API、鉴权、幂等、重试
    dto.py                    # API DTO 与领域对象转换
  state/
    snapshot_manager.py       # 全量快照与版本
    event_manager.py          # 事件游标、去重、合窗
    state_store.py
  domain/
    node.py
    link.py
    service.py
    flow.py
    resource_ledger.py
  topology/
    graph_builder.py          # NetworkX MultiGraph
    local_topology.py
    contraction.py            # SuperEdge 构建/失效/展开
    corridor_search.py
  qos/
    static_qos.py
    measured_qos.py
    load_estimator.py
    risk_model.py
  routing/
    candidate_generator.py
    candidate_filter.py
    path_cost.py
  optimizer/
    scope_builder.py
    price_iteration.py
    greedy_optimizer.py
    beam_optimizer.py         # 后续可选
    objective.py
  control/
    planner.py
    deployment_coordinator.py
    reconciliation.py
    state_machine.py
  llm/
    advisor.py                # 解释、优先级建议，不直接控制热路径
  observability/
    metrics.py
    decision_log.py
    experiment_recorder.py
  tests/
    unit/
    integration/
    scenarios/
```

---

## 12. 分阶段实施计划

### 阶段 0：接口与数据口径固化

交付：API DTO、Node/Link/Service/Flow 领域对象；Flow 聚合规则；linkId 级路径解析；静态 QoS 校验器；当前路径与 `path.source` 对账。

验收：同一 UAV 源宿对的多个 Service 被聚合为一个 Flow；任意路径都能还原成连续的底层 linkId 序列；并行链路不会因节点序列相同而混淆；同 Flow 下所有运行 Service 都能分别得到 QoS 校验结果。

### 阶段 1：全局资源账本与单 Flow 候选

交付：`ResourceLedger`；Flow 负载估计器；全图 K 候选路径；静态 QoS 过滤和路径多样性去重。

验收：每条链路能查询当前使用它的 Flow 集合；路径变更后账本可增量更新；负载估计值与实测观测分开记录；单 Flow 选路可稳定运行；同一 UAV 参与多个不同 Flow 时，其接入边负载能够跨 Flow 汇总；同一 Flow 多 Service 的 QoS 带宽门限与实际承载负载采用不同聚合口径。

### 阶段 2：局部拓扑与稳定段压缩

交付：核心层局部图；故障/拥塞绕行走廊；`SuperEdge` 压缩与展开；局部搜索失败时的全局兜底。

验收：压缩前后展开路径的底层 linkId 序列合法；压缩前后静态 QoS 聚合结果一致（允许数值容差）；任一 SuperEdge 覆盖链路仍逐条进入资源账本；关闭压缩功能时，算法结果可作为对照基线。

### 阶段 3：资源影响 Flow 扩展与联合优化

交付：`link_to_flows` 反向索引；迁移收益排序；价格迭代 + 贪心增量优化；全局目标函数与规划解释。

验收：规划中未选入优化集合的 Flow 仍作为固定负载参与评估；目标 Flow 改道不会无记录地使健康 Flow 产生新违约；联合规划结果不劣于仅优化目标 Flow 的基线（按同一目标函数比较）；只生成必要的 Flow 变更集合。

### 阶段 4：执行闭环、稳定性与实验

交付：事件合窗；路径提交协调器；幂等重试、频控退避、执行对账；实验记录与评测指标。

验收：重复 requestId 不导致重复路径变更；API 超时后可安全重试并完成对账；能区分 agent 与 system 路径来源；记录状态感知、策略生成、策略下发时间；多事件同刻/密集场景不会触发无界重复规划。

### 阶段 5：可选优化器升级

仅在阶段 0–4 稳定后考虑 Beam Search、OR-Tools CP-SAT、更精细的负载预测，以及 LLM 辅助解释、事件归因和优先级建议。不要把算法升级作为基础闭环尚未验证时的前置工作。

---

## 13. 实验验证设计

### 13.1 对照组

| 组别 | 策略 | 目的 |
|---|---|---|
| A | 当前路径/仿真器默认行为 | 基线 |
| B | 全图单 Flow K 路径 | 验证基本候选选路收益 |
| C | 全局资源账本 + 单 Flow 选路 | 验证负载感知价值 |
| D | 局部拓扑 + 稳定段压缩 | 验证搜索空间缩减 |
| E | 局部拓扑 + 资源影响 Flow 扩展 + 联合优化 | 完整方案 |

每组尽量使用相同场景、脚本、初始状态和运行条件。

### 13.2 关键指标

**算法效率**：候选生成耗时、单次规划耗时、搜索节点数/候选数、局部图节点数/边数与全图比例、资源影响 Flow 扩展数量。

**路由与 QoS**：test Service QoS 满足率、QoS 违约数量/程度/持续时间、故障后恢复时间、路径切换次数、路径长度、静态时延与实测时延差异。

**资源效果**：瓶颈链路估计利用率、高风险链路承载 Flow 数、迁移前后链路负载变化、新增 QoS 违约数、负载估计误差。

**执行质量**：事件感知延迟、策略生成时间、策略下发时间、API accepted/rejected 比例、agent/system 路径来源比例。

### 13.3 必须做的消融实验

1. 不压缩稳定链路 vs 压缩稳定链路；
2. 仅局部搜索 vs 局部搜索 + 全局兜底；
3. 不考虑竞争 Flow vs 资源影响 Flow 扩展；
4. 仅优化受影响 Flow vs 全局规划、局部下发；
5. 只使用静态 QoS vs 静态 QoS + 实测修正；
6. 固定负载代理 vs 校准后的负载估计；
7. 仅按 Flow 的 QoS 带宽最大值估算负载 vs 按成员 Service 发送速率求和；
8. 固定 UAV 接入边 vs 在多接入边场景下联合选择接入边；
9. 忽略 background 负载 vs 将 background 恒定码率纳入 ResourceLedger。

注意：仿真器可能存在自身自动重算路径的行为。评估智能体贡献时，不能只看最终 QoS；必须结合 `path.source`、路径生效时间和智能体动作日志，区分 agent 的主动重路由与 system 自动重算。

---

## 14. 风险、边界与待验证项

| 风险/待验证项 | 影响 | 处理方式 |
|---|---|---|
| `actual.effBwBps` 与发送端链路占用不等价 | 资源账本误差 | 采样校准、保留不确定性、避免当作精确值 |
| 同 Flow 多 Service 的 QoS 门限与聚合发送负载口径不同 | 低估/高估链路竞争 | QoS 带宽门限取成员最大值；负载按各 Service 发送速率聚合，并以实验验证观测口径 |
| UAV 接入链路可能有异构冗余，且多个 Flow 共享接入资源 | 错判接入割边或漏算跨 Flow 竞争 | 每个快照动态枚举 UAV-ground 接入边；建立 UAV/接入边级资源账本 |
| 同 Flow 多 Service 的流量统计关系 | 可能重复累加或低估 | 做单 Flow 多业务实验，确定是否可求和 |
| 带宽参数与实际队列/竞争行为关系 | 容量约束模型偏差 | 在链路劣化前后测量吞吐、时延、丢包 |
| 稳定性窗口和合窗时长 | 过早或过晚规划 | 基于脚本事件间隔和执行时延做参数扫描 |
| SuperEdge 隐藏分支或并行链路差异 | 漏掉候选路径 | 严格结构约束，保留底层 linkId |
| 多 Flow API 提交非事务性 | 中间状态可能短暂变差 | 排序提交、逐次确认、状态变化时重规划 |
| 仿真器自动重算路径 | 归因不清 | 记录 `path.source` 和生效时间 |
| `node_move` 当前环境行为异常 | 无效事件触发重规划 | 以真实状态快照变化为准，不只看事件名 |
| background 业务的评分与负载口径 | 优化目标可能偏离评分 | 通过评测数据确认评分与负载的分别口径 |

---

## 15. 最终建议：先做什么，暂时不做什么

### 优先实现

1. Flow/Service 分离和全局资源账本（区分 QoS 需求聚合与发送负载聚合）；
2. UAV 接入边集合识别与跨 Flow 接入资源统计；
3. 基于 `linkId` 的候选路径和 QoS 引擎；
4. 当前路径邻域 + 故障/拥塞绕行走廊；
5. 稳定链路段压缩与底层链路展开；
6. 资源影响 Flow 扩展；
7. 全局规划、局部差异下发；
8. 事件合窗、执行确认和对账。

### 暂缓实现

- 一开始就做全量 Flow 的笛卡尔积联合搜索；
- 一开始就引入复杂整数规划；
- 把稳定链路永久从全局拓扑或资源账本中删除；
- 把 QoS requirement 当成真实流量；
- 把 `actual.effBwBps` 直接当作发送端占用；
- 让 LLM 直接生成并下发链路序列；
- 把“路径 accepted”当成“运行时 QoS 已恢复”。

**推荐落地顺序：先建立可信状态与资源账本，再实现局部候选生成，最后引入资源影响 Flow 扩展和联合优化。** 这样每个阶段都能独立验收，也能通过消融实验量化复杂机制是否真正带来收益。

---

## 16. 依据与参考文件

本设计优先依据项目提供的资料，并将工程推导与待验证假设分开：

1. `仿真环境使用说明.md`：仿真环境组成、场景文件、事件类型、运行方式与环境基线。
2. `仿真软件接口.md`：公开 API、数据字段、路径设置语义、事件轮询、幂等和频控约定。
3. `B03资源受限环境下通信网络资源管控赛题详情描述文档.pdf`：赛题任务、多智能体分工、实验指标和交付要求。
4. `场景脚本特征梳理.md`：拓扑结构、链路能力、业务路径、事件密度、资源瓶颈和仿真器自动重算等项目分析。
5. `CLAUDE.md`：项目边界、Flow 级路径语义、QoS 双重校验和实现注意事项。

其中，局部拓扑分层、稳定链路段压缩、资源影响 Flow 扩展、价格迭代与贪心联合优化属于本方案的工程设计；负载估计、压缩阈值、合窗窗口和优化参数必须通过实际仿真校准，不应视为官方保证。

### 16.1 本次修订明确的关键口径

1. **UAV 接入不是全局固定单边结构。** 项目场景分析显示 UAV-ground 接入具有异构链路类型和冗余连接；必须按当前拓扑快照识别接入边集合。只有某个具体快照中仅剩一条可用接入边时，才把该边作为该快照下的接入割边。
2. **QoS 带宽门限与链路承载负载分开计算。** 同一 Flow 的路径需要满足每个 Service 的带宽下限，因此门限聚合可取最大值；多个 Service 同时发送时，链路承载负载应按各 Service 发送速率聚合。
3. **background 业务必须进入资源账本。** 项目场景分析指出其按配置带宽恒定码率产生负载；它不因不计分而从资源竞争模型中消失。
4. **接入链路负载需要跨 Flow 汇总。** 同一 UAV 参与多个目的端不同的 Flow 时，可能共同竞争同一条 UAV-ground 接入边。
5. **容量模型仍需校准。** 链路带宽、TBF 限速、队列行为和 `actual.effBwBps` 并非同一概念；不能仅凭静态带宽字段断言运行时吞吐或排队时延。

