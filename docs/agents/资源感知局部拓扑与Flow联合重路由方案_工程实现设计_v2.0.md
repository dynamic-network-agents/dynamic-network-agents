# 资源感知局部拓扑与 Flow 联合重路由方案（工程实现设计）v2.0

> 版本：**v2.0**　日期：2026-12-01　取代 [v1.1](资源感知局部拓扑与Flow联合重路由方案_工程实现设计_v1.1.md)
> 定位：**在已落地的 `src/common/` 工程上做增量演进**的指导文档 —— 不是平行设计。
> 适用项目：中国电科"网信杯"B03「资源受限环境下通信网络资源管控」
> 读者：实现者（照此施工）、评审者（照此核对交付物）

---

## 0. 本版本的定位与变更摘要

### 0.1 v1.1 → v2.0 的八处关键修订

v1.1 是一份**独立于代码的设计稿**。V2.0 把它落到**当前仓库已有的 `src/common/` 工程**上，
逐条修正与已核实事实/已验证结论冲突之处。

| # | v1.1 的说法 | V2.0 的修正 | 依据 |
|---|---|---|---|
| **C1** | §2.5/§8.6："候选生成器应允许在局部搜索中**切换接入边**"，消融 #8 测"固定接入边 vs 联合选择接入边" | **接入边是钉死约束，不是可选维度**。仿真器把 flow 的 entry/exit 钉死在两端主机首条接入链路上 → 一条 flow 只有中间段可选。切换接入边必然 1004。消融 #8 重写为"接入边反推准确率 vs 缺失时的不施加约束" | `sim_src/netsim/sdncommon.py:267,311-313` + `ctrl.py:113-116`；`docs/common/algorithms/flow级联合选路.md` §3.1 |
| **C2** | §2.1："ground/**air 作为中继节点**" | **air 是主机，不可中继**。构图阶段按 nodeType 剔除 | `sdncommon.py:99-103`、`openapi.py:1862-1864`；现有代码 `src/common/perception/snapshot.py::NON_RELAYABLE_NODE_TYPES` |
| **C3** | §4.3 `ResourceLedger.link_load_bps: dict[str, float]`（link 级单值）；§2.5 "带宽是否按方向独立待确认" | **必须按 `(link_id, sign)` 方向记账**，A→B 与 B→A 是两个独立 TBF 令牌桶。**此项已确认，无需再挂待核对**。且不新建 ResourceLedger —— 复用现有 `CapacityState` | `src/common/algorithms/topology/capacity.py::DirKey`；`docs/common/algorithms/拓扑构建与容量记账.md` §2.1 |
| **C4** | §8.4："先将全部 Flow 放在当前路径上，形成 baseline"；§8.3 "规划必须保留当前路径作为 baseline" | **两件事必须分开**：① 保留现状路径作为**保底候选**（价值成立，防被迫选更差）→ 采纳，但实现为"双层候选"，不是贪心初值；② 贪心初值用 incumbent → **否决**，实测既更差也不稳定 | `src/common/algorithms/flow/planner.py` docstring：喂 incumbent 实测 sce05 **592→384**；`docs/common/algorithms/扩展指引.md` §5.1 |
| **C5** | §4.2 `Flow(src_node_id, dst_node_id)` 隐含有序；§2.2 "按源/目的 IP 对" | **flow 键是无序端点对** `tuple(sorted(...))`，与仿真器 `_flow_for` 对齐。**flow 内业务可双向**（同一节点以出向/入向两种身份各出现一次） | `sim_src/netsim/openapi.py:1746`；`src/common/modeling/flow.py::FlowKey` |
| **C6** | §8.3 字典序目标（可达 > 违约数 > 违约程度 > 全体达标 > 拥塞 > 保护健康 > 时延） | 拆成**安全规则层（硬否决）+ 加权目标层（max Σ2^priority·1[达标]）**。字典序语义保留在规则层，**不引入第二套评分**，否则 §8 P3"联合规划不劣于单 flow 基线"无法用现有 `weighted_score` 判定 | `src/common/algorithms/flow/scoring.py::weighted_score` |
| **C7** | §11 提出 `agent/app/ adapters/ state/ domain/ topology/ routing/ optimizer/…` 新目录树 | **不新建树**。改为「能力 → 现有模块」增量映射表，`candidates/placement/planner/ledger/objective` 均已有对应实现 | `src/CLAUDE.md` 模块地图；实测 `src/` 已有 4154 行业务代码 |
| **C8** | §2.4 负载用观测发送速率 EMA `r̂_s = α·r_obs + (1-α)·r̂_s(t-1)` | **维持需求口径**（`requirement.bandwidthBps` 求和、方向记账）。观测口径会破坏纯函数契约 → baseline/agent 离线对比不公平。若将来引入，须作为显式可选模式并标注"不满足纯函数契约" | `src/common/algorithms/topology/capacity.py::directional_demand`；`docs/common/algorithms/扩展指引.md` §2.2 |

### 0.2 v1.1 中**已被现有实现覆盖、无需再做**的部分

v1.1 花大力气论证的设计，有几项现有代码已经做到了。V2.0 明确标为「已实现」，避免重复劳动：

| v1.1 的主张 | 现有实现 |
|---|---|
| §2.4 "background 业务必须进入资源账本" | ✅ `directional_demand` 对**所有** service（含 background）按 `requirement.bandwidthBps` **求和**累加，background 负载已在账本里 |
| §1.1-5 "全局规划、局部差异下发" | ✅ `plan()` 全局规划 + `build_dispatch_batch()` 取差集下发（修复 or Δscore≥Δmin） |
| §1.1-4 "资源影响 Flow 扩展：其他 Flow 作为固定负载参与计算" | ✅ 两阶段贪心对**全部** flow 统一放置，账本逐条累加 → 其他 flow 的占用天然被计入 |
| §9.1 事件合窗 / §9.3 幂等重试 / 频控退避 | ✅ `EventSource.poll_actionable` + `event_coalesce_s`；`SimulatorClient` 的 `requestId` + `X-Retry-Of` + 1005 退避 |
| §9.4 "区分 agent 与 system 路径来源" | ✅ `path.source` 字段；`docs/common/control/闭环状态机与收敛判据.md` §6.5 已立归因纪律 |

### 0.3 本文档的效力范围

- **指导**：后续多轮的算法增强、智能体接线、实验验证施工。
- **不指导**：仿真器改动（禁止）、Work Bench 改动（独立子项目）、场景库生成（走 `scenario-gen` 技能）。
- **效力顺序**：与根 `CLAUDE.md` / `src/CLAUDE.md` 冲突时，**以后两者为准**（它们是口径权威源）。本方案只做"在此之上做什么"。

---

## 1. 工程现状基线

### 1.1 已实现（代码锚点）

