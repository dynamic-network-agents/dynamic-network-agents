# flow 级联合选路

> 定位：**`src/common/algorithms/flow/` 的算法规格**——F1/F2/F3 分类、两阶段贪心、
> 局部搜索、评分口径。
> 关联：候选生成见 [路径算法与取舍](路径算法与取舍.md)；目标函数与约束见
> [数学建模方案](../modeling/数学建模方案.md) §6。

---

## 1. 决策单位与目标

决策单位是 **flow**（无序端点对），不是 service。目标：

$$\max \sum_{f \in F} \alpha_f \cdot \mathbb{1}[\text{flow } f \text{ 预测达标}]$$

其中 $\alpha_f = \sum_{s \in f,\,s \text{ 为 test}} 2^{priority(s)}$（项目口径：**8 最高、1 最低**）。
纯背景 flow 权重为 0。

约束：
- **静态 QoS**（用 flow 需求交集判定，等价于逐业务判定）；
- **方向容量**：链路方向负载 ≤ $b_e(1-\rho)$。

**实测校准**：sce01 的 94 个 flow 中有 14 个承载多条业务，且**这 14 个全部存在需求冲突**
（同 flow 内各指标上限/下限不同；sce05 3/3、sce10 4/4 同样 100% 冲突）——
**需求交集判定确实必要，不能按 service 逐个规划**。
flow 键是**无序端点对**（【据】`sim_src/netsim/openapi.py:1746` `_flow_for` 按 src/dst IP 键控）：
A→E、A→F、A→G 是 3 个不同 flow（可走不同路径），而 A→E 与 E→A 是同一个 flow。
键的**唯一实现**是 `common/modeling/models.py::flow_key_of(src, dst)`——
`Service.flow_key` 与快照对账 `running_flow_map()` 都用它，避免多处各写一遍排序规则。
详见 [场景脚本特征梳理](../simulator/场景脚本特征梳理.md) §3.4。

---

## 2. 三类 flow（F1/F2/F3）

判据是**端点接入链路**的方向需求：

| 类 | 判据 | 处理 |
| --- | --- | --- |
| **F1** | 接入链路**纯 test** 方向需求 > 容量 | 物理容量墙，牺牲 |
| **F2** | test 放得下，但 test+background 超容 | 背景诱因，尽力保 test，不保证 |
| **F3** | 全放得下 | 正常分配 |

**代码**：`src/common/algorithms/flow/classification.py::classify_flow`

**判定单位是 (节点, 方向) 对**：判据读的是 node 级数值（`demand` / `access` 都是
node 级），所以同一个节点的两个方向要分别比。flow_key 是无序端点对、flow 内业务
可双向，同一节点会以「出向 + 入向」两种身份各出现一次。

**F1 优先于 F2**（两者都是硬失败，但 F1 是物理墙、更严重）：判定必须**先扫全部方向
判 F1，再判 F2**。早返回会让「先命中的 F2」掩盖「另一方向上的 F1」，使分类取决于
遍历顺序（已修，见 `versions/1129_classify_flow_f1_precedence.md`）。

**近似口径（重要）**：`access_links`（`uav_access_links`）返回的是「每个 UAV 一条链路」
的查表——取该 UAV 相邻链路里**带宽最大**的一条，只用于判 F1/F2，不参与容量记账。
一个 UAV 有多条接入链路时只取最粗的那条，故判出的 F1/F2 得到的是**乐观上界**
（窄链路不参与比较）。要精确应改成全部接入链路容量之和，或用实际规划路径的首/末跳判定。

> **为什么要分类**：F1/F2 是**物理不可行**，不是路由问题。为它们换路径只是浪费
> 动作预算——闭环对硬失败 flow「钉住」（现状可用就不动）。
>
> **口径待核对**：文档写 F2「尽力保 test，不保证」，但实现里 F2 与 F1 同为
> `FlowClass.hard`——**不计入**加权达标数、**不进入**下发批、不参与收敛判据，
> 即「完全不管」而非「尽力保」。改动前需先确认计分口径。

---

## 3. 两阶段贪心

**代码**：`src/common/algorithms/flow/placement.py::place_flow`

