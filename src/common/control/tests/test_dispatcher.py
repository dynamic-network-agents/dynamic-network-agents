"""下发批执行单测（`control/dispatcher.py`）：防抖 / 方向修正 / 中止 / 节流。"""
from common.algorithms.flow.models import FlowClass, FlowPlan
from common.control.dispatch_gate import DispatchBatch
from common.control.dispatcher import BatchDispatcher, oriented_path
from common.modeling.models import Requirement, Service


class FakeClient:
    """记录下发的 client；`reject=True` 时模拟仿真器拒绝。"""

    def __init__(self, reject: bool = False):
        self.reject = reject
        self.calls: list[tuple[str, list[str]]] = []

    def set_service_path(self, service_id, src, dst, segments, request_id=None):
        ids = [s["id"] for s in segments]
        self.calls.append((service_id, ids))
        if self.reject:
            return {"result": "rejected", "reason": "boom"}
        return {"result": "accepted"}


class FakeEvents:
    """事件源：每次 poll 返回预置的一批事件（用完即空）。"""

    def __init__(self, batches: list[list[dict]] | None = None):
        self.batches = list(batches or [])

    def poll_actionable(self):
        return self.batches.pop(0) if self.batches else []


def _svc(sid="TSV1", src="UAV1", dst="UAV2"):
    return Service(
        service_id=sid, src_node_id=src, dst_node_id=dst,
        priority=4, category="test",
        requirement=Requirement(
            delay_ms=100, jitter_ms=10, bandwidth_bps=1_000_000,
            ber=1e-5, packet_loss_rate=0.01,
        ),
    )


def _plan(key=("UAV1", "UAV2"), path=("L1", "L2", "L3"), src="UAV1", dst="UAV2"):
    svc = _svc(src=src, dst=dst)
    return FlowPlan(
        flow_key=key, services=[svc], requirement=svc.requirement,
        weight=16, flow_class=FlowClass.F3, candidates=[], path=list(path),
    )


def _batch(*plans):
    return DispatchBatch(
        entries=[(p.flow_key, p) for p in plans],
        changed=[p.flow_key for p in plans],
    )


def test_oriented_path_follows_service_direction():
    key = ("UAV1", "UAV2")
    assert oriented_path(["L1", "L2", "L3"], "UAV1", key) == ["L1", "L2", "L3"]
    assert oriented_path(["L1", "L2", "L3"], "UAV2", key) == ["L3", "L2", "L1"]


def test_dispatch_posts_and_returns_keys():
    client = FakeClient()
    dispatcher = BatchDispatcher(client, FakeEvents(), pace_s=0.0)
    applied, keys = dispatcher.dispatch(_batch(_plan()), graph=None)
    assert applied == 1
    assert keys == [("UAV1", "UAV2")]
    assert client.calls == [("TSV1", ["L1", "L2", "L3"])]


def test_dispatch_orients_reverse_service():
    client = FakeClient()
    dispatcher = BatchDispatcher(client, FakeEvents(), pace_s=0.0)
    dispatcher.dispatch(_batch(_plan(src="UAV2", dst="UAV1")), graph=None)
    assert client.calls == [("TSV1", ["L3", "L2", "L1"])]


def test_dispatch_skips_debounced_flow():
    client = FakeClient()
    clock = {"t": 100.0}
    dispatcher = BatchDispatcher(
        client, FakeEvents(), min_switch_interval_s=30.0, pace_s=0.0,
        clock=lambda: clock["t"],
    )
    dispatcher.dispatch(_batch(_plan()), graph=None)
    clock["t"] = 110.0                        # 距上次改路不足 30s
    applied, keys = dispatcher.dispatch(_batch(_plan()), graph=None)
    assert applied == 0
    assert keys == []
    assert len(client.calls) == 1


def test_dispatch_aborts_on_new_event_and_calls_on_abort():
    client = FakeClient()
    aborted = {"n": 0}
    events = FakeEvents([[{"type": "link_state_changed"}]])
    dispatcher = BatchDispatcher(
        client, events, pace_s=0.0, on_abort=lambda: aborted.__setitem__("n", aborted["n"] + 1),
    )
    applied, _ = dispatcher.dispatch(_batch(_plan(), _plan(("UAV3", "UAV4"))), graph=None)
    assert applied == 1                      # 第一条发出后才发现新事件 → 中止
    assert aborted["n"] == 1


def test_dispatch_stops_on_rejected_post_without_abort():
    """下发被拒 → 中止本批（不算「批内被新事件中止」，不触发 on_abort）。"""
    client = FakeClient(reject=True)
    aborted = {"n": 0}
    dispatcher = BatchDispatcher(
        client, FakeEvents(), pace_s=0.0,
        on_abort=lambda: aborted.__setitem__("n", aborted["n"] + 1),
    )
    applied, keys = dispatcher.dispatch(_batch(_plan()), graph=None)
    assert applied == 0
    assert keys == []
    assert aborted["n"] == 0                 # 下发失败 ≠ 批内被新事件中止