| 能力 | 落点 | 状态 |
|---|---|---|
| 12 接口 HTTP 适配、幂等、频控退避 | `src/common/simulator/client.py`、`executor.py` | ✅ |
| 冻结快照（graph / flows / current_paths / test 范围 / **主接入**） | `src/common/perception/snapshot.py::NetworkSnapshot` | ✅ |
| 事件游标 + 可行动过滤（防自激） | `src/common/perception/events.py` | ✅ |
| 构图：剔 EXT001 + **剔 air**、并行链路 MultiGraph、params 取自 `/links` | `topology/graph.py::build_graph` | ✅ |
| 静态 QoS 合成与容差判定（对齐仿真器） | `modeling/path_qos.py`、`qos_checker.py` | ✅ |
| 方向容量账本 `(link_id, sign)` | `topology/capacity.py::CapacityState` | ✅ |
| F1/F2/F3 分类（顺序无关） | `flow/classification.py` | ✅ |
| 候选：K-最短 + 主接入过滤 + 并行单跳替换变体 + 静态硬过滤 + 代价排序 | `flow/candidates.py` | ✅ |
| 放置：两阶段贪心（test 优先，F3 选最空路径 A → 背景/F1/F2 紧凑装箱 B）+ 局部搜索 | `flow/placement.py` | ✅ |
| 评分：`Σ 2^priority(test)·1[利用率≤limit]` | `flow/scoring.py` | ✅ |
| 下发闸门（修复 or Δscore≥Δmin）、防抖、批内不重算 | `control/dispatch_gate.py`、`control/loop.py` | ✅ |
| 实测校验：多窗投票 + 惩罚集 + 有界纠正 + 心跳 | `control/verifier.py` | ✅ |
| A2A 消息协议 / 任务调度 / 确定性仲裁 | `agents/a2a/{message,scheduler,arbitration}.py` | ✅ |
| LLM 客户端 + 重试 + 调用账本 + 双智能体提示词 | `agents/llm/{client,prompts}.py` | ✅ |
| 决策时间线 + 运行指标聚合 | `common/observability/{timeline,metrics}.py` | ✅（**未接线**） |

### 1.2 缺口（V2.0 的施工对象）

| # | 缺口 | 影响 | 归属 |
|---|---|---|---|
| **G1** | **`observability` 未接入闭环**（`loop.py` 中 0 处引用） | 赛题「状态感知/策略生成/策略下发时间」三项指标**产不出来** | §6 |
| **G2** | **无 `src/agents/main.py`**；ops/resource 只有 dataclass；A2A/LLM 未接闭环 | 赛题 36 分项（多智能体体系）**只有文档没有运行时** | §5 |
| **G3** | **无"主动让路"机制**：局部搜索只动**未达标**的 flow，不动达标的 flow | 瓶颈资源无法从健康 flow 迁出 → 局部最优 | §4.4 |
| **G4** | **无保底候选**：现状路径不在候选集内，现状可用时若规划结果更差会被换掉 | churn 风险 / 无谓改路 | §4.3 |
| **G5** | **单条 POST 失败中止整批**（`loop.py:263-265`：`except` → `break`） | 一次意外 1004 废掉整批几十条 | §8 P1 |
| **G6** | **F1/F2 接入容量口径偏乐观**：`uav_access_links` 取"最粗邻边" | UAV 两条 10 Mbps 接入边 + 两个 8 Mbps flow → 误判 F1（实际装得下） | §8 P2 |
| **G7** | **规划耗时未测量**，无局部拓扑/压缩 | 规模增长后可能超预算 | §4.6 |
| **G8** | **无完整量化实验**：EXP 只有静态导入样例；无 A/B 对照 | 赛题「实验验证 24 + 结果分析 16」无原料 | §9 |

### 1.3 v1.1 六原则 ↔ 现状对照

| v1.1 §1.1 原则 | 现状 | V2.0 动作 |
|---|---|---|
| 1. 全局状态、全局资源账本 | ✅ 已实现 | 保持 |
| 2. 局部拓扑搜索 | ❌ 全图 K-最短 | 降级为**按规模触发的可选项**（§4.6），先测量（G7） |
| 3. 稳定链路段压缩（SuperEdge） | ❌ 未实现 | 同上，**排在最后**，且必须能"关闭压缩 = 对照基线" |
| 4. 资源影响 Flow 扩展 | ⚠️ 隐含已实现（全局贪心），但缺**主动让路** | 补 G3（§4.4）—— **本方案的核心增量** |
| 5. 全局规划、局部差异下发 | ✅ 已实现 | 保持 |
| 6. 分层混合求解 | ⚠️ 两阶段贪心 + 局部搜索已有；"按需升级到联合优化"未显式 | 由 §4.4 的让路机制承担；beam/CP-SAT 不进本轮 |

---

## 2. 不可违反的前提

### 2.1 N0~N4：仿真器路径下发硬约束（公理）

2026-11-30 服务器实测确认，提交路径除静态 QoS 外还受三条校验，**任一不满足都返回 1004（HTTP 409）**，
且**报错文案各不相同**（据此可区分失败原因）：

| 约束 | 报错文案 | 依据 | 现有代码落点 |
|---|---|---|---|
| **N0** 首/末跳必须是两端主机的「首条接入链路」 | `路径必须从入口交换机 sN 开始` | `sdncommon.py:267,311-313` + `ctrl.py:113-116` | `snapshot.py::primary_access_of()` 反推 → `candidates.py` 的 `access` 过滤 |
| **N1** 相邻交换机必须直连（via 不能缺跳） | `路径不合法，缺直连链路: sA-sB` | `ctrl.py:117-119` + `openapi.py:1831-1838` | 构图剔除 air → via 不缺跳 |
| **N2** 主机不能作中间跳（uav/air 同为主机） | `必经节点 X 不可中继` | `sdncommon.py:99-103` + `openapi.py:1862-1864` | `snapshot.py::NON_RELAYABLE_NODE_TYPES` |
| **N3** 并行链路会被 K-最短折叠压掉 | （不报错，但选不到备路） | `k_shortest.py:11-22` | `graph.py::node_path_link_options` + `candidates.py::_variants` |
| **N4** `/links` 按 labKey 排序，不能用来推主接入 | — | `openapi.py:206` | 主接入改由已装路径反推 |

> **N0 的直接推论（务必记住）**：一条 flow 的两端接入链路**被钉死**，可选的只有**中间段**。
> 主机的**第二条**接入链路（备用 satcom/vhf/uhf）对该 flow **不可用**。
> ⇒ 任何"换接入边"的候选都是**必被拒**的路径。

### 2.2 数据口径（引用，不复述）

唯一权威源是 `docs/common/modeling/数学建模方案.md` §4–§5。本方案只重申三条最容易错的：

1. **静态 QoS 公式**：`D=Σd`、`J=√Σj²`、`B=min b`、`L=1-Π(1-p)`、`E≈Σε`；
   容差 时延 +1.0ms、抖动/丢包 +1e-9、误码 +1e-12、带宽无容差。