1. **Test 优先（方案 A：摊开）**：非硬失败的 flow 按 $w_f$ 降序，在"静态可行 + 方向容量装得下"的候选里，选**叠加后自身方向最大利用率最小**的路径；都装不下则取利用率最低的一条并标 `degraded`。
2. **F1/F2 与纯背景（方案 B：紧凑装箱）**：在剩余容量里，选"装得下"的候选中**叠加后自身方向最大利用率最大**的路径（塞进刚好合适的窄路径，宽链路留空给之后的大 flow）；都装不下则取利用率最低者，尽量少挤占 test 链路。不改混合 flow 的 test 部分（混合 flow 已随 test 一起定）。
3. **并行链路按当下账本重选**（`resolve_parallel`，2026-12-02 起）：候选的每个**中间跳**，在带宽够用的并行边中选"加上本 flow 后该方向利用率最低"的一条（并列按时延、再按 linkId）。**首/末跳不动**（主接入，N0 钉死）；重选后须仍过静态 QoS，且不得落在实测违约的惩罚集里。

> **为什么按"叠加后利用率"选**：利用率依赖实时账本，账本在贪心过程中逐条变化，所以只能在放置时选，不能在候选生成阶段静态排序。候选集、K-最短、静态 QoS 口径都不变。
>
> **已知代价（2026-12-02 实测，见 [扩展指引](扩展指引.md) §3.2）**：在当前场景库上，以"预测达标加权数"为指标，当前准则合计 13612，**低于**改动前的首次适应（14170，-3.9%），但 `degraded` 从 5 降到 2。这一结论不否定准则对抗扰动的价值，但说明它**不是**预测达标数的优化方向。

**利用率口径修正（2026-11-25）**：原来用**全网**最大利用率，只要网上存在一条不可避瓶颈，所有候选就并列成同一个值，退化成"取第一条"。现在只看**候选自身**经过的链路方向（`path_utilization`）。

---

## 3.1 候选生成的三条硬约束（2026-11-30 实测后新增）

候选不只是"静态 QoS 可行的路径"——**仿真器对提交的路径还有三条校验**，不满足就 1004
（HTTP 409）。候选生成阶段就把它们挡掉，避免下发必被拒的路径（并因
`loop.py` 的"一条失败中止整批"而废掉整批）。

| 约束 | 候选侧做法 | 代码 |
|---|---|---|
| **① 首/末跳 = 两端主机的「主接入」链路** | 用 `access=(源主接入, 宿主主接入)` 过滤；主接入由**已装路径**反推（已装路径首/末跳即主接入） | `flow/candidates.py::candidate_paths(access=…)`；`perception/snapshot.py::primary_access_of` |
| **② 路径不得经过主机（air）** | 构图阶段按 `nodeType` 剔除 `air` → 候选里不可能出现 | `perception/snapshot.py::NON_RELAYABLE_NODE_TYPES` |
| **③ 并行边择优** | 折叠 MultiGraph 会压掉并行备路 → 还原每跳备选并展开成「单跳替换」变体；择优按**带宽够用优先、时延次之** | `topology/graph.py::node_path_link_options`；`flow/candidates.py::_variants` |

**① 的直接推论（重要）**：仿真器把 flow 的入口/出口交换机钉死在两端主机的**首条接入
链路**上（`sdncommon.py:267,311-313` + `ctrl.py:113-116`）→ **一条 flow 的两端接入
链路是被钉死的**，可选的只有**中间段**；主机的**第二条**接入链路（备用 satcom/vhf/uhf）
对该 flow **不可用**。

> **拿不到主接入时**（业务还没装上路径）→ 不施加约束（`access=None`），宁可少约束
> 也不乱约束。真实环境里每个 running 业务都有已装路径（实测抽样 40/40）。

---

## 4. 局部搜索

**代码**：`src/common/algorithms/flow/placement.py::local_search`

对**未预测达标**的 test flow 逐个换候选路径，只要优先级加权达标数提升就接受
（hill-climb），轮数上限 `local_search_rounds`。实现拆成四步：

| 步骤 | 函数 | 职责 |
|---|---|---|
| 1 | `_searchable` | 值不值得搜：硬失败 / 纯背景 / 无路径 / **已达标** → 不搜 |
| 2 | `CapacityState.without_flow` | 基底账本：当前负载 − 该 flow 自己的占用 |
| 3 | `_best_trial` | 逐个候选试算，挑出分数最高且优于当前分的那个（**纯函数**） |
| 4 | `local_search` | 编排前三步，**唯一对 `flow_plan.path` 的写入就是「采纳」** |

