"""闭环配置：四组子配置 + 总配置。

分组依据是**关注点**（不是数值类型）：

| 组 | 关注点 | 管什么 |
|---|---|---|
| `PerceptionConfig` | 感知与规划输入 | 候选条数 K、轮询间隔、事件分页、构图剔除、摆放裕度 ρ、事件历史跳过 |
| `DispatchConfig` | 下发闸门与批执行 | Δmin 门槛、同一 flow 改路防抖、批内 POST 节流、全场批次预算 |
| `ConvergenceConfig` | 收敛判据与节流 | 批后静置、校验窗数/票数、纠正轮上限、事件合窗、静默期心跳 |
| `StartupConfig` | 启动与稳定判定 | 对账查询间隔、running 集合安静窗口 |

**注意**：`configs/app.yaml` 的键**不变**——那是面向用户的配置面（口径见
`docs/common/control/闭环状态机与收敛判据.md`），到本结构的映射代码在
`src/baseline/main.py`。
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class PerceptionConfig:
    """感知与规划输入。"""

    candidate_path_count: int = 30         # 每 flow 的候选路径条数（K-最短）
    poll_interval_s: float = 1.0           # 主循环轮询间隔
    event_page_limit: int = 100            # 事件分页大小
    skip_history: bool = True              # 启动时用服务器 tsUs 初始化事件游标，跳过历史事件
    excluded_link_ids: set[str] = field(default_factory=set)   # 构图剔除的链路
    excluded_node_ids: set[str] = field(default_factory=set)   # 构图剔除的节点（如 EXT001）
    link_cost_weights: dict[str, float] | None = None          # 链路代价权重（排序用）
    bandwidth_headroom: float = 0.2        # 摆放裕度 ρ（与 utilization_limit 是两个阈值）


@dataclass
class DispatchConfig:
    """下发闸门与批执行。"""

    min_gain_threshold: float = 2.0        # Δmin：优先级加权收益门槛（单位 Σ2^priority，2^1 为最小）
    min_switch_interval_s: float = 10.0    # 同一 flow 两次改路的最小间隔（防抖）
    batch_pace_s: float = 0.1              # 批内 POST 间隔（≈10 次/秒）
    max_batches_per_run: int = 60          # 全场下发批次上限（防"没有尽头"）


@dataclass
class ConvergenceConfig:
    """收敛判据与节流。"""

    batch_settle_s: float = 10.0           # 批后静置时长
    verify_window_count: int = 5           # 校验采样窗数（1s 一窗）
    verify_required_votes: int = 3         # 判定达标/失配所需的票数
    corrective_round_limit: int = 1        # 每个 epoch 允许的有界纠正轮数
    event_coalesce_s: float = 3.0          # 事件合窗：最后一个可行动事件静默多久才规划
    heartbeat_interval_s: float = 60.0     # 静默期心跳间隔


@dataclass
class StartupConfig:
    """启动与稳定判定（对账 + 安静窗口）。"""

    running_settle_s: float = 10.0         # running 业务集合连续静止多久才允许规划
    reconcile_interval_s: float = 5.0      # 对账查询间隔（查 /services 列表，轻量）


@dataclass
class OrchestratorConfig:
    """闭环总配置：四组子配置。"""

    perception: PerceptionConfig = field(default_factory=PerceptionConfig)
    dispatch: DispatchConfig = field(default_factory=DispatchConfig)
    convergence: ConvergenceConfig = field(default_factory=ConvergenceConfig)
    startup: StartupConfig = field(default_factory=StartupConfig)