2. **flow 需求聚合取「交集」**（上界维度取 min、带宽下界取 max）——等价于逐业务漏斗判定。
   改成 sum = 自造一条仿真器没有的硬约束。
3. **并发负载聚合取「求和 + 按方向」**——同 flow 多业务、跨 flow 同向负载都要累加。
   ⇒ **需求聚合（max）与负载聚合（sum）是两件事，勿混用。**

### 2.3 纯函数契约（及其理由）

`plan(flows, graph, config, primary_access)` 的输出**只取决于入参**，不看"当前已装路径"。

三条理由（缺一不可）：
1. **闭环不动点可证** —— 一次批下发完成 → `installed == plan` → 再规划（同快照）差集为空 → 静默；
2. **离线可复现** —— 给定场景 JSON 就能算出确定结果，不必连仿真器；
3. **对比公平** —— baseline 与 agent 用同一份快照跑，差异只来自决策核心。

**代价（已知且接受）**：规划器不知道"现状还能用"，可能把一条现状可用的 flow 换成另一条也可用但代价不同的路径。
⇒ 这一层由**闸门（Δmin）与保底候选**（§4.3）来兜，**不是**由规划器兜。

**已实测的反例**：把 incumbent 喂进贪心，在规模场景上**既更差也不稳定**（sce05 592→384）。
⇒ 任何"现状优先"的诉求必须落在**调用方闸门**或**候选集构造**上，不得塞进规划器。

---

## 3. 目标架构

### 3.1 分层与依赖（沿用现有，不新建）

```
┌─── 入口层 ────────────────────────────────────────────┐
│  src/baseline/main.py    传统路径（确定性闭环，零 LLM）  │
│  src/agents/main.py      智能体入口（V2.0 新增）         │
│         ops  ← llm   resource ← a2a + algorithms.flow   │
└───────────────────────┬────────────────────────────────┘
                        ↓ 依赖
┌─── 共享底座 src/common/ ──────────────────────────────┐
│  simulator/   HTTP 适配（client / executor）            │
│  perception/  冻结快照 + 事件流                          │
│  control/     epoch 状态机 / 下发闸门 / 实测校验           │
│  algorithms/  topology · path · flow                    │
│  observability/ 决策时间线 + 指标（V2.0 接线）           │
│  modeling/    纯计算（静态 QoS / flow 聚合 / 代价）        │
│  config/      配置与令牌加载                              │
└────────────────────────────────────────────────────────┘
```

**V2.0 不引入新的一层**，也**不新建目录树**。所有增强都落在既有模块内（§7 给出映射表）。

### 3.2 两条闭环的关系（公平对比的前提）

赛题要对比实验，两侧必须**共用底座、同用计时口径**，唯一差异是"谁做决策、决策带不带协同信息"。

| | baseline | agents |
|---|---|---|
| 感知 | `common/perception` | 同（**不重写**） |
| 快照 | `NetworkSnapshot` | 同 |
| 规划 | `plan()` 纯函数 | 同（**可能带 `priorities` 覆写**，见 §5.3） |
| 闸门 | `dispatch_gate` | 同 |
| 校验 | `verifier` | 同 |
| 计时 | `observability` | 同 |
| **差异** | — | **ops 出态势/诊断（经 A2A）→ resource 收诊断 + LLM 出优先级建议 → 融合进权重** |

> **纪律**：agents 侧**不得**新增一条"绕过闸门直发 POST"的通路。写动作只有一个出口。

### 3.3 三条设计原则（修订版）

v1.1 的三原则（稳定≠空闲、局部≠孤立、全局规划≠全量下发）全部保留，补一条：

1. **稳定 ≠ 空闲** —— 稳定链路仍在资源账本里；
2. **局部 ≠ 孤立** —— 局部搜索只限制"在哪找路径"，不限制"算谁的负载"；
3. **全局规划 ≠ 全量下发** —— 规划全局，下发只发差集；
4. **（新）钉死的不是路径，是接入点** —— 接入链路是**约束**（首/末跳固定），不是**变量**；
   但接入链路上的**负载**是**变量**（跨 flow 汇总、随迁移变化）。

---

## 4. 核心改动设计

### 4.1 接入边语义修正（对应 C1）

v1.1 把接入边当成"可重路由的资源"，是本方案最大的事实性错误。正确的拆法是**两个正交视角**：

| 视角 | 接入边的角色 | 实现 |
|---|---|---|
| **路径选择** | **固定约束**（pin）：flow 的首/末跳被仿真器钉死 | `primary_access_of()` 由已装路径反推 → `candidate_paths(access=...)` 硬过滤 |
| **资源账本** | **可迁移负载**：接入边承载多个 flow 的流量，会随迁移变化 | `directional_demand` 把接入边当普通链路方向累加（已实现） |

由此，v1.1 §2.5 的五态诊断表重写为**接入侧约束诊断**（不再暗示"可切换接入边"）：

| 状态 | 判定 | 动作 |
|---|---|---|
| `ACCESS_PINNED`（常态） | flow 的主接入已反推成功 | 中间段正常搜索 |
| `ACCESS_UNRESOLVED` | 拿不到已装路径（业务刚起/无路径） | **不施加** N0 约束（宁可少约束也不乱约束），并记录"该 flow 未经 N0 校验" |
| `ACCESS_OVERLOADED` | 接入方向上 `load + demand > bw·(1-ρ)` | 物理容量墙 → 走 F1/F2 判定，不投动作预算 |
| `ACCESS_DEGRADED` | 接入边 QoS 已违约但未断 | 仍可绕行，但接入段贡献了不可消除的违约 |

> **不变量**：任何时候，**每条候选路径的首/末跳必须等于该 flow 的主接入**（或该 flow 未反推出主接入）。
> 这条不变量由 `candidates.py` 的 `access` 过滤**在候选生成侧保证**，不依赖下游兜底。

### 4.2 资源账本（对应 C3）

**不新建 `ResourceLedger`** —— 复用现有 `CapacityState`（`src/common/algorithms/flow/models.py`）：

```
CapacityState
├── graph     : nx.MultiGraph          # 边属性含 bandwidth_bps（运行期值）
├── capacity  : dict[link_id, int]      # 单向容量（不是链路总带宽）
└── load      : dict[(link_id, sign), int]  # 已占方向负载
```

V2.0 需要的**增量只有一处**：账本要能回答"**这条链路方向上有哪些 flow 在承载**"（支撑 §4.4 的让路决策与 §9 的归因）。

**增量设计**：`load` 保持数值账本不变，另加一个**可选的**占用索引：

```python
@dataclass
class CapacityState:
    ...  # 现有字段不动
    # 新增（可选，None = 不维护，省内存与构建时间）
    holders: dict[DirKey, set[FlowKey]] | None = None
```

