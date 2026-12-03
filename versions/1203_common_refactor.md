# 1203_common_refactor

**修改日期**：2026-12-03

**修改内容**：`src/common/` 全量可读性重构（**行为不变**，Tier A 纯函数层 + Tier B 控制/感知层）。

**Tier A（纯函数层）**

1. `modeling/qos_checker.py`：`check_qos` 改**表驱动**——`_CHECKS` 规格表按固定顺序
   （delay→jitter→bandwidth→packet_loss→ber）列出五项，每项给取值、比较方向与容差来源。
   严格保持 `violations` 顺序与 `margin` 符号（上界型 = 需求−实际；带宽 = 实际−需求）。
2. **flow 键口径去重**：新增 `modeling/models.py::flow_key_of(src, dst)`；
   `Service.flow_key` 与 `perception/snapshot.py::running_flow_map`（原先手抄
   `(a, b) if a <= b else (b, a)`）都改用它。
3. **查表与字段拷贝去重**：新增 `modeling/graph_index.py::require_link_ends`（端点查表的
   唯一实现）与 `modeling/models.py::link_params_of`（边属性 → `LinkParams` 的唯一实现）；
   `topology/graph.py::link_endpoints`、`modeling/path_qos.py::edge_data_by_link_id`、
   `path_qos.compose_qos`、`link_quality.path_cost` 全部改为复用。
4. `algorithms/topology/capacity.py`：`add_load`/`remove_load` 合并到内部 `_apply`；
   `max_utilization` 直接遍历（不再先建字典）。
5. `algorithms/topology/graph.py`：`build_graph` 单遍建节点、边属性构造抽 `_edge_attrs`；
   补 PEP8 空行。
6. `simulator/client.py`：查询参数拼装抽 `_params`；`_request` 拆成 `_send`（HTTP）+
   `_decode`（包络解析）两段；频控码提为常量 `_RATE_LIMIT_CODE`。
7. **类型注解现代化**：`client.py`（14 处）与 `modeling/models.py`（8 处）
   `Optional[X]` → `X | None`，与全仓其它模块一致。
8. `algorithms/path/single_flow.py`：清理悬空 `todo`，补「代价相同时按时延升序兜底」的说明。

**Tier B（控制/感知层）**

9. `control/loop.py`：触发判定与 epoch 启动**分离**——`_epoch_trigger(now, force)` 只判定
   （返回 `Trigger` 枚举：FORCED/EVENT/RECONCILE/HEARTBEAT），`_start_epoch(trigger)` 只执行；
   四个触发分支不再重复「清状态 + reset_correction + _run_epoch」。
   **心跳分支保持「按间隔探测」语义**（无论是否命中违规都更新心跳计时并探测一次）。
10. `control/loop.py`：「无序 flow 键 → 提交方向」抽为模块级 `oriented_path()`（可单测）。
11. `perception/snapshot.py`：`fetch()` 只做编排——`primary_access_map`（N0 反推）与
    `sample_scope`（test 采样范围）提为模块级纯函数；`running_flow_map` 复用 `flow_key_of`。

**验证**（三重）

- **特征化快照**：重构前后对 15 场景库 + 全部关键纯函数（QoS 判定表 ×20 组、构图、
  路径工具、容量记账、flow 键、规划器输出、事件过滤、HTTP 请求形状）做 64MB 输出比对，
  **逐项一致**（唯一差异是 `requestId` 里的运行时刻时间戳，属噪声）。
- **黄金快照**：`scripts/plan_dump.py` 重构前后逐字节相同。
- **全库指标**：greedy 10506 → full 13236（+25.99%）、13/15 场景为正、degraded 2→2，与重构前一致。
- `uv run pytest src/ tests/`：200 passed / 7 skipped（新增 9 个用例：QoS 表驱动口径、
  `flow_key_of`、`link_params_of`、`require_link_ends`、`primary_access_map`/`sample_scope`、
  `oriented_path`）。

**明确不做**（附理由）：不合并 `Requirement` 与 `LinkParams` 基类（两者语义被文档明确区分：
业务需求 vs 链路参数）；不改 `OrchestratorConfig` 结构（被 `baseline/main.py` 与
`configs/app.yaml` 使用，改成嵌套 dataclass 属 API 变更）；不删 `single_flow.py` 与
`common/util/` 空壳。

**文档同步**：`docs/common/modeling/数学建模方案.md` §5.2（表驱动口径）、
`docs/common/control/闭环状态机与收敛判据.md` §2.1（触发判定与 epoch 启动分离）、
`docs/common/perception/感知口径与事件机制.md` §1（快照组装分工 + flow 键口径）、
`docs/common/simulator/接口清单与语义.md` §1.2（client 分层）、
`docs/common/algorithms/flow级联合选路.md` §1（flow 键唯一实现）、
`src/CLAUDE.md`（模块地图 + 「单一实现清单」）。
