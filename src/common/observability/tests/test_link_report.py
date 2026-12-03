"""链路占用报告单测（`common/observability/link_report.py`）。"""
import json

from common.observability.link_report import link_load_report, link_load_summary


def test_link_load_report_shows_bandwidth_and_both_directions():
    report = link_load_report(
        "L00017", "microwave", "UAV0001", "GND001", 29_000_000,
        31_470_000, 41_450_000, flow_count=6,
    )
    assert report.line == (
        "链路 L00017 [microwave] UAV0001↔GND001 | 带宽 29.000Mbps | "
        "占用 UAV0001→GND001 31.470Mbps(108.5%) / "
        "GND001→UAV0001 41.450Mbps(142.9%) | flow 6 | 超容"
    )
    assert report.extra["link_id"] == "L00017"
    assert report.extra["bandwidth_bps"] == 29_000_000
    assert report.extra["load_ab_bps"] == 31_470_000
    assert report.extra["util_ba"] > 1.4
    assert report.extra["over_capacity"] is True


def test_link_load_report_marks_high_utilization():
    report = link_load_report(
        "L1", "5g", "GND1", "GND2", 10_000_000, 8_500_000, 0, flow_count=2,
    )
    assert "高占用" in report.line
    assert "超容" not in report.line
    assert report.extra["over_capacity"] is False


def test_link_load_report_handles_zero_bandwidth():
    report = link_load_report("L1", "vhf", "UAV1", "GND1", 0, 0, 0, flow_count=0)
    assert "带宽 0.000Mbps" in report.line
    assert report.extra["util_ab"] == 0.0
    assert report.extra["over_capacity"] is False


def test_link_load_summary_lists_over_capacity_details():
    summary = link_load_summary(
        30, 21,
        [{"link_id": "L00017", "direction": "GND001→UAV0001", "util": 1.429}],
        1.429, "L00017 GND001→UAV0001",
    )
    assert summary.line == (
        "链路占用汇总：链路 30 条，已占用 21 条，超容 1 条，最高利用率 142.9%"
        "（L00017 GND001→UAV0001）| 超容明细 L00017(GND001→UAV0001,142.9%)"
    )
    assert summary.extra["over_capacity_count"] == 1
    assert summary.extra["max_utilization_link"] == "L00017 GND001→UAV0001"


def test_link_load_summary_without_over_capacity():
    summary = link_load_summary(30, 21, [], 0.42, "L00005 GND1→GND2")
    assert "超容 0 条" in summary.line
    assert "超容明细 无" in summary.line


def test_link_reports_are_json_serializable():
    reports = [
        link_load_report("L1", "5g", "A", "B", 1_000_000, 1, 2, flow_count=1),
        link_load_summary(1, 1, [], 0.5, "L1 A→B"),
    ]
    for report in reports:
        json.dumps(report.extra, ensure_ascii=False)
        json.dumps(report.line, ensure_ascii=False)