约束：
- **纯函数契约不受影响** —— `holders` 只由 `recompute(plans)` 推导，不引入外部状态；
- **默认关闭** —— `PlanConfig.track_holders` 开关，现有两阶段贪心与局部搜索路径**行为逐位不变**（避免回归）；
- **用途仅两处**：让路决策的瓶颈定位、实验指标的链路-流量反查。

### 4.3 候选生成：双层候选（对应 C4 / G4）

**问题**：`candidates` 按 `path_cost` 升序，现状路径不在其中。规划器可能把一条"现状可用"的 flow
换成另一条"也可用但代价不同"的路径 —— 纯函数契约的代价（§2.3）。

**方案**：候选集分两层，**保底层不进主排序**，只在主层全部不可用时启用。

```
第一层（主层）：现有候选 —— 静态 QoS 硬过滤 + 按 path_cost 升序 + 并行变体展开
                + N0 主接入过滤 + 惩罚集剔除
第二层（保底层）：该 flow 的**现状路径**（若存在且静态 QoS 仍可行）
                —— 不参与主层排序；仅当主层候选「都装不下剩余容量」时作为兜底
```

**实现落点**：`flow/candidates.py::candidate_paths` 增加一个 `fallback` 输出槽位；
`flow/models.py::FlowPlan` 增加 `fallback_path: list[str] | None`；
`flow/placement.py::place_flow` 的 F3 分支在"都装不下"时优先用 `fallback_path`，
其次才是 `flow_plan.candidates[0]`（现状的 degraded 退化）。

**为什么放候选层而不是闸门层**：
- 闸门层（`dispatch_gate`）做的是"**要不要发**"，比较的是加权分；
- 候选层做的是"**有没有更优的**"，比较的是代价与可行性；
- 保底路径的价值正在于"**避免被迫换路**" —— 必须在"选路径"的时刻可见，而不是"事后否决"。

**边界**：
- 保底路径**必须**过静态 QoS（否则本来就在 `needs_repair` 里了）；
- 保底路径**不豁免** N0（现状路径的首/末跳天然就是主接入）；
- 保底路径**不豁免**惩罚集（实测违约过的路径不能当保底）；
- 保底路径被采用时，**必须打标记**（`FlowPlan.degraded` 语义扩展为 `fallback_used`），供实验区分。

### 4.4 联合优化：主动让路机制（对应 G3 —— **本方案的核心增量**）

**问题**：现有局部搜索只对**未预测达标**的 flow 做 hill-climb。
一个"物理上达标但把别人挤到不达标"的 flow **永远不会被主动迁移** → 局部最优。

**场景**（`docs/simulator/sce01_无脚本可达性与最优flow分析.md` 已给出此类形态）：
flow A（高优先级）需要某条瓶颈链路；flow B（低优先级）当前达标但正占着它；
B 有可行替代路径 → **让 B 迁走，A 才能装下**。现有实现做不到，因为 B 是达标的、不参与搜索。

**机制设计**：

```
触发条件（三者同时满足）：
  T1 存在 flow f，flow_plan.degraded == True（容量装不下）
  T2 f 的候选中存在可装下它的路径（否则是物理墙，F1/F2，不该动别人）
  T3 让路是可能的：存在 flow g 满足
     - g 当前预测达标（不主动破坏健康 flow）
     - g 的路径经过 f 装不下的那个 (link_id, sign) 方向   ← 需 holders 索引（§4.2）
     - g 存在替代候选：静态 QoS 通过 + 不在惩罚集 + 自身需求装得下

动作：
  1. 候选释放者排序：按「释放的瓶颈负载量」降序，同量按 g 的 weight 升序（优先动低价值的）
  2. 试算：临时把 g 迁到替代路径 → 重算负载 → 重跑 f 的放置
  3. 接受条件（全部满足才接受）：
     a. 全局加权达标数 **严格提升**（Δ > ε，ε=1e-9），不是持平
     b. f 的 degraded 被消除（或 f 从不达标变为达标）
     c. g 自身迁移后仍预测达标（不允许"牺牲 g 换 f"）
     d. 让路链深度 == 1（不让路套让路，避免级联与不可解释）
  4. 拒绝则回滚，f 保持 degraded（记入实验数据：让路失败原因）
```

**为什么这样设计（三条约束是安全阀）**：

| 约束 | 防的是什么 |
|---|---|
| Δ 必须**严格提升** | 防止"平移"式 churn（改来改去分不出好坏） |
| g 必须**自身仍达标** | 防止用"牺牲一个"换"救一个"的零和动作 |
| 让路链深度 == 1 | 防止级联让路导致的不可解释路径依赖链 |

**与闸门的关系**：让路发生在**规划期**（产出 `plan`），其结果仍要过 `dispatch_gate`
（Δscore ≥ Δmin 才发）。⇒ 让路机制本身**不会**绕过闸门，也不会增加动作预算。

**性能约束**：让路试算复用 `state.recompute(plans)`，成本同一次局部搜索试算。
允许让路的 flow 数量**必须有上限**（`PlanConfig.max_relief_flows`，初值 3），
按"释放瓶颈负载量"取前 N 个候选试算，超出直接放弃（不做全组合）。

### 4.5 目标函数：安全规则层 + 加权目标层（对应 C6）

v1.1 的字典序目标（可达 > 违约数 > 违约程度 > 全体达标 > 拥塞 > 保护健康 > 时延）
在工程上落成**两层**：

**第 1 层：安全规则（硬否决，顺序检查）**

| 序 | 规则 | 判定 |
|---|---|---|
| R1 | **修复优先**：现状路径失效（无路径/断链/静态违约）的 flow 必须先被处理 | `dispatch_gate.needs_repair` |
| R2 | **不新增违约**：不得让原本预测达标的 flow 变为不达标（唯一例外：§4.4 的让路，且需总加权分严格提升） | `weighted_score_with_paths` 差分 |
| R3 | **不降低总加权分**：全局加权达标数不得低于现状 | `weighted_score` 差分 |

**第 2 层：优化目标（max）**

$$
\max \sum_{f \in F} \alpha_f \cdot \mathbb{1}[\text{flow } f \text{ 预测达标}],\qquad \alpha_f = \sum_{s \in f,\ s \text{ 为 test}} 2^{\text{priority}(s)}
$$

（`src/common/algorithms/flow/scoring.py::weighted_score` 的现行口径，**不改**）

**为什么不引入第二套评分**：赛题验收要能回答"联合规划不劣于仅优化目标 flow 的基线"。
若字典序另起一套分，这个对比就**无法用同一把尺**判定。⇒ 字典序的语义保留在 R1~R3，
优化目标仍是唯一的 `weighted_score`。

**待定义（明确标为未决）**：v1.1 §8.3 的"违约**程度**和**持续时间**"。
- "违约程度"没有现成口径（`actual` 只有布尔 `qosMeet` 与五项原始值）；
- "持续时间"需要跨秒采样，成本高。
⇒ **本轮不实现**。若实验分析需要，用 `verifier` 的多窗投票结果反推"连续失配窗数"作为近似，
并在实验记录里标注这是**近似口径**，不是仿真器原生指标。

