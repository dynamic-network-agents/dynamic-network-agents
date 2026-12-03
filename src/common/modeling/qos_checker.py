"""QoS 硬约束判定（五项，逐项带容差）。

容差对齐仿真器 netsim/openapi.py `_qos_violations`（硬编码，勿改）：

    D <= req.delay_ms + 1.0
    J <= req.jitter_ms + 1e-9
    B >= req.bandwidth_bps          （无容差）
    L <= req.packet_loss_rate + 1e-9
    E <= req.ber + 1e-12

实现是**表驱动**：`_CHECKS` 按「判定顺序」列出五项，每项给出取值、比较方向与
容差来源；`check_qos` 只负责跑表、收集违约项与剩余裕度。

**两类指标的方向不同（勿混用）**：
- **上界型**（时延/抖动/丢包/误码）：实际 ≤ 需求 + 容差，裕度 = 需求 − 实际；
- **下界型**（带宽）：实际 ≥ 需求 − 容差，裕度 = 实际 − 需求。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from common.modeling.models import Requirement
from common.modeling.path_qos import QoSMetrics


@dataclass(frozen=True)
class Tolerances:
    delay_ms: float = 1.0
    jitter_ms: float = 1e-9
    packet_loss: float = 1e-9
    ber: float = 1e-12
    bandwidth: float = 0.0


@dataclass
class QoSResult:
    feasible: bool
    violations: list[str] = field(default_factory=list)
    # 每项剩余裕度（正=有余量，负=已违约）。时延/抖动/丢包/误码为 req-实际；带宽为 实际-req。
    margin: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class _Check:
    """一项 QoS 判定的规格。

    - `upper=True`：上界型指标（实际 ≤ 需求 + 容差），裕度 = 需求 − 实际；
    - `upper=False`：下界型指标（实际 ≥ 需求 − 容差），裕度 = 实际 − 需求。
    """

    name: str
    upper: bool
    actual: Callable[[QoSMetrics], float]
    required: Callable[[Requirement], float]
    tolerance: Callable[[Tolerances], float]


#: 五项判定的规格表；**顺序即 `violations` 的顺序**（delay→jitter→bandwidth→packet_loss→ber）。
_CHECKS: tuple[_Check, ...] = (
    _Check("delay", True,
           lambda q: q.delay_ms, lambda r: r.delay_ms, lambda t: t.delay_ms),
    _Check("jitter", True,
           lambda q: q.jitter_ms, lambda r: r.jitter_ms, lambda t: t.jitter_ms),
    _Check("bandwidth", False,
           lambda q: q.bandwidth_bps, lambda r: r.bandwidth_bps,
           lambda t: t.bandwidth),
    _Check("packet_loss", True,
           lambda q: q.packet_loss_rate, lambda r: r.packet_loss_rate,
           lambda t: t.packet_loss),
    _Check("ber", True,
           lambda q: q.ber, lambda r: r.ber, lambda t: t.ber),
)


def check_qos(qos: QoSMetrics, req: Requirement, tol: Tolerances = Tolerances()) -> QoSResult:
    """五项 QoS 判定：违约项列表 + 每项剩余裕度。"""
    violations: list[str] = []
    margin: dict[str, float] = {}

    for check in _CHECKS:
        actual = check.actual(qos)
        required = check.required(req)
        if check.upper:
            violated = actual > required + check.tolerance(tol)
            margin[check.name] = required - actual
        else:
            violated = actual < required - check.tolerance(tol)
            margin[check.name] = actual - required
        if violated:
            violations.append(check.name)

    return QoSResult(feasible=len(violations) == 0, violations=violations, margin=margin)
