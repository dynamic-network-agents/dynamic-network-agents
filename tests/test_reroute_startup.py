"""启动顺序无关的对账触发单测（方案 1 对账 + 方案 2 安静窗口）。

覆盖「算法先起、业务后起」「业务中途新增」「进程中途重启」「业务停止后重启」等情况，
断言的是**规划次数**（包装 `_run_epoch` 计数），不依赖具体下发内容。
"""
from common.control.config import (
    ConvergenceConfig,
    DispatchConfig,
    OrchestratorConfig,
    PerceptionConfig,
    StartupConfig,
)
from common.control.loop import Orchestrator
from test_reroute_loop import Clock, MockClient, _links, _service, _topology


def _topology3():
    topo = _topology()
    topo["nodes"].append({"nodeId": "UAV3", "nodeType": "uav", "ip": "10.1.1.3", "status": "online"})
    return topo


def _links3():
    links = _links()
    links.append({
        "linkId": "L4", "linkType": "microwave", "srcNodeId": "GND2", "dstNodeId": "UAV3",
        "status": "up",
        "params": {"delayMs": 1.0, "jitterMs": 0.5, "bandwidthBps": 10_000_000,
                   "ber": 1e-6, "packetLossRate": 0.0005},
    })
    return links


def _orch(client, clock):
    cfg = OrchestratorConfig(
        perception=PerceptionConfig(candidate_path_count=5),
        dispatch=DispatchConfig(min_switch_interval_s=0.0, batch_pace_s=0.0),
        convergence=ConvergenceConfig(
            event_coalesce_s=0.0, batch_settle_s=10.0, verify_window_count=2,
            verify_required_votes=2, corrective_round_limit=1, heartbeat_interval_s=60.0,
        ),
        startup=StartupConfig(running_settle_s=10.0, reconcile_interval_s=5.0),
    )
    orch = Orchestrator(client, cfg, clock=clock, sleep=lambda s: clock.tick(s))
    epochs: list[float] = []
    orig = orch._run_epoch

    def counted(corrective=False):
        epochs.append(clock())
        return orig(corrective)

    orch._run_epoch = counted
    return orch, epochs


def _run_for(orch, clock, seconds):
    for _ in range(int(seconds)):
        orch.step()
        clock.tick(1.0)


def test_no_epoch_while_no_service_is_running():
    """业务尚未 running（算法先于业务启动）：不规划、不判收敛，持续等待。"""
    clock = Clock()
    client = MockClient(_topology(), _links(), {}, install_default_paths=False)
    orch, epochs = _orch(client, clock)
    _run_for(orch, clock, 120)
    assert epochs == []
    assert client.applied == []


def test_business_started_later_is_planned_after_quiet_window():
    """业务后启动：running 集合静止 `running_settle_s` 后，才第一次规划。"""
    clock = Clock()
    services: dict = {}
    client = MockClient(_topology(), _links(), services, install_default_paths=False)
    orch, epochs = _orch(client, clock)
    _run_for(orch, clock, 30)
    t_start = clock()
    services["TSV0001"] = _service("TSV0001")
    _run_for(orch, clock, 60)
    assert epochs, "业务 running 且静止后应当规划"
    assert epochs[0] >= t_start + 10.0
    assert client.applied, "首轮规划应下发到没有路径的业务"


def test_quiet_window_restarts_on_service_churn():
    """安静窗口内又有业务变化 → 计时重置，不在第一批变化后立即规划。"""
    clock = Clock()
    services: dict = {}
    client = MockClient(_topology(), _links(), services, install_default_paths=False)
    orch, epochs = _orch(client, clock)
    services["TSV0001"] = _service("TSV0001")
    _run_for(orch, clock, 6)
    services["TSV0002"] = _service("TSV0002", pri=5)
    t_churn = clock()
    _run_for(orch, clock, 60)
    assert epochs
    assert epochs[0] >= t_churn + 10.0


def test_new_flow_after_first_epoch_is_planned_by_reconcile():
    """首轮之后新增一条 flow（不同端点对）→ 对账发现未覆盖，再规划一次。"""
    clock = Clock()
    services = {"TSV0001": _service("TSV0001")}
    client = MockClient(_topology3(), _links3(), services, install_default_paths=False)
    orch, epochs = _orch(client, clock)
    _run_for(orch, clock, 30)
    assert len(epochs) == 1
    services["TSV0002"] = _service("TSV0002", src="UAV1", dst="UAV3")
    _run_for(orch, clock, 60)
    assert len(epochs) == 2


def test_same_flow_new_service_does_not_replan():
    """同一 flow（同一对端点）新增业务：flow 已被覆盖，不额外规划。"""
    clock = Clock()
    services = {"TSV0001": _service("TSV0001")}
    client = MockClient(_topology(), _links(), services, install_default_paths=False)
    orch, epochs = _orch(client, clock)
    _run_for(orch, clock, 30)
    assert len(epochs) == 1
    services["TSV0002"] = _service("TSV0002", src="UAV2", dst="UAV1", pri=5)
    _run_for(orch, clock, 60)
    assert len(epochs) == 1


def test_restarted_process_replans_existing_running_services():
    """进程中途重启：启动前已经 running 的业务，新进程同样会被对账规划到。"""
    clock = Clock()
    services = {"TSV0001": _service("TSV0001")}
    client = MockClient(_topology(), _links(), services, install_default_paths=True)
    orch, epochs = _orch(client, clock)
    _run_for(orch, clock, 30)
    assert len(epochs) == 1


def test_stopped_then_restarted_flow_is_replanned():
    """业务停止后重新 running：规划记录已随停止清除，重启后再次规划。"""
    clock = Clock()
    services = {"TSV0001": _service("TSV0001")}
    client = MockClient(_topology(), _links(), services, install_default_paths=False)
    orch, epochs = _orch(client, clock)
    _run_for(orch, clock, 30)
    assert len(epochs) == 1
    stopped = services.pop("TSV0001")
    _run_for(orch, clock, 20)
    services["TSV0001"] = stopped
    _run_for(orch, clock, 60)
    assert len(epochs) == 2