### 4.6 局部拓扑与 SuperEdge 压缩（对应 G7 —— 降级为按规模触发的可选项）

v1.1 §5/§6 用大量篇幅论证局部拓扑与稳定段压缩。**本轮不做**，理由：

1. **动机未验证**：v1.1 的动机是"搜索空间膨胀"，但当前规模（sce10 45 对节点、3918 flow 全库）
   是否真的膨胀，**没有测量数据**。先测量再优化。
2. **现有实现的复杂度可接受**：K-最短（K=30）+ 局部搜索（10 轮）的实测耗时未记录，
   但全场景库离线复算（16 场景）能在可接受时间内完成 ⇒ 当前规模不是瓶颈。
3. **风险不对称**：SuperEdge 压缩会引入"压缩/不压缩两套结果"的等价性维护成本，
   收益是"规模再涨一个数量级时的性能"。**现在做是提前优化。**

**触发条件（满足任一再启动）**：
- 单次 `plan()` 耗时 P95 > **2s**（预算见 `configs/app.yaml` 语境），或
- 场景规模增长到 ≥ **200 节点 / ≥ 2000 flow**，或
- 规划耗时进入 epoch 总预算的 **> 50%**。

**若触发，落地顺序（不可跳级）**：

| 阶段 | 内容 | 验收 |
|---|---|---|
| L1（先做） | **只做候选剪枝**：K-最短生成时排除"必然违反 N0 首/末跳"的节点对（当前是先算后过滤，白算） | 候选数下降、规划耗时下降、**结果逐位一致** |
| L2 | **局部走廊搜索**：从当前路径 + 问题链路两端出发搜绕行走廊 | 与全图搜索的加权分差 ≤ 阈值；局部不可达时**全局兜底** |
| L3 | **SuperEdge 压缩**：稳定段折叠为超级边，**保留底层 linkId 序列**，下发前展开 | 压缩前后展开的 linkId 序列合法、静态 QoS 聚合一致（容差内）；**关闭压缩 = 对照基线** |

> L1 才是当前最可能真有收益的一步：现在 `k_shortest_paths` 会生成首/末跳不符的路径，
> 然后被 `access` 过滤掉 —— **白算**。把它前移到生成阶段，是纯粹的效率优化，不改语义。

### 4.7 事件合窗与执行协调（已有实现的补强）

现有闭环已是 epoch 状态机（`loop.py`），V2.0 只需补三处：

| # | 补强 | 落点 | 理由 |
|---|---|---|---|
| E1 | **单条 POST 失败不中止整批**（G5） | `loop.py:263-265` 的 `except` 分支：`break` → `continue` + 计数 | 一次意外 1004 废掉整批几十条，是当前最大的可用性缺陷 |
| E2 | **错误码三分类**：`1001`（段不存在/段类型非法/段列表不连续）→ 规划侧 bug，立即中止该 flow；`1004`（链路断开/不连通/参数不满足）→ 重新规划；`1005`（频控）→ 退避重试 | `common/simulator/client.py` + `executor.py` | 现在三类错误都走同一条路，1001（我方 bug）被当成瞬时错误退避重试 = 浪费预算 |
| E3 | **每 flow 只提交一次** | `loop.py::_dispatch` 已按 flow_key 遍历（每 flow 一条） | flow 级路径共享 —— 同一 flow 的多个 service 各发一次会互相覆盖。**当前实现已满足，需加断言保护** |

---

## 5. 多智能体协同接线（对应 G2 —— 赛题 36 分项的运行时）

### 5.1 接线原则

1. **不重写底座**：感知、快照、规划内核、闸门、校验**全部复用** `common/`。
2. **LLM 不进热路径**：LLM 只在**冷路径**（epoch 之外的解释/建议环节）调用，不参与候选生成。
3. **LLM 不生成链路**：提示词已明确禁止（`agents/llm/prompts.py`），输出只到"优先级建议 / 诊断结论"。
4. **确定性兜底**：LLM 超时/失败/输出非法 → **不阻塞闭环**，退化为"无优先级覆写、无诊断"的确定性路径。
5. **仲裁确定性**：`arbitrate()` 同输入必得同输出（已实现，勿引入时间/随机依赖）。

### 5.2 运维智能体（ops）：快照 → 异常清单 → 诊断

**输入**：`NetworkSnapshot`（graph + flows + current_paths）+ 本轮可行动事件。
**输出**：`SituationReport`（异常清单 + `Diagnosis` + 劣化链路清单），经 A2A `DIAGNOSIS` 消息发给 resource。

**异常检测规则（确定性，不用 LLM）** —— 基于已有数据即可算，无需新数据源：

| 异常类型 | 判据 | 数据来源 |
|---|---|---|
| `LINK_DOWN` | 边不在当前 up 链路集合，但出现在某 flow 的现状路径里 | `graph` + `current_paths` |
| `LINK_DEGRADED` | 边的运行期参数与场景基线不一致（带宽/时延/丢包/误码任一变化） | `graph` 边属性 vs 基线 |
| `NODE_DOWN` | 节点不在 online 集合，但在某 flow 现状路径上 | `graph` + `current_paths` |
| `SERVICE_VIOLATION` | `actual.qosMeet == False`（实测违约） | `Service.actual` |

**诊断（可选走 LLM）**：把"受影响 flow + 相关链路 + 事件"喂给 `DIAGNOSIS_PROMPT`，
产出根因 + 置信度 + 自愈建议。**LLM 不可用时退化为规则诊断**（例如：受影响 flow 的现状路径
全部经过同一条已断链路 → 根因=该链路断开，置信度=高）。

**价值定位（诚实）**：诊断结论**不直接改变路径**（那是规划器的职责）。
它的价值是：
- **解释**（赛题「智能体行为质量」）；
- **归因**（区分"agent 修好了"与"仿真器兜底重算了"）；
- **为 resource 的优先级提示提供上下文**。

### 5.3 资源控制智能体（resource）：诊断 + 业务需求 → 优先级建议

**输入**：`SituationReport`（经 A2A）+ flow 需求 + 实测违约情况。
**输出**：`PriorityHint` 列表（`service_id` → `suggested_priority` + `reason`）。

**融合方式（关键设计：保持纯函数契约）**：

`plan()` 增加一个**显式入参**：

```python
def plan(
    flows, graph, config=None, primary_access=None,
    priorities: dict[str, int] | None = None,   # service_id -> 覆写的 priority
) -> dict[FlowKey, FlowPlan]:
```

`flow_weight(services, priorities)` 在计算权重时应用覆写。

**为什么这样不破坏契约**：
- `priorities` 是**显式输入** ⇒ 同输入必得同输出，纯函数性保持；
- baseline 侧传 `None` ⇒ 行为与现状**逐位一致**，对比公平；
- 覆写只影响**权重**（即放置顺序与目标函数），**不影响候选集、不影响静态 QoS 过滤** ⇒
  LLM 无法"指定一条链路"，硬边界守住。

