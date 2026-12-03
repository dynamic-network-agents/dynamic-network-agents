"""关键节点的 flow 日志报告（人读一行 + 结构化字段）。

本模块只依赖 stdlib——`common/observability` 的分层要求是「记录，不参与决策」，
所以这里只做**格式化**，不认识任何算法类型：调用方把数据转成普通结构
（dict / list / 标量）再传进来。

四类报告：

| 报告 | 场景 | 内容 |
|---|---|---|
| `flow_state_report` | epoch 开始 | flow 键 / service 清单（含 test·background 标记与优先级）/ 现状路径 / 实测达标 n-of-m |
| `flow_plan_report` | 规划完成 | 分类 F1·F2·F3 / 权重 / 候选数 / 规划路径 / 预测达标 / 退化分配 |
| `dispatch_report` | 下发 | service_id / 旧路径 → 新路径 / 是否修复 / 受理结果 |
| `verify_report` | 校验 | 预测 vs 实测 / 投票数 / 是否失配 |

每条报告都带 `extra`（结构化字段），日志系统的 JSONL 副本会原样带上，
供实验统计直接消费。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence


@dataclass(frozen=True)
class Report:
    """一条可记录的报告：人读一行 + 结构化字段（JSONL 用）。"""

    line: str
    extra: dict[str, Any]


def _key_text(flow_key: Sequence[str]) -> str:
    return f"({flow_key[0]},{flow_key[1]})"


def _path_text(path: Sequence[str]) -> str:
    return ">".join(path) if path else "-"


def flow_state_report(
    flow_key: Sequence[str],
    services: Sequence[dict[str, Any]],
    current_path: Sequence[str],
    measured: tuple[int, int],
) -> Report:
    """flow **现状**：service 清单（test·background 标记 + 优先级）、现状路径、实测达标。

    `services` 每项形如 `{"id": ..., "kind": "test"|"background", "priority": int}`；
    `measured` = (达标数, 有实测数据的业务数)。
    """
    svc_text = " ".join(
        f"{s.get('id', '?')}({s.get('kind', '?')},p{s.get('priority', '?')})"
        for s in services
    ) or "-"
    met, total = measured
    measured_text = f"{met}/{total}" if total else "n/a"
    line = (
        f"flow {_key_text(flow_key)} | {svc_text} | "
        f"现状路径 {_path_text(current_path)} | 实测达标 {measured_text}"
    )
    return Report(line, {
        "flow_key": list(flow_key),
        "services": [dict(s) for s in services],
        "current_path": list(current_path),
        "measured_met": met,
        "measured_total": total,
    })


def flow_plan_report(
    flow_key: Sequence[str],
    flow_class: str,
    weight: float,
    candidate_count: int,
    path: Sequence[str] | None,
    predicted: bool,
    degraded: bool = False,
) -> Report:
    """flow **规划决策**：分类、权重、候选数、选定路径、预测达标。"""
    line = (
        f"flow {_key_text(flow_key)} | 分类 {flow_class} | 权重 {weight:g} | "
        f"候选 {candidate_count} | 规划路径 {_path_text(path or [])} | "
        f"预测达标 {'是' if predicted else '否'}"
    )
    if degraded:
        line += " | 退化分配"
    return Report(line, {
        "flow_key": list(flow_key),
        "flow_class": flow_class,
        "weight": weight,
        "candidate_count": candidate_count,
        "planned_path": list(path or []),
        "predicted_compliant": bool(predicted),
        "degraded": bool(degraded),
    })


def dispatch_report(
    service_id: str,
    flow_key: Sequence[str],
    old_path: Sequence[str],
    new_path: Sequence[str],
    *,
    repaired: bool = False,
    result: str | None = None,
) -> Report:
    """**下发**一条路径：service_id、旧路径 → 新路径、是否修复、受理结果。"""
    line = (
        f"下发 {service_id} flow {_key_text(flow_key)} | "
        f"旧路径 {_path_text(old_path)} → 新路径 {_path_text(new_path)}"
    )
    if repaired:
        line += " | 修复"
    return Report(line, {
        "service_id": service_id,
        "flow_key": list(flow_key),
        "old_path": list(old_path),
        "new_path": list(new_path),
        "repaired": bool(repaired),
        "result": result,
    })


def verify_report(
    flow_key: Sequence[str],
    predicted: bool,
    observed: bool | None,
    meet_votes: int,
    miss_votes: int,
) -> Report:
    """**校验**一条 flow：预测 vs 实测、投票数、是否失配。"""
    observed_text = {True: "达标", False: "失配", None: "样本不足"}[observed]
    line = (
        f"校验 flow {_key_text(flow_key)} | "
        f"预测 {'达标' if predicted else '未达标'} | 实测 {observed_text} | "
        f"票 {meet_votes}:{miss_votes}"
    )
    return Report(line, {
        "flow_key": list(flow_key),
        "predicted_compliant": bool(predicted),
        "observed_compliant": observed,
        "meet_votes": meet_votes,
        "miss_votes": miss_votes,
        "mismatch": observed is False,
    })
