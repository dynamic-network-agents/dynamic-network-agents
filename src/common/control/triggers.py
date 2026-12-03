"""触发标志与计时：事件合窗、心跳间隔、强制重开 epoch。

对应设计要点 1/5（见 `docs/baseline/传统基线选路方案.md` §5.6-§5.9）：

- **事件合窗**：可行动事件成簇到达时，等最后一个事件静默 `coalesce_s` 再规划，
  避免一条事件簇触发多次全量规划；
- **心跳**：静默期按 `heartbeat_interval_s` 探测一次实测违约——**按间隔探测**，
  不是「命中才探测」，所以到期即更新计时；
- **强制重开**：批内被新事件中止、校验失配需纠正时，请求强制开新 epoch。

本模块只管「标志与计时」，不做判定；判定在 `loop.py::_epoch_trigger`。
"""
from __future__ import annotations


class TriggerTracker:
    """可行动事件、心跳与强制重开 epoch 的标志/计时器。"""

    def __init__(self, *, coalesce_s: float = 3.0, heartbeat_interval_s: float = 60.0):
        self._coalesce_s = coalesce_s
        self._heartbeat_interval_s = heartbeat_interval_s
        self._last_actionable = 0.0      # 最后一次可行动事件的时刻
        self._pending_actionable = False  # 有待处理的可行动事件
        self._last_heartbeat = 0.0        # 上一次心跳探测的时刻
        self._force_epoch = False         # 强制重开 epoch 的请求

    # ------------------------------------------------------------------ 事件合窗
    def note_actionable(self, now: float) -> None:
        """记录一次可行动事件（重新开启合窗计时）。"""
        self._last_actionable = now
        self._pending_actionable = True

    @property
    def last_actionable(self) -> float:
        """最后一次可行动事件的时刻（合窗与对账的静默判据）。"""
        return self._last_actionable

    def event_ready(self, now: float) -> bool:
        """有待处理事件，且合窗静默时间已到。"""
        return (
            self._pending_actionable
            and now - self._last_actionable >= self._coalesce_s
        )

    def clear_pending(self) -> None:
        """清掉待处理事件标志（事件已被消费）。"""
        self._pending_actionable = False

    # ------------------------------------------------------------------ 心跳
    def heartbeat_due(self, now: float) -> bool:
        """心跳是否到期。

        **到期即更新计时**——心跳是「按间隔探测」，探测有没有命中违规都一样。
        """
        if now - self._last_heartbeat < self._heartbeat_interval_s:
            return False
        self._last_heartbeat = now
        return True

    # ------------------------------------------------------------------ 强制重开
    def request_epoch(self) -> None:
        """请求强制重开 epoch（批内被新事件中止 / 校验失配需纠正）。"""
        self._force_epoch = True

    @property
    def force_epoch(self) -> bool:
        """是否有强制重开请求。"""
        return self._force_epoch

    def consume_force(self) -> bool:
        """取出并清掉强制标志（返回是否有强制请求）。"""
        forced, self._force_epoch = self._force_epoch, False
        return forced