**为什么让 LLM 影响权重而不是别的**：权重决定"谁先占资源"，是资源管控智能体的天然职责；
而候选集由确定性算法决定，是正确性边界。分工清晰。

### 5.4 A2A 协议与仲裁

现有 `a2a/` 已有：`A2AMessage`（5 种类型）、`MessageBus`（同步内存）、`TaskScheduler`（一轮执行序列）、
`arbitrate()`（确定性仲裁）。

**V2.0 的接线**：

```
一轮 epoch 的协同序列（scheduler 排出来的顺序）：
  1. ops 产出 SituationReport ──[DIAGNOSIS]──► resource
  2. resource 调 LLM 产出 PriorityHints（冷路径，可失败）
  3. resource 把 hints 折成 priorities 覆写 + 交给确定性规划器
  4. 规划器出 plan → 闸门判定 → 下发
  5. 若同时有多个来源的动作提议（当前只有一条主路径，暂无冲突源）
     → 走 arbitrate() 预留
```

**仲裁的当前定位**：现在只有**一条**动作来源（规划器），所以仲裁暂时是**预留机制**。
诚实说明：**没有真实冲突源，仲裁就只是摆设**。要在方案里讲清楚"未来冲突从哪来"：
- 多接入边可选时（若未来解除 N0 钉死）；
- 多智能体各自提议改路时；
- 人工干预（workbench 的 `/api/repath`）与 agent 提议冲突时。

**冲突判定**（现有 `ProposedAction.conflicts_with`）：同一 flow_key 上不同路径 = 冲突；
仲裁规则：优先级高者胜（weight 降序 → priority 降序 → flow_key 字典序，**必须全序以保确定性**）。

### 5.5 入口与降级

新增 `src/agents/main.py`，与 `src/baseline/main.py` **结构对称**（共用同一套配置与 client）：

```
src/agents/main.py
├── load_settings / load_open_token          （同 baseline）
├── SimulatorClient(...)                     （同 baseline）
├── Orchestrator(...)                        （同 baseline —— 同一套 epoch 状态机）
├── LLMClient(LLMConfig.from_settings(...))  （新增，冷路径）
├── TaskScheduler / MessageBus / arbitrate   （新增，A2A）
└── ops.SituationCollector / resource.PriorityAdvisor   （新增）
```

**降级矩阵（必须显式实现并可测）**：

| 故障 | 行为 | 闭环是否继续 |
|---|---|---|
| LLM 超时 / 5xx | 退避重试（`max_retries`）→ 仍失败则用规则兜底（无覆写） | ✅ 继续 |
| LLM 返回非 JSON | `parse_json_object` 返回 None → 丢弃该次输出 | ✅ 继续 |
| LLM 完全不可用（`enabled=false` 或代理挂） | 不调 LLM，直接走确定性路径 | ✅ 继续 |
| 快照拉取失败 | 本 epoch 放弃，等下一轮 | ✅ 继续（记错误） |
| 规划异常 | 捕获 + 记录，epoch 结束回 IDLE | ✅ 继续 |

**纪律**：`agents/main.py` **不得**引入绕过 `dispatch_gate` 的写路径。

---

## 6. 可观测性与指标产出（对应 G1）

赛题四项实验指标里三项（**状态感知时间 / 策略生成时间 / 策略下发时间**）由
`common/observability` 产出，但**当前闭环 0 处引用** ⇒ 指标产不出来。V2.0 接线如下。

### 6.1 三个打点位置

| 打点 | 位置 | 含义 |
|---|---|---|
| `PERCEPTION` | `loop.py::_run_epoch` 中 `snapshot = self.snapshots.fetch()` **之后** | 感知完成（快照已冻结） |
| `DECISION` | `plans = plan(...)` + `predicted_compliance(...)` **之后** | 策略生成完成 |
| `DISPATCH` | `_dispatch()` 返回**之后** | 策略下发完成 |

**第四个打点（建议加）**：`VERIFICATION` —— `verifier.verify()` 裁决完成。
赛题指标不含此项，但**结果分析**需要它（恢复时间 = VERIFY − DISPATCH）。

### 6.2 时间口径

- **单调时钟**（`time.monotonic`）算耗时，避免 NTP 调整污染；墙钟时间另行记录，仅用于跨 run 对齐。
- `elapsed_s` 语义 = 距**上一条**时间线事件的间隔 ⇒ 三个打点自然形成
  `perception → decision → dispatch` 的分段耗时。
- **baseline 与 agents 必须用同一个 `DecisionTimeline` 聚合器**，否则指标不可比。

### 6.3 指标产出

`RunMetrics` 已能汇总：感知/决策/下发三段耗时的 count/mean/min/max/p50/total，
以及下发次数、涉及 flow 数、预测达标数、实测达标数。

**缺口**：实测达标数目前无人回填（`verifier` 知道实测结果，但没写进 metrics）。
V2.0 补：在 `verifier._resolve()` 裁决后，把实测达标/失配的 flow 数回填给 `RunMetrics`。

### 6.4 实验记录对接

`experiments/` 的 EXP 记录需要"状态感知时间/策略生成时间/策略下发时间"三列。
V2.0 让 `RunMetrics.to_dict()` 能直接序列化进 EXP 记录的「实测数据」栏位。

---

## 7. 工程落点映射（能力 → 现有模块）

**不新建目录树**。每行标注增量类型。

| 方案能力 | 落点 | 增量类型 | 改动量 |
|---|---|---|---|
| 双层候选（保底路径） | `flow/candidates.py` + `flow/models.py`（`FlowPlan.fallback_path`）+ `flow/placement.py` | 🆕 字段 + 改 `place_flow` | 中 |
| 主接入不变量 | `flow/candidates.py`（已有 `access` 过滤） | ✅ 已有，**加断言保护** | 小 |
| 主动让路机制 | `flow/placement.py`（新函数 `relief_reassign`）+ `flow/planner.py` 编排 | 🆕 | 大 |
| 方向账本 + holders 索引 | `flow/models.py::CapacityState`（加 `holders`）+ `topology/capacity.py`（`recompute` 推导） | 🆕 可选字段，默认关 | 中 |
| 安全规则层 R1~R3 | `flow/scoring.py`（新增比较函数）+ `control/dispatch_gate.py` | 🆕 | 小 |
| `priorities` 覆写入参 | `flow/planner.py::plan` + `modeling/flow.py::flow_weight` | 🆕 可选参数 | 小 |
| 异常检测（确定性） | **新** `agents/ops/collector.py`（`ops/__init__.py` 已有契约） | 🆕 模块 | 中 |
| 优先级建议（LLM） | **新** `agents/resource/advisor.py`（`resource/__init__.py` 已有契约） | 🆕 模块 | 中 |
| A2A 接线 | `agents/a2a/*`（已有） | 🔌 接线 | 小 |
| agents 入口 | **新** `src/agents/main.py` | 🆕 | 中 |
| 观测打点 | `control/loop.py`（3~4 个 `timeline.mark`） | 🔌 接线 | 小 |
| 实测达标回填 | `control/verifier.py` + `observability/metrics.py` | 🔌 接线 | 小 |
| 单条失败不中止整批 | `control/loop.py::_dispatch` | ✏️ 改 1 行 + 计数 | 小 |
| 错误码三分类 | `simulator/client.py` + `executor.py` | ✏️ | 中 |
| 候选剪枝（若触发 L1） | `algorithms/path/k_shortest.py` | ✏️ | 中 |
| SuperEdge / 局部走廊 | **暂不做**（§4.6 触发条件满足后再启动） | ⏸ | — |

