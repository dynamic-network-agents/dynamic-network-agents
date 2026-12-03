"""对账追踪：running 业务集合的观测 + 安静窗口 + 未覆盖 flow 判定。

对应设计要点 1 的「对账触发（水平，方案 1）+ 安静窗口（方案 2）」
（见 `docs/baseline/传统基线选路方案.md` §5.6）：

- 每 `reconcile_interval_s` 轻量查一次 running 业务列表（**不拉详情**）；
- 集合变化 → 重置安静窗口计时；业务停止 → 其规划记录一并清除；
- 「running 但从未被规划过」的 flow（新业务、启动顺序导致漏规划、进程重启后的
  存量业务）+ 安静窗口到期 → 触发规划。

纯边沿触发对「算法先启动、业务后启动」以及「进程中途重启」是盲区——
本模块不依赖事件是否到达或是否被跳过。
"""
from __future__ import annotations

from common.modeling.flow import FlowKey
from common.perception.snapshot import SnapshotSource


class ReconcileTracker:
    """running 集合观测与「未覆盖 flow」判定（状态自持）。"""

    def __init__(
        self,
        snapshots: SnapshotSource,
        *,
        interval_s: float = 5.0,
        settle_s: float = 10.0,
    ):
        self._snapshots = snapshots
        self._interval_s = interval_s
        self._settle_s = settle_s
        self._running: dict[str, FlowKey] = {}   # running serviceId -> flow 键（上次观测）
        self._changed_at = 0.0                   # running 集合最近一次变化的时刻
        self._last_check = float("-inf")         # 上次对账查询的时刻
        self._planned: set[FlowKey] = set()      # 已被某次规划覆盖过的 flow

    def observe(self, now: float) -> None:
        """轻量查询 running 业务；集合变化则重置安静窗口并剔除已停止业务的规划记录。"""
        if now - self._last_check < self._interval_s:
            return
        self._last_check = now
        current = self._snapshots.running_flow_map()
        if current != self._running:
            self._running = current
            self._changed_at = now
            self._planned &= set(current.values())

    def mark_planned(self, flows) -> None:
        """登记「这些 flow 已被某次规划覆盖」。"""
        self._planned |= set(flows)

    def uncovered_flows(self) -> set[FlowKey]:
        """running 但尚未被规划过的 flow。"""
        return set(self._running.values()) - self._planned

    def due(self, now: float) -> bool:
        """有未覆盖 flow，且 running 集合已连续静止 `settle_s`。"""
        if not self.uncovered_flows():
            return False
        return now - self._changed_at >= self._settle_s