> **负载试算**：增量法（`without_flow` + `with_flow`），与全量 `recompute_with_paths`
> 结果逐键一致（含键集合，不允许 0 值残键；由 `CapacityState._prune_zero` 保证），
> 见 `src/common/algorithms/flow/tests/test_capacity_state.py` 与
> `tests/test_local_search_incremental.py`。
> **并行重选**：试算候选时同样按"去掉本 flow 自身占用后"的账本重选中间跳并行链路（`resolve_parallel`），惩罚集同样生效。
> **打分用路径覆盖**：试算时通过 `score_with_state(..., overrides=…)` 按假设路径打分，
> **不临时改写 `FlowPlan.path`**（改写再恢复的旧做法已废弃，见 [扩展指引](扩展指引.md) §3）。
> 优化方向见 [扩展指引](扩展指引.md) §3。

---

## 5. 评分口径

**代码**：`src/common/algorithms/flow/scoring.py`

| 函数 | 用途 |
|---|---|
| `flow_meets_utilization` | 单 flow 是否预测达标（全部 test 业务的自身方向最大利用率 ≤ `utilization_limit`）；可传 `path` 按**假设路径**判定 |
| `score_with_state` | 按给定负载算优先级加权达标数；可传 `overrides`（`flow_key -> 假设路径`）**不改动 `FlowPlan.path`** |
| `weighted_score` | 按各 flow **当前计划里的路径**评分 |
| `weighted_score_with_paths` | 按**给定路径**评分（用于与「已装路径」对比得 Δscore）；不再临时改写 `plans` |
| `predicted_compliance` | 逐 flow 的预测达标布尔（供闭环校验「预测 vs 实测」） |

**达标判据**：某 flow 的**全部 test 业务**，在其**自身方向**上的最大链路利用率
≤ `utilization_limit`（默认 1.0）。

> **`bandwidth_headroom` 与 `utilization_limit` 是两个不同阈值，勿混用**：
> 前者是**摆放时留多少余量**（$\rho$，默认 0.2），后者是**判定达标时允许多大利用率**
> （默认 1.0）。

---

## 6. 纯函数契约

规划器输出只取决于 `(flows, graph, config)`，**不看当前已装路径**：同一份快照重算两次
必然完全一致（离线已验证）。

**为什么必须纯**：
- 闭环的不动点可证——一次批下发完成 → `installed == plan` → 再规划（同快照）差集为空 → 静默；
- 离线可复现——给定场景 JSON 就能算出确定结果，不必连仿真器；
- 可对比——baseline 与 agent 用同一份快照跑，差异只来自决策核心。

**为什么不把 incumbent 喂进贪心**（现状优先）：实测在规模场景上既更差也不稳定
（sce05 592→384）。

**代价**：`weighted_score_with_paths` 为评估「给定路径」需临时改写 `plans` 里的
`p.path` 再恢复（`try/finally`）——这是纯函数契约下的必要妥协，注意别让异常路径
留下污染。

---

## 7. 本场景预期（sce20261010-conf02/sce01）

- 40 条业务 → **17 个 flow**，其中 **8 个含 test**（6 混合 + 2 纯 test）。
- **F1 为 0 个**：所有 UAV 的 test-only 需求最高只到 60%（UAV0001 出/入 35%/60%）。
- **F2 硬失败 3 个 flow / 5 条 test 业务**：TSV0002/0005/0006/0007/0008。
- 静态可达性上界分析见 [sce01 无脚本可达性与最优 flow 摆法](../../simulator/sce01_无脚本可达性与最优flow分析.md)。

---

## 8. 代码位置

| 模块 | 职责 |
| --- | --- |
| `flow/models.py` | 规划域纯模型（`FlowClass` / `FlowPlan` / `PlanConfig`） |
| `flow/ledger.py` | 规划期容量账本（`CapacityState`：图 + 单向容量 + 方向负载 + 增量试算） |
| `flow/classification.py` | F1/F2/F3 分类 + `UavDemand` 汇总（只服务分类） |
| `flow/candidates.py` | 路径归一化 + K-最短候选生成 |
| `flow/scoring.py` | 达标判定与加权评分 |
| `flow/placement.py` | 放置顺序（`placement_order`）+ 两阶段贪心 + 局部搜索 |
| `flow/planner.py` | 门面：重导出公共 API + `plan()` 编排 |

单测：`flow/tests/test_ledger.py`（账本增量==全量）、
`flow/tests/test_local_search_incremental.py`（增量==全量、试算不改 plans）、
`flow/tests/test_scoring.py`（路径覆盖等价性）。

---

## 9. 验收标准

见 [传统基线选路方案](../../baseline/传统基线选路方案.md) §7。
