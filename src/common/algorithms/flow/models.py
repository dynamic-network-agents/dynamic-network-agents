"""规划器的数据模型与配置：flow 分类、flow 计划、规划配置。

本模块只放**规划域的纯结构体**，不含算法、不含图依赖；依赖方向上处于
`algorithms/flow` 内其他模块的最底层（不依赖它们，避免循环导入）。

命名口径：
- `flow_class` 指 F1/F2/F3 三类（不用 `cls`，避开 classmethod 惯例）；
- `bandwidth_headroom`（摆放裕度 ρ）与 `utilization_limit`（预测达标阈值）是
  **两个不同的阈值**，勿混用：前者是「摆放时留多少余量」，后者是「判定某 flow
  预测达标时允许的最大链路利用率」。

**不在本模块的东西**（各有归属）：
- 容量账本 `CapacityState`（带图依赖、含增量试算算法）→ `flow/ledger.py`；
- 按 UAV 汇总的需求 `UavDemand`（只服务分类）→ `flow/classification.py`。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from common.modeling.flow import FlowKey
from common.modeling.models import Requirement, Service


class FlowClass(Enum):
    """flow 的可行性分类（数学建模 §6.5）。"""

    F1 = "F1"   # 接入链路 test-only 超容（物理无解）
    F2 = "F2"   # 接入链路 test 放得下、test+bg 超容（实际硬失败）
    F3 = "F3"   # 可行

    @property
    def hard(self) -> bool:
        """是否硬失败（F1/F2 物理上救不回来，不投入动作预算）。"""
        return self in (FlowClass.F1, FlowClass.F2)


@dataclass
class FlowPlan:
    """一个 flow 的规划结果：分类、需求、候选路径与最终选中的路径。"""

    flow_key: FlowKey
    services: list[Service]
    requirement: Requirement
    weight: float
    flow_class: FlowClass
    candidates: list[list[str]] = field(default_factory=list)
    path: list[str] | None = None
    #: 是否「退化分配」——没有候选装得下剩余容量，只能退到最便宜的静态可行路径
    degraded: bool = False


@dataclass
class PlanConfig:
    """规划参数。"""

    candidate_path_count: int = 8          # 每 flow 的候选路径条数（K-最短）
    bandwidth_headroom: float = 0.1         # 摆放裕度 ρ：负载 ≤ bw·(1-ρ)
    link_cost_weights: dict[str, float] | None = None   # 链路代价权重（候选排序）
    enable_local_search: bool = True        # 是否做局部搜索（hill-climb）
    local_search_rounds: int = 10           # 局部搜索轮数上限
    utilization_limit: float = 1.0          # 预测达标阈值：自身方向最大利用率 ≤ 该值
    # 单条 K-最短路径展开出的并行备选变体上限（N2：主选 + 各跳备选）
    max_parallel_variants: int = 8
    # 实测违约过的路径：flow_key -> {路径元组}，规划时剔除（无其它候选时回退）
    excluded_paths: dict[FlowKey, set[tuple[str, ...]]] = field(default_factory=dict)