---

## 8. 分阶段实施计划

> **时间锚点：初赛 12/15**（提交物 = 设计方案 + 实验结果分析报告；源码/部署包是复赛）。
> 排序原则：**先让赛题指标产得出来（§6）、再让多智能体跑起来（§5）、再提升算法质量（§4）**。

### P0 —— 指标可产出（预计 1 天）

| 任务 | 文件 | 验收 |
|---|---|---|
| P0-1 观测三打点 | `control/loop.py` | 跑一轮 epoch 后 `RunMetrics` 有三段耗时且非零 |
| P0-2 实测达标回填 | `control/verifier.py`、`observability/metrics.py` | `RunMetrics.measured_compliant` 反映实测 |
| P0-3 metrics 可序列化进 EXP 记录 | `observability/metrics.py` | `to_dict()` 输出可直接粘贴进实验记录 |

**验收标准**：一次完整 epoch 后能给出「感知 Xs / 生成 Ys / 下发 Zs」三个数。

### P1 —— 执行鲁棒性（预计 1 天）

| 任务 | 文件 | 验收 |
|---|---|---|
| P1-1 单条 POST 失败不中止整批 | `control/loop.py::_dispatch` | 注入一条 1004，批内其余 flow 仍下发 |
| P1-2 错误码三分类 | `simulator/client.py` | 1001/1004/1005 走不同分支，单测覆盖 |
| P1-3 每 flow 一次提交断言 | `control/loop.py` | 单测：同 flow 不出现两次 POST |

### P2 —— 多智能体接线（预计 3~4 天）· **赛题 36 分项的关键**

| 任务 | 文件 | 验收 |
|---|---|---|
| P2-1 确定性异常检测 | **新** `agents/ops/collector.py` | 给定快照能产出异常清单（单测：断链/劣化/节点下线/实测违约四类各一条） |
| P2-2 `plan()` 加 `priorities` 入参 | `flow/planner.py`、`modeling/flow.py` | 传 `None` 时结果与现状**逐位一致**（黄金快照 diff） |
| P2-3 LLM 优先级建议（冷路径） | **新** `agents/resource/advisor.py` | LLM 挂掉时闭环照常跑（有降级单测） |
| P2-4 A2A 接线 | `agents/a2a/*` | 运维→控制的 DIAGNOSIS 消息能走通（进程内总线） |
| P2-5 **agents 入口** | **新** `src/agents/main.py` | 与 baseline 结构对称，可独立启动 |
| P2-6 仲裁预留验证 | `agents/a2a/arbitration.py` | 同输入同输出（已有单测，补一条"全序"断言） |

**验收标准**：`agents/main.py` 能在仿真器上跑完整 epoch，且产出：
① 异常清单 ② 诊断结论 ③ 优先级覆写 ④ 三段耗时指标。

### P3 —— 算法增强（预计 2~3 天）

| 任务 | 文件 | 验收 |
|---|---|---|
| P3-1 双层候选（保底路径） | `flow/candidates.py`、`models.py`、`placement.py` | 现状可用且规划结果更差时，**不发改路**（闸门层验证） |
| P3-2 holders 索引（可选开关） | `flow/models.py`、`topology/capacity.py` | 开关关闭时行为逐位不变 |
| P3-3 **主动让路机制** | `flow/placement.py`、`flow/planner.py` | 构造"高优先级 flow 被低优先级 flow 堵住"场景，让路后加权分提升且双方均达标 |
| P3-4 安全规则层 R1~R3 | `flow/scoring.py` | 三条规则各有单测 |

**验收标准**：让路机制在构造场景上把加权达标数从 N 提到 N+1，且**未新增任何违约**。

### P4 —— 口径修正与实验（预计 2~3 天，需仿真器在线）

| 任务 | 内容 |
|---|---|
| P4-1 F1/F2 接入容量口径修正（G6） | `uav_access_links` 改为"全部接入链路容量之和"或"按实际规划路径首/末跳判定"，消除误判 F1 |
| P4-2 规划耗时测量（G7） | 测 `plan()` 的 P50/P95，判断是否触发 §4.6 的 L1 |
| P4-3 **A/B 对照实验**（G8） | baseline vs agents，同场景同脚本同初始状态，产出 EXP-0002/0003 |
| P4-4 消融实验 | 按 §9.3 清单，至少做「让路机制」「双层候选」「LLM 优先级」三项 |

> **P4-3/P4-4 是赛题「实验验证 24 + 结果分析 16」的原料**，优先于任何进一步的算法优化。

### P5 —— 可选（不排期，按 §4.6 触发条件）

L1 候选剪枝 → L2 局部走廊 → L3 SuperEdge 压缩；Beam Search / OR-Tools CP-SAT。

---

## 9. 实验验证设计

### 9.1 对照组

| 组 | 策略 | 目的 | 状态 |
|---|---|---|---|
| **A** | 仿真器默认行为（`path.source=system` 兜底重算） | 基线：agent 的真实增量 | ✅ 平台自带 |
| **B** | 本项目 baseline（确定性闭环，零 LLM） | 测"确定性算法 + 闸门"本身的收益 | ✅ 已实现 |
| **C** | baseline + 主动让路（§4.4） | 测核心增量的独立价值 | 🆕 P3-3 |
| **D** | baseline + 保底候选（§4.3） | 测 churn 抑制 | 🆕 P3-1 |
| **E** | **完整 agents**（ops 诊断 + LLM 优先级 + A2A） | 测多智能体协同的独立价值 | 🆕 P2-5 |

每组必须**同场景、同脚本、同初始状态、同采样口径**；差异只能是决策核心。

### 9.2 指标

| 类别 | 指标 | 产出方 |
|---|---|---|
| **时间** | 状态感知时间、策略生成时间、策略下发时间（三项均为 P50/P95） | `RunMetrics`（P0-1 接线后） |
| **保障能力** | test 业务 QoS 满足率、达标 flow 数、违约 flow 数 | `verifier` + `scoring` |
| **动作效率** | 下发次数、涉及 flow 数、平均每 epoch 动作数、churn 率 | `RunMetrics` + `DispatchBatch` |
| **归因** | agent 下发 vs system 兜底重算的路径条数比 | `path.source`（**必查**，否则结论无效） |
| **恢复** | 故障 → 恢复达标的时间（DISPATCH → VERIFICATION） | 时间线 |
| **协同** | LLM 调用次数、成功率、总耗时、优先级覆写采纳率 | `CallLedger` |

