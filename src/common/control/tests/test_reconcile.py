"""对账追踪单测（`control/reconcile.py`）：未覆盖 flow 判定 + 安静窗口。"""
from common.control.reconcile import ReconcileTracker


class FakeSnapshots:
    """最小快照源：只提供 `running_flow_map`（轻量对账用）。"""

    def __init__(self, running: dict[str, tuple[str, str]] | None = None):
        self.running = running or {}

    def running_flow_map(self) -> dict[str, tuple[str, str]]:
        return dict(self.running)


def test_running_but_unplanned_flow_is_uncovered():
    tracker = ReconcileTracker(
        FakeSnapshots({"TSV1": ("UAV1", "UAV2")}), interval_s=0.0, settle_s=10.0,
    )
    tracker.observe(100.0)
    assert tracker.uncovered_flows() == {("UAV1", "UAV2")}


def test_due_requires_settle_window():
    tracker = ReconcileTracker(
        FakeSnapshots({"TSV1": ("UAV1", "UAV2")}), interval_s=0.0, settle_s=10.0,
    )
    tracker.observe(100.0)
    assert tracker.due(105.0) is False         # 集合刚变 → 安静窗口未满
    assert tracker.due(110.0) is True          # 静止满 10s → 可以规划


def test_mark_planned_covers_the_flow():
    tracker = ReconcileTracker(
        FakeSnapshots({"TSV1": ("UAV1", "UAV2")}), interval_s=0.0, settle_s=10.0,
    )
    tracker.observe(100.0)
    tracker.mark_planned([("UAV1", "UAV2")])
    assert tracker.uncovered_flows() == set()
    assert tracker.due(200.0) is False


def test_stopped_service_prunes_planned_record():
    """业务停止 → 其规划记录一并清除（下次重启该业务仍算「未规划」）。"""
    snaps = FakeSnapshots({"TSV1": ("UAV1", "UAV2")})
    tracker = ReconcileTracker(snaps, interval_s=0.0, settle_s=0.0)
    tracker.observe(100.0)
    tracker.mark_planned([("UAV1", "UAV2")])
    assert tracker.uncovered_flows() == set()

    snaps.running = {}                        # 业务停止
    tracker.observe(101.0)
    snaps.running = {"TSV1": ("UAV1", "UAV2")}  # 业务重启
    tracker.observe(102.0)
    assert tracker.uncovered_flows() == {("UAV1", "UAV2")}


def test_observe_respects_interval():
    calls = {"n": 0}

    class Counting(FakeSnapshots):
        def running_flow_map(self):
            calls["n"] += 1
            return super().running_flow_map()

    tracker = ReconcileTracker(Counting(), interval_s=5.0, settle_s=0.0)
    tracker.observe(100.0)
    tracker.observe(102.0)                    # 未到对账间隔 → 不查
    assert calls["n"] == 1
    tracker.observe(106.0)
    assert calls["n"] == 2
