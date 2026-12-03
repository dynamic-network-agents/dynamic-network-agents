"""关键节点 flow 日志报告单测（`common/observability/flow_report.py`）。"""
import json

from common.observability.flow_report import (
    dispatch_report,
    flow_plan_report,
    flow_state_report,
    verify_report,
)


def test_flow_state_report_lists_services_with_kind_and_priority():
    report = flow_state_report(
        ("UAV1", "UAV2"),
        [
            {"id": "TSV0001", "kind": "test", "priority": 6},
            {"id": "BGV0007", "kind": "background", "priority": 2},
        ],
        ["L1", "L2", "L3"],
        (1, 2),
    )
    assert report.line == (
        "flow (UAV1,UAV2) | TSV0001(test,p6) BGV0007(background,p2) | "
        "现状路径 L1>L2>L3 | 实测达标 1/2"
    )
    assert report.extra["flow_key"] == ["UAV1", "UAV2"]
    assert report.extra["current_path"] == ["L1", "L2", "L3"]
    assert report.extra["measured_met"] == 1
    assert report.extra["measured_total"] == 2
    assert report.extra["services"][0]["kind"] == "test"


def test_flow_state_report_handles_empty_path_and_no_measurement():
    report = flow_state_report(("A", "B"), [], [], (0, 0))
    assert "现状路径 -" in report.line
    assert "实测达标 n/a" in report.line
    assert report.line.startswith("flow (A,B) | - |")


def test_flow_plan_report_shows_class_weight_candidates_and_prediction():
    report = flow_plan_report(
        ("UAV1", "UAV2"), "F3", 16.0, 12, ["L1", "L2"], True, degraded=False,
    )
    assert report.line == (
        "flow (UAV1,UAV2) | 分类 F3 | 权重 16 | 候选 12 | "
        "规划路径 L1>L2 | 预测达标 是"
    )
    assert report.extra["flow_class"] == "F3"
    assert report.extra["predicted_compliant"] is True
    assert report.extra["degraded"] is False
    assert "退化分配" not in report.line


def test_flow_plan_report_marks_degraded_and_missing_prediction():
    report = flow_plan_report(("A", "B"), "F1", 8.0, 0, None, False, degraded=True)
    assert "规划路径 -" in report.line
    assert "预测达标 否" in report.line
    assert "退化分配" in report.line
    assert report.extra["planned_path"] == []


def test_dispatch_report_shows_old_and_new_path():
    report = dispatch_report(
        "TSV0001", ("UAV1", "UAV2"), ["L1", "L2c"], ["L1", "L2"],
        repaired=True, result="accepted",
    )
    assert report.line == (
        "下发 TSV0001 flow (UAV1,UAV2) | 旧路径 L1>L2c → 新路径 L1>L2 | 修复"
    )
    assert report.extra["old_path"] == ["L1", "L2c"]
    assert report.extra["new_path"] == ["L1", "L2"]
    assert report.extra["repaired"] is True
    assert report.extra["result"] == "accepted"


def test_dispatch_report_without_repair_flag():
    report = dispatch_report("BGV1", ("A", "B"), [], ["L1"], result="accepted")
    assert "修复" not in report.line
    assert "旧路径 -" in report.line


def test_verify_report_shows_prediction_observation_and_votes():
    report = verify_report(("UAV1", "UAV2"), True, False, 0, 3)
    assert report.line == (
        "校验 flow (UAV1,UAV2) | 预测 达标 | 实测 失配 | 票 0:3"
    )
    assert report.extra["mismatch"] is True
    assert report.extra["miss_votes"] == 3


def test_verify_report_marks_insufficient_samples():
    report = verify_report(("A", "B"), False, None, 0, 0)
    assert "实测 样本不足" in report.line
    assert report.extra["observed_compliant"] is None
    assert report.extra["mismatch"] is False


def test_all_reports_are_json_serializable():
    """extra 必须能被 JSONL 副本直接序列化。"""
    reports = [
        flow_state_report(("A", "B"), [{"id": "S", "kind": "test", "priority": 1}],
                          ["L1"], (1, 1)),
        flow_plan_report(("A", "B"), "F3", 2.0, 1, ["L1"], True),
        dispatch_report("S", ("A", "B"), ["L1"], ["L2"]),
        verify_report(("A", "B"), True, True, 2, 0),
    ]
    for report in reports:
        json.dumps(report.extra, ensure_ascii=False)
        json.dumps(report.line, ensure_ascii=False)
