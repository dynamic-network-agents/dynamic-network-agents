"""链路占用报告（人读一行 + 结构化字段）。

与 `flow_report.py` 同款约定：**纯格式化**，只认普通结构（dict / 标量），
不 import 任何算法类型 —— 调用方（控制层）把负载算好再传进来。

| 报告 | 场景 | 内容 |
|---|---|---|
| `link_load_report` | epoch 开始 | 链路 id / 类型 / 两端 / 带宽 / **两个方向各自**的占用与利用率 / 经过的 flow 数 / 超容标记 |
| `link_load_summary` | epoch 开始 | 链路数 / 被占用链路数 / 超容链路数 / 最高利用率 |

**口径**（与 `common/algorithms/topology/capacity.py` 一致，勿混用）：

- 占用 = 各 flow 的**需求带宽之和**按方向累加到**已装路径**上 → **模型占用**，
  **不是实测吞吐**（仿真器公开 API 不提供链路级实测流量）；
- 链路**全双工**：两个方向是**独立令牌桶**，各自与带宽比较，**不相加**；
- 利用率 = 该方向占用 / 该链路带宽（> 100% 即超容）。
"""
from __future__ import annotations

from typing import Any, Sequence

from common.observability.flow_report import Report

#: 占用超过带宽时打「超容」；达到该比例打「高占用」。
HIGH_UTIL_RATIO = 0.8


def _mbps(bps: int) -> str:
    return f"{bps / 1e6:.3f}Mbps"


def link_load_report(
    link_id: str,
    link_type: str,
    end_a: str,
    end_b: str,
    bandwidth_bps: int,
    load_ab: int,
    load_ba: int,
    flow_count: int = 0,
) -> Report:
    """单条链路的带宽与占用。

    `load_ab` = `end_a→end_b` 方向已占带宽，`load_ba` = `end_b→end_a` 方向；
    两者**各自**与 `bandwidth_bps` 比较（全双工，两个独立令牌桶）。
    """
    cap = bandwidth_bps
    util_ab = (load_ab / cap) if cap > 0 else 0.0
    util_ba = (load_ba / cap) if cap > 0 else 0.0
    top = max(util_ab, util_ba)
    over = cap > 0 and top > 1.0
    if over:
        flag = " | 超容"
    elif cap > 0 and top >= HIGH_UTIL_RATIO:
        flag = " | 高占用"
    else:
        flag = ""
    line = (
        f"链路 {link_id} [{link_type}] {end_a}↔{end_b} | 带宽 {_mbps(cap)} | "
        f"占用 {end_a}→{end_b} {_mbps(load_ab)}({util_ab * 100:.1f}%) / "
        f"{end_b}→{end_a} {_mbps(load_ba)}({util_ba * 100:.1f}%) | "
        f"flow {flow_count}{flag}"
    )
    return Report(line, {
        "link_id": link_id,
        "link_type": link_type,
        "end_a": end_a,
        "end_b": end_b,
        "bandwidth_bps": cap,
        "load_ab_bps": load_ab,
        "load_ba_bps": load_ba,
        "util_ab": util_ab,
        "util_ba": util_ba,
        "flow_count": flow_count,
        "over_capacity": over,
    })


def link_load_summary(
    link_count: int,
    used_link_count: int,
    over_capacity: Sequence[dict[str, Any]],
    max_utilization: float,
    max_utilization_link: str = "",
) -> Report:
    """全场链路占用汇总（超容清单 + 最高利用率）。

    `over_capacity` 每项形如 `{"link_id":..., "direction": "A→B", "util": 1.43}`。
    """
    over_text = (
        "、".join(
            f"{item.get('link_id', '?')}({item.get('direction', '?')},"
            f"{float(item.get('util', 0.0)) * 100:.1f}%)"
            for item in over_capacity
        )
        or "无"
    )
    line = (
        f"链路占用汇总：链路 {link_count} 条，已占用 {used_link_count} 条，"
        f"超容 {len(over_capacity)} 条，最高利用率 {max_utilization * 100:.1f}%"
        f"（{max_utilization_link or '-'}）| 超容明细 {over_text}"
    )
    return Report(line, {
        "link_count": link_count,
        "used_link_count": used_link_count,
        "over_capacity_count": len(over_capacity),
        "over_capacity": [dict(item) for item in over_capacity],
        "max_utilization": max_utilization,
        "max_utilization_link": max_utilization_link,
    })