### 9.3 消融（至少做前三项）

1. **无让路 vs 有让路**（C vs B）—— 核心增量的价值
2. **无保底候选 vs 有保底候选**（D vs B）—— churn 抑制
3. **无 LLM 优先级 vs 有**（E vs B）—— 多智能体的价值
4. **纯 test 保护 vs 统一保护所有 running**（口径对比）
5. **固定接入边 vs 反推主接入**（重写 v1.1 消融 #8：测"反推准确率"与"缺失时的不施加约束"）

### 9.4 归因纪律（不可省）

**仿真器自带兜底重路由**（`openapi.py` 的 `_schedule_recheck` → `_best_alt_path`，DFS 限 8 跳，
**无 QoS 达标路径则降级取"违规项最少"的 best-effort 路径**）。因此：

- **不能只用"最终 QoS 达标率"评价 agent** —— 仿真器兜底也会把业务救回来；
- 必须按 `GET /services/{id}` 的 **`path.source`** 区分：`agent` = 本项目下发，
  `system` = 仿真器重算；
- agent 的价值是**更早**（不等 0.5s 防抖）、**更准**（严格达标而非 best-effort 降级）、**更省**（不触发额外路径变更事件）。

> 详见 `docs/common/control/闭环状态机与收敛判据.md` §6.5。

### 9.5 实验记录

- `experiments/index.md` 先占号（EXP-0002 起）。
- 每组一个 EXP 记录：场景三元组、输入文件哈希、**三段耗时 + 保障能力 + 动作效率 + 归因拆分**。
- **不虚构数据**：未真正跑过的场景留空标「未跑」，不填 0 冒充事实。

---

## 10. 风险与待核对

### 10.1 风险

| 风险 | 影响 | 处理 |
|---|---|---|
| **LLM 不可用/超时** | 优先级建议缺失 | 显式降级（§5.5），闭环不阻塞；`CallLedger` 记录失败率 |
| **LLM 优先级覆写导致动作 churn** | 动作数爆炸，评测扣分 | 覆写只影响权重；闸门 Δmin 仍把关；每 epoch 覆写上限 |
| **让路机制引发震荡** | A↔B 反复换路 | 严格提升判据 + 深度 1 + `min_switch_interval` 防抖 + 闸门 |
| **保底候选掩盖真实劣化** | 现状差却"能留就留" | 保底路径必须过静态 QoS；实测违约进惩罚集后不可作保底 |
| **holders 索引增加构建开销** | 规划变慢 | 默认关闭；仅让路决策需要时开 |
| **agents 与 baseline 不公平对比** | 结论无效 | 同一底座、同一计时、同一闸门；差异只在决策核心 |
| **仿真器兜底重算污染归因** | 高估 agent 贡献 | 强制按 `path.source` 拆分（§9.4） |
| **单条 POST 失败中止整批**（未修前） | 一次 1004 废掉整批 | P1-1 |
| **服务器不可达** | 无法做真机实验 | 离线单测与场景库复算先行；实验数据待环境恢复后补 |

### 10.2 待核对（**不要自行拍板**）

| # | 事项 | 缺什么证据 |
|---|---|---|
| Q1 | `actual.errPct`（百分数 0~100）与 `requirement.ber`（无量纲）如何逐项对应判定 | 官方对 `errPct ↔ ber` 的换算口径 |
| Q2 | "违约程度与持续时间"的官方评测口径 | 赛题评分细则是否含此项、如何量化 |
| Q3 | `service-paths.json` 初始路径是否做全局负载均衡（ISS-0002 草稿已问） | 出题组回复 |
| Q4 | `POST /simulation/start` 在评测镜像是否可用（当前镜像未实现，走 UI 的 `/sdn-ui/start`） | 评测环境实测 |
| Q5 | 优先级方向"8 最高、1 最低"（现状采用） | 官方确认 |
| Q6 | `node_move` 失效是否需修（改 `conf/linkTypes.json` 补 `losMeters` + 改脚本 attrs） | 是否属于赛题要求的事件类型 |
| Q7 | F1/F2 口径：`docs/common/algorithms/flow级联合选路.md` §2 记「F2 尽力保 test」但实现里 F2 与 F1 同为 hard（**完全不管**） | 计分口径确认后再改 |

### 10.3 明确不做（本轮）

- 局部拓扑 / SuperEdge 压缩（§4.6，未触发）
- Beam Search / OR-Tools CP-SAT
- OR-Tools / ILP 精确求解
- 解除 N0 的接入边可切换（**仿真器不允许**）
- 观测口径的负载估计（破坏纯函数契约）
- 多路并发下发 / 批量事务（公开 API 不支持）
- 仿真器发布件的任何改动

---

## 11. 依据索引

**权威口径（冲突时以其为准）**

1. `docs/competition_desc/仿真软件接口.md` —— 12 接口、错误码、幂等/频控、路径语义
2. `docs/competition_desc/仿真环境使用说明.md` —— 场景文件、事件类型、运行方式
3. `docs/common/modeling/数学建模方案.md` §4–§6 —— **两套 QoS 唯一权威源**
4. `src/CLAUDE.md` / 根 `CLAUDE.md` —— 口径与硬约束

**已核实的实现事实**

5. `docs/common/simulator/接口清单与语义.md` §4.2.1 / §4.4 —— N0~N4
6. `docs/common/simulator/场景脚本特征梳理.md` —— 事件簇结构、容量争用形态、兜底重算
7. `docs/common/algorithms/flow级联合选路.md` —— F1/F2/F3、纯函数契约、实测反例
8. `docs/common/algorithms/拓扑构建与容量记账.md` —— 方向容量记账
9. `docs/common/algorithms/扩展指引.md` —— 扩展规约与四个坑
10. `docs/common/control/闭环状态机与收敛判据.md` §6.5 —— 归因纪律
11. `docs/simulator/sce01_无脚本可达性与最优flow分析.md` —— 容量墙形态
12. `sim_src/netsim/`（`sdncommon.py` / `ctrl.py` / `openapi.py`）—— 只读源码副本，行号为解码件行号

**代码锚点**：`src/common/{perception,algorithms,control,observability,simulator,modeling}/`、`src/agents/{ops,resource,a2a,llm}/`

**V2.0 的工程推导**（非事实）：双层候选、主动让路机制、holders 索引、安全规则层、
优先级覆写入参、A2A 接线时序、实验对照组与消融清单 —— 均为**待实验验证**的设计，
须按 §8 逐项验收，不得跳过验收直接进下一步。
