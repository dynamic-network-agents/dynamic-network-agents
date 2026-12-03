"""触发标志与计时单测（`control/triggers.py`）。"""
from common.control.triggers import TriggerTracker


def test_event_coalesce_window():
    t = TriggerTracker(coalesce_s=3.0)
    assert not t.event_ready(100.0)          # 没有待处理事件
    t.note_actionable(100.0)
    assert t.event_ready(100.0) is False      # 刚有事件，还没静默够
    assert t.event_ready(103.0) is True       # 静默满 3s → 可以规划
    assert t.last_actionable == 100.0


def test_new_event_restarts_coalesce_window():
    t = TriggerTracker(coalesce_s=3.0)
    t.note_actionable(100.0)
    t.note_actionable(101.0)                  # 事件成簇 → 重新计时
    assert t.event_ready(103.0) is False
    assert t.event_ready(104.0) is True


def test_clear_pending_consumes_event():
    t = TriggerTracker(coalesce_s=0.0)
    t.note_actionable(100.0)
    assert t.event_ready(100.0) is True
    t.clear_pending()
    assert t.event_ready(100.0) is False


def test_heartbeat_updates_timer_even_without_probe_hit():
    """心跳是「按间隔探测」：到期即更新计时，与是否命中违规无关。"""
    t = TriggerTracker(heartbeat_interval_s=60.0)
    assert t.heartbeat_due(10.0) is False
    assert t.heartbeat_due(70.0) is True      # 到期 → 计时更新
    assert t.heartbeat_due(100.0) is False    # 距上次探测不足 60s → 不再探测
    assert t.heartbeat_due(131.0) is True


def test_force_request_is_consumed_once():
    t = TriggerTracker()
    assert t.force_epoch is False
    t.request_epoch()
    assert t.force_epoch is True
    assert t.consume_force() is True
    assert t.force_epoch is False
    assert t.consume_force() is False
