# 1202 启动顺序无关的对账触发（方案 1 + 方案 2）

**修改日期**：2026-12-02

**修改内容**：

- 背景：原闭环是纯边沿触发——只认可行动事件，`pending→running` 被过滤，`skip_history=True`
  又跳过启动前的历史事件，因此"算法先于业务启动"或"进程中途重启"时，存量 running 业务
  永远不会被规划；启动时的 `force=True` 首轮若在业务启动前执行，会规划空集并误判收敛。
- `src/common/perception/snapshot.py`：新增 `running_flow_map()`，只拉业务列表做轻量对账
  （`serviceId → flow 键`），不触发完整快照的详情拉取。
- `src/common/control/loop.py`：
  - 新增对账状态（`_running` / `_running_changed_at` / `_last_reconcile` / `_planned_flows`）
    与 `_observe_running` / `_uncovered_flows` / `_reconcile_due`；
  - IDLE 增加对账触发分支（未覆盖 flow + 安静窗口到期 → 开新 epoch，复用合窗节流）；
  - `_run_epoch` 结束时记账 `_planned_flows |= set(flows)`；running 集合变化时按当前值裁剪；
  - **移除启动时的 `step(force=True)` 首轮强制规划**，首轮改由对账触发；
  - 文档字符串重写触发章节（事件边沿 + 对账水平两条路径）。
- 配置：`OrchestratorConfig` 新增 `running_settle_s`（默认 10.0，安静窗口）、
  `reconcile_interval_s`（默认 5.0，对账间隔）；`configs/app.yaml` 对应
  `running_settle_sec` / `reconcile_interval_sec`，`src/baseline/main.py` 读取。
- 测试：`tests/test_reroute_loop.py` 的 mock 业务列表补齐 `srcNodeId/dstNodeId`（对齐真实
  列表接口）；新增 `tests/test_reroute_startup.py` 7 例，覆盖业务未启动不规划、启动后等安静
  窗口、窗口期内集合变化重计时、新 flow 被对账发现、同 flow 新业务不重复规划、进程重启补规划、
  停止后重启再规划。全量 182 passed / 7 skipped。
- 文档：`docs/common/control/闭环状态机与收敛判据.md` §1 状态表、§2 触发与合窗（重写为两条
  路径）、§7 配置项、§8 伪代码；`src/CLAUDE.md` A2 决策改为"只用公开令牌，不调 `/api/ctrl/*`"；
  `docs/common/modeling/数学建模方案.md` 同步 A2 口径。
