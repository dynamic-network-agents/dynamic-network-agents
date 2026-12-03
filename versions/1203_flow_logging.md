# 1203_flow_logging

**修改日期**：2026-12-03

**修改内容**：闭环关键节点补结构化日志（逐 flow 明细），让「有哪些 flow / key 值 / 路径 /
service id / test 与 background / 达标情况」在日志里直接可见。

## 一、新增报告格式化模块

`src/common/observability/flow_report.py`（**只依赖 stdlib**，不认识算法类型——调用方转成
普通结构再传入，符合 observability「记录，不参与决策」的分层）：

| 报告 | 场景 | 内容 |
|---|---|---|
| `flow_state_report` | epoch 快照 | flow 键 / service 清单（**含 test·background 标记与优先级**）/ 现状路径 / 实测达标 n-of-m |
| `flow_plan_report` | 规划完成 | 分类 F1·F2·F3 / 权重 / 候选数 / 规划路径 / 预测达标 / 退化分配 |
| `dispatch_report` | 下发 | service_id / 旧路径 → 新路径 / 是否修复 / 受理结果 |
| `verify_report` | 校验 | 预测 vs 实测 / 票数 / 是否失配 |

每条报告 = 人读一行 + `extra` 结构化字段（JSONL 副本可直接消费）。

## 二、接入点

| 节点 | 位置 | 级别 |
|---|---|---|
| epoch 快照 | `control/loop.py::_log_snapshot` | INFO |
| 规划完成 | `control/loop.py::_log_plan` | INFO |
| 下发 | `control/dispatcher.py::dispatch` | INFO |
| 校验（逐 test flow） | `control/verifier.py::_log_verify` | INFO |

配套改动：

- `BatchDispatcher.dispatch` 新增可选参数 `current_paths`（仅用于日志给出「旧路径 → 新路径」，
  不影响决策）；`loop.py` 传 `snapshot.current_paths`。
- `loop.py` 新增 `_measured_of(services)`：统计 (达标数, 有实测数据的业务数)，
  无实测数据的业务不进分母。
- 明细**按 flow 键排序**输出（可跨 run 直接 diff）。
- `planner.py` 的逐 flow「放置路径」日志降为 **DEBUG**——同一信息由闭环的「规划完成」块
  统一输出，避免打两遍。

## 三、验证

- 新增 `src/common/observability/tests/test_flow_report.py`（9 个用例）：各报告的
  人读格式、空路径/无实测的降级写法、extra 字段、JSON 可序列化。
- `uv run pytest src/ tests/`：235 passed / 7 skipped。
- **闭环轨迹等价性**：与重构前的 loop 对照实现跑同一套 mock 场景 → 8/8 逐条一致；
  黄金快照 `scripts/plan_dump.py` 逐字节相同（行为未变，只是多了日志）。
- 端到端：mock 场景实跑，日志内容与格式符合预期（见文档 §5 示例）。

**文档同步**：`docs/common/observability/日志系统.md` 新增 §5「关键日志点（闭环）」（四个
节点的行格式 + 示例 + extra 字段说明），相关文件表补 `flow_report.py` 与其单测。
