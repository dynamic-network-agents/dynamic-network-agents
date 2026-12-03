# 1203_loop_flow_reorg

**修改日期**：2026-12-03

**修改内容**：`control/loop.py` 上帝类拆分 + `algorithms/flow/` 文件夹规整（**行为不变**）。

## 一、`loop.py`：拆出 3 个协作对象

`Orchestrator` 原本同时承担 6 个关注点、14 个状态字段平铺在一个类里。现在：

| 新文件 | 类 | 接管的状态与方法 |
|---|---|---|
| `control/config.py`（新） | `PerceptionConfig` / `DispatchConfig` / `ConvergenceConfig` / `StartupConfig` + `OrchestratorConfig` | 闭环配置的**四组子配置**（按关注点分组） |
| `control/triggers.py`（新） | `TriggerTracker` | 事件合窗计时、待处理标志、心跳计时、强制重开标志 |
| `control/reconcile.py`（新） | `ReconcileTracker` | running 集合观测、安静窗口、未覆盖 flow 判定、已规划登记 |
| `control/dispatcher.py`（新） | `BatchDispatcher` | 防抖状态 + 防抖判定 / 批内中止探测 / 方向修正 / POST / 节流 |

- `loop.py` 只剩**相位状态机 + epoch 编排**；`_run_epoch` 再拆出 `_plan_batch`（规划 + 过闸门）。
- `oriented_path`（提交方向修正）从 `loop.py` 挪到 `dispatcher.py`，`loop.py` 重导出保持兼容。
- **API 变更**：`OrchestratorConfig` 由 26 个平铺字段改为 4 组子配置；
  `configs/app.yaml` 的键**不变**（面向用户的配置面），映射改到 `src/baseline/main.py`；
  `tests/test_reroute_loop.py`、`tests/test_reroute_startup.py`、`scripts/smoke_epoch.py` 同步改为嵌套构造。
- `Orchestrator` 的公开属性（`events` / `verifier` / `snapshots` / `phase` / `batch_count` / `config`）保持不变。

## 二、`algorithms/flow/` 规整

| 动作 | 说明 |
|---|---|
| 新增 `flow/ledger.py` | `CapacityState` + `_prune_zero` 从 `models.py` 移出（账本带图依赖、含增量试算**算法**，与「规划域纯模型」不是一类东西） |
| `flow/models.py` 瘦身 | 只留规划域纯模型：`FlowClass` / `FlowPlan` / `PlanConfig` |
| `UavDemand` 迁移 | `models.py` → `classification.py`（与它的唯一工厂 `per_uav_demand` 同居） |
| 新增 `placement_order()` | 放置顺序策略从门面 `planner.py` 挪到 `placement.py`，门面只做编排 |
| 导入路径拉直 | `scoring.py` 直接从 `topology/graph.py` 导入 `normalize_path`（不再经 `candidates.py` 中转；`candidates.py` 保留重导出并注明实现位置） |
| docstring 修正 | `planner.py` 的模块名列表（原文写的是 `flow_models.py` 等旧名）、`flow/__init__.py` 分工表 |
| `src/CLAUDE.md` | 修正「三个子域互不依赖」（实际 `flow` 依赖 `topology`）；更新 flow/ 与 control/ 模块表 |

影响面已核实：`CapacityState` / `UavDemand` / `flow.models` **无任何外部使用者**（全在 `flow/` 内部）。

## 三、顺带修掉的类型回归

表驱动 `check_qos` 曾把 `margin["bandwidth"]` 从 **int** 变成 **float**（数值相等、类型不同）。
特征化快照改用**严格字符串级**比对后暴露，已修回 int（`qos_checker.py` 的 `_CHECKS` 不再强转 float）。

## 四、验证（四重）

1. **闭环轨迹等价**：把重构前的 `loop.py` 复原成对照实现，与新实现跑同一套 mock 场景
   （强制首轮 / 心跳 / 校验失配→纠正轮 / 批内新事件中止 / 自身事件不打断 / 批次预算 /
   改路防抖 / 对账触发），逐步比对 `(POST 数, phase, 批次计数, 惩罚集, 事件游标, applied 列表)`
   → **8/8 场景逐条一致**。
2. **特征化快照**（严格字符串级）：15 场景库 + 关键纯函数（QoS 判定 ×20 组、构图、路径工具、
   容量记账、flow 键、规划器输出、事件过滤、HTTP 请求形状）→ **完全一致**（唯一差异是
   `requestId` 里的运行时刻时间戳）。
3. **黄金快照**：`scripts/plan_dump.py` 逐字节相同；**全库指标**：greedy 10506 → full 13236
   （+25.99%）、13/15 场景为正、degraded 2→2，与重构前一致。
4. `uv run pytest src/ tests/`：216 passed / 7 skipped（新增 16 个用例：
   `control/tests/test_triggers.py`、`test_reconcile.py`、`test_dispatcher.py`）。

**文档同步**：`docs/common/control/闭环状态机与收敛判据.md` §2.2（模块分工）+ §7.1（配置分组）、
`docs/common/algorithms/flow级联合选路.md` §8（模块位置表）、`src/CLAUDE.md`（模块地图 + 规划器分层）。
