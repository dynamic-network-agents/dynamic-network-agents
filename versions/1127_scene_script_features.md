# 1127_scene_script_features

**修改日期**：2026-11-27

**修改内容**：新增 `docs/common/simulator/场景脚本特征梳理.md`——从**仿真脚本侧**
（`simulator/conf/`、`simulator/data/gen_conf*`、`simulator/data/scenarios/`）
系统梳理 V3 方案前需要的结构性事实底座。

**新增文档**：`docs/common/simulator/场景脚本特征梳理.md`

内容：拓扑三层结构（簇内 mesh / 簇间骨干双并行 / 端别类型池）、链路类型能力区间与
容差不对称、四类业务的 QoS 需求差异与「除卫通外单跳必不达标」、flow 级键控与
需求冲突实测、**事件簇时间结构与密度实测**（38% 间隔为 0 秒、81% 脚本尾簇压在
1560s 同刻）、劣化倍率实测、两套 QoS 的三个分叉源、资源争用真实形态
（骨干容量过剩 15~25 倍 vs mesh 劣化后超载 2~30 倍）、仿真器自带兜底重算机制与
归因纪律、12 条 V3 设计启示、待核对清单、实测口径附录。

证据标注分四档：【据】配置/源码/数据直达依据、【测】本文实测统计、
【推】归纳推断不作依据、【待核对】依据不足。

**同步更新**：
- `docs/index.md`——目录树 + 完整索引表新增本篇；
- `docs/common/perception/感知口径与事件机制.md`——补合窗参数的实测依据与
  「非官方口径」提示；
- `docs/common/control/闭环状态机与收敛判据.md`——新增 §6.5「归因纪律：
  区分 agent 路径与仿真器兜底路径」（按 `path.source` 区分 `agent`/`system`）；
- `docs/common/algorithms/拓扑构建与容量记账.md`——补容量实测校准提示；
- `docs/common/algorithms/flow级联合选路.md`——补 flow 需求冲突实测与无序端点对语义。

**校验**：全量文档链接检查——本篇 8 条链接全通；仓库既有 17 处死链均在
`docs/work_bench/B03_Network_Workbench_UI_可行性分析.md`（存量问题，未改动）。
