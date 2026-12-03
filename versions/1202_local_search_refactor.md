# 1202_local_search_refactor

**修改日期**：2026-12-02

**修改内容**：`local_search` 可读性重构（**行为不变**）。核心改动三处：

1. **评分支持路径覆盖**（`flow/scoring.py`）：`score_with_state(..., overrides=…)` 与
   `flow_meets_utilization(..., path=…)` 可按「假设路径」打分，不再需要临时改写
   `FlowPlan.path` 再改回来；`weighted_score_with_paths` 改用覆盖表实现，
   删掉了原先「临时改 path + try/finally 恢复」的妥协。
2. **容量记账收回 `CapacityState`**（`flow/models.py`）：新增 `without_flow` /
   `with_flow` / `recompute_with_paths`，局部搜索里的手工账本（base/trial/best
   三份负载 + 0 值残键清理 hack）全部消失，减载产生的 0 值键由 `_prune_zero`
   统一处理，「增量 == 全量」的不变量由账本自身保证。
3. **局部搜索拆成命名步骤**（`flow/placement.py`）：`_searchable`（值不值得搜）
   → `CapacityState.without_flow`（基底账本）→ `_best_trial`（试算并择优，纯函数）
   → `local_search`（编排）。`local_search` 从 70 行降到约 30 行，
   **唯一对 `flow_plan.path` 的写入就是「采纳」**。

新增单测：`flow/tests/test_capacity_state.py`（账本增量==全量、缺省即无路径）、
`test_scoring.py`（覆盖打分 == 手工换路径打分、覆盖不改 plans）、
`test_local_search_incremental.py`（`_best_trial` 不改 plans）。

**验证**：黄金快照 `scripts/plan_dump.py` 重构前后**逐字节相同**；15 场景库
（候选 10、ρ=0.2）合计加权达标数 greedy 10506 → full 13236（+25.99%）、
13/15 场景为正、degraded 2→2，与重构前完全一致；`uv run pytest src/ tests/` 全绿。

相关文档：`docs/common/algorithms/flow级联合选路.md` §4–§5、
`docs/common/algorithms/扩展指引.md` §3。
