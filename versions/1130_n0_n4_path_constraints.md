# 1130_n0_n4_path_constraints

**修改日期**：2026-11-30

**修改内容**：把 2026-11-30 在**服务器实测**确认的四条仿真器口径（N0~N4）落到文档与代码，
消除"下发了必被拒的路径"这一类正确性缺陷。

**N0~N4 是什么**

| # | 问题 | 证据 | 影响 |
|---|---|---|---|
| **N0** | 提交路径的**首/末跳必须是两端主机的「首条接入链路」**（主接入），否则仿真器 1004「路径必须从入口交换机 sN 开始」 | `sdncommon.py:267,311-313`（flow 的 entry/exit = 主机首条接入链路）+ `ctrl.py:113-116`（`validate` 比对 `via[0]`/`via[-1]`）；dry_run 实测 | 我们全库 **20/3918** 个 flow 的选中路径会踩；一条被拒即**中止整批** |
| **N1** | **空中节点（air）不可中继**，但发布件生成器会把 air 写进业务的**备选路径**，且这些路径**能过静态 QoS** → 提交被 1004「缺直连链路」 | `sdncommon.py:99-103`（uav/air 同为主机）+ `openapi.py:1862-1864`（主机只能作首/末锚点）；实测 sce04 的 `BGV0014` 路径3 原样 POST → `409 / 1004 / 缺直连链路 s18-s20, s24-s7` | 静态 QoS 过滤挡不住 → 必须构图剔除 |
| **N2** | **并行链路被折叠**：K-最短在 MultiGraph 上先折成简单图，每对节点只留**时延最小**的一条 → 并行备路不可见；且"时延最小但带宽更窄"的那条会被静态 QoS 误杀 | `k_shortest.py:11-22`、`graph.py:83-98`（源码里原有 todo）；实测 conf01/sce10 有 11/45 对属"时延最小但带宽更窄" | 当前库不触发误杀（最窄并行边 20 Mbps > 最高需求 11 Mbps），属埋雷 |
| **N3** | **`/links` 的返回顺序是按 labKey 排序的**，不能用来推导"主接入链路" | `openapi.py:206` `sorted(status['links'].items())` | 决定 N0 的实现方式：改用"**已装路径的首/末跳**"反推 |
| **N4** | 仿真器 flow 表含**全主机对兜底的空流位**（实测 55 条里 45 条无业务实例） | `sdncommon.py:319-323`；`/net` 实测 flows=55 / paths=10 | 对我们与 workbench 均无影响（都按 service 分组推导 flow）→ 仅文档记录 |

**改动文件**

- `src/common/algorithms/topology/graph.py`——新增 `node_path_link_options()`（还原每跳并行备选）；
  `node_path_to_link_ids()` 改**带宽够用优先、时延次之**；`normalize_path()` 从
  `flow/candidates.py` **归位**到本模块（它只依赖图，`common/perception` 也要用，而
  perception 只允许依赖 `common/modeling` + `common/algorithms.topology`）。
- `src/common/algorithms/flow/candidates.py`——`candidate_paths()` 增 `access` 参数（主接入过滤）；
  候选生成增加「单跳替换」变体展开（并行备路）；`normalize_path` 改为从 topology 重导出。
- `src/common/algorithms/flow/models.py`——`PlanConfig` 增 `max_parallel_variants`（默认 8）。
- `src/common/algorithms/flow/planner.py`——`plan()` 增 `primary_access` 入参并下传给候选生成。
- `src/common/perception/snapshot.py`——新增 `primary_access_of()`（由已装路径反推主接入）；
  `NetworkSnapshot` 增 `primary_access` 字段；构图按 `nodeType` 剔除 `air`
  （`NON_RELAYABLE_NODE_TYPES`）。
- `src/common/control/loop.py`——把 `snapshot.primary_access` 传给 `plan()`。
- `tests/test_reroute_loop.py`——mock 补齐仿真器语义（**业务启动即有初始路径** +
  **入口/出口交换机校验** + 支持断链）；受影响的用例改为"现状路径经**已断**的并行边"来触发修复下发。
- `src/common/algorithms/topology/tests/test_graph.py`、`flow/tests/test_candidates.py`、
  `src/common/perception/tests/test_snapshot.py`（新建）——新增 13 条用例覆盖 N0/N1/N2。

**文档**

- `docs/common/simulator/接口清单与语义.md`——新增 §4.2.1「路径下发的三条硬约束」
  （含实测报错文案）、§4.4「flow 表在 ctrl 路由 /net，且含空流位」。
- `docs/common/simulator/场景脚本特征梳理.md`——新增 §1.5「空中节点的真实角色」、
  §3.5「业务端点的簇内/簇间分布（95% 跨簇）」、§4.1.1「事件作用对象分布」、
  §5.5「骨干 fiber 断链 → 跨簇业务无解」、§6.1.1「真正的容量墙在接入段」；
  修正 §1.2/§1.3/§6.3 关于骨干备路可用性与簇内并行边的旧表述。
- `docs/overview/项目背景.md`——「空中节点承担中继」标注为**待核对（实现不支持）**。
- `docs/common/algorithms/flow级联合选路.md`——新增 §3.1「候选生成的三条硬约束」。
- `simulator/README.md`——runbook 补充"换场景必须 `docker restart servicesim-tx/rx`、
  且必须在实例启动**之前**"（实测：实例起来后再 restart 会把业务实例杀掉 → 全部 `finished`）。
- `CLAUDE.md` / `src/CLAUDE.md`——「关键事实」与「核心数据模型与口径」补 N0~N3。

**校验**

- 全量单测：**150 passed / 7 skipped**（HEAD 基线 137；新增 13 条用例）。
- **全场景库离线复算**（16 场景 / 3918 flow，用发布件 `paths[0]` 作现状路径反推主接入）：

  | 指标 | 改动前 | 改动后 |
  |---|---|---|
  | 选中路径首跳 ≠ 主接入 | 9 | **0** |
  | 选中路径末跳 ≠ 主接入 | 11 | **0** |
  | 选中路径经 air | 0 | **0** |
  | 候选经 air | 有（10 条/sce05） | **0** |
  | 无路径 flow | 53 | **28**（并行变体展开救回 25 个） |

- 服务器真实 POST 复验（sce04）：含 air 的已发布路径3 → `409 / 1004 / 缺直连链路`；
  同业务无 air 的路径1 → `200 / code=0`。

**遗留（本次未做，另行排期）**

1. **P3-b：单条 POST 失败不应中止整批**（`loop.py:261-263` 目前是 `break`）。
   N0/N1 已把"必被拒的路径"挡在候选之外，但任何一次意外 1004 仍会废掉整批几十条。
2. **P1~P4**：双层候选（保底路径）、放置顺序与账本完整性、提交主体选择、三通道下发闸门；
   以及 Q1~Q3 三个待定口径（"所有 flow 都下发"是否改为"每个 flow 都有计划路径 +
   现状失效必修复"、`submit_service` 的适用范围、F1/F2 接入容量口径是否本轮修）。
3. **F1/F2 接入容量口径**：`uav_access_links` 取"最粗邻边"，多接入链路时可能误判
   （UAV 有两条 10 Mbps 接入边、两个 8 Mbps flow → 判 F1，实际装得下）。
