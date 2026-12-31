from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal, cast
from uuid import UUID

import pytest
from pydantic import JsonValue

import cmo_agent_bridge.mcp_runtime as runtime_module
from cmo_agent_bridge import __version__
from cmo_agent_bridge.application.models import InvocationOutcome
from cmo_agent_bridge.application.queue_models import (
    ActiveQueueQuarantineBarrier,
    QueueQuarantineResolution,
    QueuedOperationList,
    QueuedOperationStatus,
)
from cmo_agent_bridge.application.service import BridgeApplication
from cmo_agent_bridge.bootstrap import ApplicationRuntime
from cmo_agent_bridge.config import BridgeConfig
from cmo_agent_bridge.errors import BridgeError, ErrorCode
from cmo_agent_bridge.operations.kinds import OperationClass
from cmo_agent_bridge.mcp_runtime import (
    McpRuntimeManager,
    McpSimulationPulseResult,
    McpTimeSetResult,
    McpTimeState,
)
from cmo_agent_bridge.mcp_server import McpApplicationPort, create_mcp_server
from cmo_agent_bridge.runtime_bundle import create_runtime_snapshot
from cmo_agent_bridge.state.models import HostRequestState
from cmo_agent_bridge.state.operation_queue import OperationQueueState
from cmo_agent_bridge.state.session_store import SessionRecord, SessionStore
from cmo_agent_bridge.state.sqlite import StateDatabase
from cmo_agent_bridge.transports.file_bridge.paths import FileBridgePaths
from cmo_agent_bridge.transports.file_bridge.process_guard import ProcessInfo
from cmo_agent_bridge.ui_time import (
    DialogAcknowledgement,
    SimulationRunState,
    TimeRate,
    UiDialog,
    UiTimeState,
)


_REQUEST_A = UUID("00000000-0000-4000-8000-000000000101")
_REQUEST_B = UUID("00000000-0000-4000-8000-000000000102")
_BOUND_LINEAGE = UUID("33333333-3333-4333-8333-333333333333")
_ACCEPTED_LINEAGE = UUID("11111111-1111-4111-8111-111111111111")
_SESSION_ACTIVATION = UUID("22222222-2222-4222-8222-222222222222")


def _ui_state(state: SimulationRunState, rate: TimeRate) -> UiTimeState:
    return UiTimeState(
        process=ProcessInfo(
            pid=4321,
            create_time=1234.5,
            executable=Path("C:/CMO/Command.exe"),
        ),
        state=state,
        rate=rate,
        window_handle=9876,
        window_title="Test Scenario - Command: Modern Operations",
    )


class _FakeUiTimeController:
    def __init__(
        self,
        state: UiTimeState,
        *,
        pause_error: BridgeError | None = None,
        pause_result: UiTimeState | None = None,
        play_error: BridgeError | None = None,
        play_failure_state: UiTimeState | None = None,
        get_state_error: BridgeError | None = None,
        set_rate_error: BridgeError | None = None,
    ) -> None:
        self.state = state
        self.pause_error = pause_error
        self.pause_result = pause_result
        self.play_error = play_error
        self.play_failure_state = play_failure_state
        self.get_state_error = get_state_error
        self.set_rate_error = set_rate_error
        self.calls: list[tuple[str, TimeRate | None]] = []
        self.played = asyncio.Event()

    async def acknowledge_dialog(self, dialog_id: str) -> DialogAcknowledgement:
        dialog = self.state.dialog
        self.calls.append(("acknowledge", None))
        if dialog is None or dialog.id != dialog_id or not dialog.allowed_action:
            raise BridgeError(ErrorCode.STATE_CONFLICT, "dialog changed")
        self.state = _ui_state(self.state.state, self.state.rate)
        return DialogAcknowledgement(closed=True, dialog=dialog)

    async def get_state(self) -> UiTimeState:
        self.calls.append(("get_state", None))
        if self.get_state_error is not None:
            raise self.get_state_error
        return self.state

    async def pause(self) -> UiTimeState:
        self.calls.append(("pause", None))
        if self.pause_error is not None:
            raise self.pause_error
        self.state = self.pause_result or _ui_state(SimulationRunState.PAUSED, self.state.rate)
        return self.state

    async def resume(self, rate: TimeRate | None = None) -> UiTimeState:
        self.calls.append(("resume", rate))
        self.state = _ui_state(SimulationRunState.RUNNING, rate or self.state.rate)
        return self.state

    async def set_rate(self, rate: TimeRate) -> UiTimeState:
        self.calls.append(("set_rate", rate))
        if self.set_rate_error is not None:
            raise self.set_rate_error
        self.state = _ui_state(self.state.state, rate)
        return self.state

    async def play_1x(self) -> UiTimeState:
        self.calls.append(("play_1x", None))
        if self.play_error is not None:
            if self.play_failure_state is not None:
                self.state = self.play_failure_state
            raise self.play_error
        self.state = _ui_state(SimulationRunState.RUNNING, TimeRate.X1)
        self.played.set()
        return self.state


def _queued_status(
    request_id: UUID,
    state: OperationQueueState,
    *,
    sequence: int,
    quarantine_state: Literal["unresolved", "resolved"] | None = None,
    barrier_active: bool = False,
) -> QueuedOperationStatus:
    terminal = state in {
        OperationQueueState.COMPLETED,
        OperationQueueState.REJECTED,
        OperationQueueState.QUARANTINED,
        OperationQueueState.CANCELLED,
    }
    return QueuedOperationStatus(
        request_id=request_id,
        operation="mission.create",
        sequence=sequence,
        state=state,
        submitted_at_ms=10,
        started_at_ms=(20 if state is OperationQueueState.ACTIVE else None),
        completed_at_ms=(30 if terminal else None),
        result=({"accepted": True} if state is OperationQueueState.COMPLETED else None),
        quarantine_resolution=(
            None
            if quarantine_state is None
            else QueueQuarantineResolution(
                state=quarantine_state,
                disposition=("not_applied" if quarantine_state == "resolved" else None),
                resolved_at_ms=(40 if quarantine_state == "resolved" else None),
                barrier_active=barrier_active,
            )
        ),
    )


class _FakeQueueService:
    def __init__(
        self,
        sequences: Mapping[UUID, tuple[QueuedOperationStatus, ...]] | None = None,
    ) -> None:
        self._sequences = dict(sequences or {})
        self._indices = {request_id: 0 for request_id in self._sequences}
        self._current = {
            request_id: statuses[0] for request_id, statuses in self._sequences.items()
        }
        self.get_calls: list[UUID] = []
        self.list_calls = 0
        self.nonterminal_list_calls = 0
        self.wait_calls = 0
        self.barrier_calls = 0

    def get(self, *, request_id: UUID) -> QueuedOperationStatus:
        self.get_calls.append(request_id)
        statuses = self._sequences[request_id]
        index = min(self._indices[request_id], len(statuses) - 1)
        status = statuses[index]
        self._current[request_id] = status
        self._indices[request_id] += 1
        return status

    def list(self, *, limit: int | None = None) -> QueuedOperationList:
        self.list_calls += 1
        items = tuple(self._current.values())
        return QueuedOperationList(items=items if limit is None else items[:limit])

    def list_nonterminal(self) -> QueuedOperationList:
        self.nonterminal_list_calls += 1
        items = tuple(
            status
            for status in self._current.values()
            if status.state in {OperationQueueState.QUEUED, OperationQueueState.ACTIVE}
        )
        return QueuedOperationList(items=items)

    def active_quarantine_barriers(self) -> tuple[ActiveQueueQuarantineBarrier, ...]:
        self.barrier_calls += 1
        return tuple(
            ActiveQueueQuarantineBarrier(
                request_id=status.request_id,
                operation=status.operation,
                operation_class=OperationClass.MUTATION,
                host_request_state=HostRequestState.QUARANTINED,
                queue_state=OperationQueueState.QUARANTINED,
                source="queue_backed",
                sequence=status.sequence,
            )
            for status in sorted(self._current.values(), key=lambda item: item.sequence)
            if status.state is OperationQueueState.QUARANTINED
            and status.quarantine_resolution is not None
            and status.quarantine_resolution.state == "unresolved"
            and status.quarantine_resolution.barrier_active
        )

    async def wait(self, *, request_id: UUID, timeout_seconds: float) -> None:
        del request_id, timeout_seconds
        self.wait_calls += 1
        raise AssertionError("simulation pulse must poll the local queue instead of queue_wait")


class _FakeQueueWorker:
    def __init__(self) -> None:
        self.start_count = 0
        self.wake_count = 0
        self.stop_count = 0

    def start(self) -> None:
        self.start_count += 1

    def wake(self) -> None:
        self.wake_count += 1

    async def stop(self) -> None:
        self.stop_count += 1


def _bridge_status_payload() -> dict[str, JsonValue]:
    asset_sha256 = "b" * 64
    runtime_version_tag = __version__.replace(".", "_").replace("-", "_")
    return {
        "protocol": "cmo-agent-bridge/1",
        "runtime_version": __version__,
        "runtime_tag": f"{runtime_version_tag}-{asset_sha256}",
        "runtime_asset_sha256": asset_sha256,
        "release_id": "c" * 64,
        "build": 1868,
        "manifest_sha256": "a" * 64,
        "lineage_id": "11111111-1111-4111-8111-111111111111",
        "activation_id": "22222222-2222-4222-8222-222222222222",
        "installed_event_names": ["CMOAgentBridge: Poll"],
        "installed_action_names": ["CMOAgentBridge: Poll"],
        "installed_trigger_names": ["CMOAgentBridge: Timer"],
        "pending_request_id": None,
        "quarantined": False,
        "paused_capability": True,
        "poll_interval_seconds": 1,
        "safe_payload_bytes": 65_536,
        "verified_ledger_entries": 32,
        "effective_ledger_capacity": 32,
    }


class _FakeBridgeApplication:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, JsonValue], str | None]] = []

    async def execute(
        self,
        operation: str,
        arguments: Mapping[str, JsonValue],
        *,
        confirmation_token: str | None = None,
    ) -> InvocationOutcome:
        self.calls.append((operation, dict(arguments), confirmation_token))
        return InvocationOutcome(
            protocol="cmo-agent-bridge/1",
            request_id=None,
            ok=True,
            result=_bridge_status_payload(),
            error=None,
        )


class _BlockingBridgeApplication(_FakeBridgeApplication):
    def __init__(self) -> None:
        super().__init__()
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def execute(
        self,
        operation: str,
        arguments: Mapping[str, JsonValue],
        *,
        confirmation_token: str | None = None,
    ) -> InvocationOutcome:
        self.started.set()
        await self.release.wait()
        return await super().execute(
            operation,
            arguments,
            confirmation_token=confirmation_token,
        )


class _FakeHostQuarantine:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str | None]] = []
        self.preview_result = cast(Any, object())
        self.confirm_result = cast(Any, object())

    async def preview(self, disposition: str) -> Any:
        self.calls.append(("preview", disposition, None))
        return self.preview_result

    async def confirm(self, disposition: str, token: str) -> Any:
        self.calls.append(("confirm", disposition, token))
        return self.confirm_result


class _ScenarioBridgeApplication:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, JsonValue], str | None]] = []

    async def execute(
        self,
        operation: str,
        arguments: Mapping[str, JsonValue],
        *,
        confirmation_token: str | None = None,
    ) -> InvocationOutcome:
        self.calls.append((operation, dict(arguments), confirmation_token))
        result: dict[str, JsonValue] = {
            "guid": "SCENARIO-1",
            "title": "Test Scenario",
            "file_name": "test.scen",
            "file_name_path": "Scenarios\\Test",
            "current_time": "2026/7/18 12:00:00",
            "current_time_seconds": 1.0,
            "start_time": "2026/7/18 11:00:00",
            "start_time_seconds": 0.0,
            "duration": "01:00:00",
            "duration_seconds": 3600.0,
            "complexity": 1,
            "difficulty": 1,
            "setting": "Test",
            "database": "DB3000",
            "save_version": "1868",
            "started": True,
            "player_side_guid": "SIDE-BLUE",
            "time_compression": 15.0,
            "campaign_score": 0,
        }
        return InvocationOutcome(
            protocol="cmo-agent-bridge/1",
            request_id=None,
            ok=True,
            result=result,
            error=None,
        )


def _manager(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    controller: _FakeUiTimeController,
    queue_service: _FakeQueueService | None = None,
    application: _FakeBridgeApplication | None = None,
    host_quarantine: _FakeHostQuarantine | None = None,
) -> tuple[McpRuntimeManager, _FakeQueueService, _FakeBridgeApplication]:
    game_root = tmp_path / "CMO"
    game_root.mkdir()
    command_exe = game_root / "Command.exe"
    command_exe.write_bytes(b"test")
    lua_root = game_root / "Lua" / "CMOAgentBridge"
    lua_root.mkdir(parents=True)
    import_export = game_root / "ImportExport"
    import_export.mkdir()
    state_root = tmp_path / "state"
    state_root.mkdir()
    paths = FileBridgePaths(
        game_root=game_root,
        root_key="d" * 64,
        command_exe=command_exe,
        lua_root=lua_root,
        inbox=lua_root / "inbox" / "request.lua",
        import_export=import_export,
        lock_file=state_root / "bridge.lock",
        pending_file=state_root / "pending.json",
        sqlite_file=state_root / "state.sqlite3",
    )
    queue = queue_service or _FakeQueueService()
    bridge_application = application or _FakeBridgeApplication()
    runtime = ApplicationRuntime(
        application=cast(BridgeApplication, bridge_application),
        host_quarantine=cast(Any, host_quarantine),
        queue_service=cast(Any, queue),
        queue_worker=cast(Any, _FakeQueueWorker()),
        config=BridgeConfig(game_root=game_root, request_timeout_seconds=1.0),
        paths=paths,
        runtime_snapshot=create_runtime_snapshot(),
    )

    def fake_build(**_kwargs: object) -> ApplicationRuntime:
        return runtime

    monkeypatch.setattr(runtime_module, "build_application_runtime", fake_build)
    manager = McpRuntimeManager(
        game_root=game_root,
        local_app_data=tmp_path,
        ui_time_controller=controller,
    )
    return manager, queue, bridge_application


def _session_store(tmp_path: Path) -> SessionStore:
    database = StateDatabase(tmp_path / "state" / "state.sqlite3")
    database.initialize()
    return SessionStore(database)


def _store_session(
    tmp_path: Path,
    process: ProcessInfo,
    *,
    lineage_id: UUID = _BOUND_LINEAGE,
) -> None:
    _session_store(tmp_path).replace(
        SessionRecord(
            root_key="d" * 64,
            scenario_lineage_id=lineage_id,
            activation_id=_SESSION_ACTIVATION,
            build_number=1868,
            runtime_snapshot=create_runtime_snapshot(),
            process_pid=process.pid,
            process_create_time=process.create_time,
            validated_at_ms=1,
        )
    )


@pytest.mark.parametrize(
    ("operation", "arguments"),
    [
        ("bridge.status", {}),
        ("scenario.get", {}),
        ("unit.list", {"side_guid": "SIDE-BLUE"}),
    ],
)
@pytest.mark.asyncio
async def test_paused_cmo_backed_execute_fails_before_publish_or_retry(
    operation: str,
    arguments: dict[str, JsonValue],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.PAUSED, TimeRate.X15))
    manager, _queue, application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
    )

    outcome = await manager.execute(operation, arguments)

    assert outcome.ok is False
    assert outcome.error is not None
    assert outcome.error["code"] == ErrorCode.SCENARIO_NOT_ADVANCING.value
    assert outcome.error["details"] == {
        "operation": operation,
        "observed_state": "paused",
        "rate_code": TimeRate.X15.value,
        "requires_lua_poll": True,
        "retry_suppressed": True,
        "next_tool": "cmo_time_get_state",
        "next_step": (
            "Do not retry while CMO is paused. If fresh state is required, preserve "
            "the current rate, open an explicit 1x read window with cmo_time_set, "
            "complete the planned read batch, and restore pause in cleanup."
        ),
    }
    assert application.calls == []
    assert controller.calls == [("get_state", None)]


@pytest.mark.asyncio
async def test_paused_scenario_context_get_fails_before_its_direct_live_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.PAUSED, TimeRate.X15))
    manager, _queue, application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
    )

    with pytest.raises(BridgeError) as caught:
        await manager.scenario_context_get()

    assert caught.value.code is ErrorCode.SCENARIO_NOT_ADVANCING
    assert caught.value.details is not None
    assert caught.value.details["operation"] == "scenario.get"
    assert caught.value.details["retry_suppressed"] is True
    assert application.calls == []
    assert controller.calls == [("get_state", None)]


@pytest.mark.asyncio
async def test_running_cmo_backed_execute_reaches_bridge_application(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.RUNNING, TimeRate.X15))
    manager, _queue, application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
    )

    outcome = await manager.execute("bridge.status", {})

    assert outcome.ok is True
    assert application.calls == [("bridge.status", {}, None)]
    assert controller.calls == [("get_state", None)]


@pytest.mark.asyncio
async def test_dialog_blocks_pulse_and_resume_and_can_be_closed_without_polling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dialog = UiDialog(
        id="b" * 64,
        type="message",
        title="1 new messages of type: Unit Lost",
        text="Aircraft lost",
        message_count=1,
        allowed_action="close",
    )
    controller = _FakeUiTimeController(
        replace(_ui_state(SimulationRunState.PAUSED, TimeRate.X15), dialog=dialog)
    )
    manager, queue, application = _manager(tmp_path, monkeypatch, controller=controller)
    assert (await manager.time_get_state()).dialog == dialog
    outcome = await manager.execute("unit.combat_status.get", {})
    assert outcome.error
    details = cast(dict[str, JsonValue], outcome.error["details"])
    assert details["dialog"] == dialog.model_dump(mode="json")
    assert details["next_tool"] == "cmo_dialog_acknowledge"
    with pytest.raises(BridgeError, match="pending dialog"):
        await manager.time_set(state="running")
    with pytest.raises(BridgeError, match="pending dialog"):
        await manager.simulation_pulse(handshake=True)
    assert all(action == "get_state" for action, _ in controller.calls)
    with pytest.raises(BridgeError, match="dialog changed"):
        await manager.dialog_acknowledge("a" * 64)
    closed = await manager.dialog_acknowledge("b" * 64)
    assert closed.closed and closed.dialog == dialog
    assert controller.state == _ui_state(SimulationRunState.PAUSED, TimeRate.X15)
    assert not application.calls and not queue.wait_calls


@pytest.mark.asyncio
async def test_known_modal_exposes_dialog_but_not_an_invented_rate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dialog = UiDialog(
        id="d" * 64,
        type="scenario_end",
        title="Scenario End",
        text="Completed",
        message_count=1,
        allowed_action="ok",
    )
    controller = _FakeUiTimeController(
        _ui_state(SimulationRunState.RUNNING, TimeRate.X15),
        get_state_error=BridgeError(
            ErrorCode.STATE_CONFLICT,
            "Modal",
            {
                "helper_code": "MODAL_WINDOW",
                "dialog": dialog.model_dump(mode="json"),
                "pid": 42,
                "window_handle": 43,
                "window_title": "Sea of Fire",
                "process_start_time_unix_ms": 1234,
            },
        ),
    )
    manager, _, application = _manager(tmp_path, monkeypatch, controller=controller)
    result = await manager.time_get_state()
    assert result.state == "blocked" and result.rate_code is None and result.multiplier is None
    assert result.dialog == dialog and result.process_create_time == 1.234
    assert not application.calls


@pytest.mark.asyncio
async def test_modal_window_blocks_lua_exchange_before_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller = _FakeUiTimeController(
        _ui_state(SimulationRunState.RUNNING, TimeRate.X15),
        get_state_error=BridgeError(
            ErrorCode.STATE_CONFLICT,
            "CMO UI time control failed: the main window is blocked",
            {"helper_code": "MODAL_WINDOW", "window_title": "Scenario message"},
        ),
    )
    manager, _queue, application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
    )

    outcome = await manager.execute("bridge.status", {})

    assert outcome.ok is False
    assert outcome.error is not None
    assert outcome.error["code"] == ErrorCode.SCENARIO_NOT_ADVANCING.value
    details = cast(dict[str, JsonValue], outcome.error["details"])
    assert details["operation"] == "bridge.status"
    assert details["helper_code"] == "MODAL_WINDOW"
    assert details["retry_suppressed"] is True
    assert details["next_tool"] == "cmo_message_log_read"
    assert application.calls == []
    assert controller.calls == [("get_state", None)]


@pytest.mark.asyncio
@pytest.mark.parametrize("op", ["observation.get", "unit.combat_status.get", "scenario.get"])
async def test_stalled_read_rechecks_modal_without_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    op: str,
) -> None:
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.RUNNING, TimeRate.X15))
    application = _BlockingBridgeApplication()
    manager, _, _ = _manager(tmp_path, monkeypatch, controller=controller, application=application)
    monkeypatch.setattr("cmo_agent_bridge.mcp_runtime._OBSERVATION_RECHECK_SECONDS", 0.03)
    reading = asyncio.create_task(manager.execute(op, {}))
    await asyncio.wait_for(application.started.wait(), timeout=2)
    controller.get_state_error = BridgeError(
        ErrorCode.STATE_CONFLICT, "popup", {"helper_code": "MODAL_WINDOW"}
    )
    response = await asyncio.wait_for(reading, timeout=2)
    assert not response.ok and response.error is not None
    assert response.error["code"] == ErrorCode.SCENARIO_NOT_ADVANCING.value
    assert (
        cast(dict[str, JsonValue], response.error["details"])["observed_state"] == "unknown_modal"
    )
    assert controller.calls == [("get_state", None), ("get_state", None)]
    assert not application.calls


@pytest.mark.asyncio
async def test_read_notices_manual_pause_after_first_probe_and_releases_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.RUNNING, TimeRate.X15))
    application = _BlockingBridgeApplication()
    manager, _, _ = _manager(tmp_path, monkeypatch, controller=controller, application=application)
    monkeypatch.setattr(runtime_module, "_OBSERVATION_RECHECK_SECONDS", 0.01)
    async with asyncio.timeout(2):
        reading = asyncio.create_task(manager.execute("unit.combat_status.get", {}))
        await application.started.wait()
        while len(controller.calls) < 2:
            await asyncio.sleep(0.001)
        controller.state = _ui_state(SimulationRunState.PAUSED, TimeRate.X15)
        outcome = await reading
        assert outcome.error is not None
        details = cast(dict[str, JsonValue], outcome.error["details"])
        assert details["observed_state"] == "paused"
        assert details["phase"] == "awaiting_read"
        assert details["operation"] == "unit.combat_status.get"
        assert details["retry_suppressed"]
        assert not application.calls
        assert (await manager.time_get_state()).state is SimulationRunState.PAUSED
        controller.state = _ui_state(SimulationRunState.RUNNING, TimeRate.X15)
        application.release.set()
        assert (await manager.execute("scenario.get", {})).ok
        assert application.calls == [("scenario.get", {}, None)]


@pytest.mark.asyncio
async def test_completed_read_wins_and_cleans_up_an_inflight_ui_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    probing, cancelled = asyncio.Event(), asyncio.Event()

    class SlowProbe(_FakeUiTimeController):
        async def get_state(self) -> UiTimeState:
            if self.calls:
                probing.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()
            return await super().get_state()

    controller = SlowProbe(_ui_state(SimulationRunState.RUNNING, TimeRate.X1))
    application = _BlockingBridgeApplication()
    manager, _, _ = _manager(tmp_path, monkeypatch, controller=controller, application=application)
    monkeypatch.setattr(runtime_module, "_OBSERVATION_RECHECK_SECONDS", 0.01)
    async with asyncio.timeout(2):
        reading = asyncio.create_task(manager.execute("scenario.get", {}))
        await probing.wait()
        application.release.set()
        assert (await reading).ok
    assert cancelled.is_set() and application.calls == [("scenario.get", {}, None)]


@pytest.mark.asyncio
async def test_completed_read_stops_monitor_even_if_probe_consumes_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    probing = asyncio.Event()

    class RacingProbe(_FakeUiTimeController):
        checks = 0

        async def get_state(self) -> UiTimeState:
            self.checks += 1
            if self.checks == 2:
                probing.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError as exc:
                    # An advisory helper error can replace cancellation at process exit.
                    raise BridgeError(ErrorCode.STATE_CONFLICT, "helper exited") from exc
            if self.checks > 2:
                raise AssertionError("probe restarted after the result was available")
            return await super().get_state()

    controller = RacingProbe(_ui_state(SimulationRunState.RUNNING, TimeRate.X1))
    application = _BlockingBridgeApplication()
    manager, _, _ = _manager(tmp_path, monkeypatch, controller=controller, application=application)
    monkeypatch.setattr(runtime_module, "_OBSERVATION_RECHECK_SECONDS", 0.01)
    async with asyncio.timeout(2):
        reading = asyncio.create_task(manager.execute("observation.get", {}))
        await probing.wait()
        application.release.set()
        assert (await reading).ok
    assert controller.checks == 2
    assert application.calls == [("observation.get", {}, None)]


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["live", "paused", "cancelled"])
async def test_slow_first_probe_neither_delays_lua_nor_leaks_a_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    probe_started, probe_release, probe_done = (asyncio.Event() for _ in range(3))

    class SlowFirstProbe(_FakeUiTimeController):
        async def get_state(self) -> UiTimeState:
            assert not probe_started.is_set()
            probe_started.set()
            try:
                await probe_release.wait()
                return await super().get_state()
            finally:
                probe_done.set()

    class BlockingRead(_BlockingBridgeApplication):
        stopped = asyncio.Event()

        async def execute(
            self,
            operation: str,
            arguments: Mapping[str, JsonValue],
            *,
            confirmation_token: str | None = None,
        ) -> InvocationOutcome:
            try:
                return await super().execute(
                    operation, arguments, confirmation_token=confirmation_token
                )
            finally:
                self.stopped.set()

    controller = SlowFirstProbe(_ui_state(SimulationRunState.PAUSED, TimeRate.X5))
    app = BlockingRead()
    manager, _, _ = _manager(tmp_path, monkeypatch, controller=controller, application=app)
    monkeypatch.setattr(runtime_module, "_READ_PREFLIGHT_SECONDS", 0.01)
    async with asyncio.timeout(2):
        task = asyncio.create_task(manager.execute("scenario.get", {}))
        await probe_started.wait()
        await app.started.wait()
        assert not task.done()
        if first == "live":
            app.release.set()
            assert (await task).ok
            assert app.calls == [("scenario.get", {}, None)]
        elif first == "paused":
            probe_release.set()
            result = await task
            assert not result.ok and result.error is not None
            assert result.error["code"] == ErrorCode.SCENARIO_NOT_ADVANCING.value
            details = cast(dict[str, JsonValue], result.error["details"])
            assert details["phase"] == "awaiting_read" and details["retry_suppressed"]
        else:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    assert app.stopped.is_set() and probe_done.is_set()
    if first != "live":
        assert not app.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("op", ["bridge.status", "unit.set"])
async def test_slow_probe_never_overlaps_handshake_or_effects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, op: str
) -> None:
    started, release = asyncio.Event(), asyncio.Event()

    class SlowProbe(_FakeUiTimeController):
        async def get_state(self) -> UiTimeState:
            started.set()
            await release.wait()
            return await super().get_state()

    controller = SlowProbe(_ui_state(SimulationRunState.PAUSED, TimeRate.X1))
    manager, _, app = _manager(tmp_path, monkeypatch, controller=controller)
    monkeypatch.setattr(runtime_module, "_READ_PREFLIGHT_SECONDS", 0.0)
    async with asyncio.timeout(2):
        task = asyncio.create_task(manager.execute(op, {}))
        await started.wait()
        await asyncio.sleep(0.02)
        assert not app.calls and not task.done()
        release.set()
        outcome = await task
        assert outcome.error and outcome.error["code"] == ErrorCode.SCENARIO_NOT_ADVANCING.value
    assert not app.calls


@pytest.mark.asyncio
async def test_no_inflight_monitor_for_effectful_operation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.RUNNING, TimeRate.X15))
    application = _BlockingBridgeApplication()
    manager, _, _ = _manager(tmp_path, monkeypatch, controller=controller, application=application)
    monkeypatch.setattr(runtime_module, "_OBSERVATION_RECHECK_SECONDS", 0.01)
    writing = asyncio.create_task(manager.execute("unit.set", {}))
    await asyncio.wait_for(application.started.wait(), 1)
    controller.state = _ui_state(SimulationRunState.PAUSED, TimeRate.X15)
    await asyncio.sleep(0.04)
    assert not writing.done()
    application.release.set()
    assert (await writing).ok
    assert controller.calls == [("get_state", None)]


@pytest.mark.asyncio
async def test_cmo_exchange_holds_ui_time_gate_until_response_finishes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.RUNNING, TimeRate.X15))
    application = _BlockingBridgeApplication()
    manager, _queue, _application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
        application=application,
    )

    read_task = asyncio.create_task(manager.execute("bridge.status", {}))
    await asyncio.wait_for(application.started.wait(), timeout=1.0)
    pause_task = asyncio.create_task(manager.time_set(state="paused"))
    await asyncio.sleep(0)

    assert pause_task.done() is False
    assert controller.calls == [("get_state", None)]

    application.release.set()
    outcome = await read_task
    pause_result = await pause_task

    assert outcome.ok is True
    assert pause_result.after.state is SimulationRunState.PAUSED
    assert controller.calls == [
        ("get_state", None),
        ("get_state", None),
        ("pause", None),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["preview", "confirm"])
async def test_paused_host_quarantine_fails_before_session_handshake(
    phase: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.PAUSED, TimeRate.X15))
    host_quarantine = _FakeHostQuarantine()
    manager, _queue, _application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
        host_quarantine=host_quarantine,
    )

    with pytest.raises(BridgeError) as caught:
        if phase == "preview":
            await manager.host_quarantine_preview("not_applied")
        else:
            await manager.host_quarantine_confirm("not_applied", "token")

    assert caught.value.code is ErrorCode.SCENARIO_NOT_ADVANCING
    assert caught.value.details["operation"] == f"host.quarantine.resolve.{phase}"
    assert caught.value.details["retry_suppressed"] is True
    assert host_quarantine.calls == []
    assert controller.calls == [("get_state", None)]


@pytest.mark.asyncio
async def test_running_host_quarantine_preview_holds_gate_and_delegates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.RUNNING, TimeRate.X15))
    host_quarantine = _FakeHostQuarantine()
    manager, _queue, _application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
        host_quarantine=host_quarantine,
    )

    result = await manager.host_quarantine_preview("applied")

    assert result is host_quarantine.preview_result
    assert host_quarantine.calls == [("preview", "applied", None)]
    assert controller.calls == [("get_state", None)]


@pytest.mark.asyncio
async def test_running_scenario_context_get_checks_each_live_identity_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.RUNNING, TimeRate.X15))
    application = _ScenarioBridgeApplication()
    manager, _queue, _application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
        application=cast(_FakeBridgeApplication, application),
    )

    result = await manager.scenario_context_get()

    assert result.status == "file_missing"
    assert application.calls == [
        ("scenario.get", {}, None),
        ("scenario.get", {}, None),
    ]
    assert controller.calls == [
        ("get_state", None),
        ("get_state", None),
    ]


@pytest.mark.asyncio
async def test_time_get_and_idempotent_time_set_only_read_verified_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.PAUSED, TimeRate.X15))
    manager, _queue, _application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
    )

    state = await manager.time_get_state()

    assert state.state is SimulationRunState.PAUSED
    assert state.rate_code == TimeRate.X15.value
    assert controller.calls == [("get_state", None)]

    controller.calls.clear()
    result = await manager.time_set(state="paused", rate_code=TimeRate.X15.value)

    assert result.changed is False
    assert result.before == result.after
    assert controller.calls == [("get_state", None)]


@pytest.mark.asyncio
async def test_watch_pause_uses_one_verified_controller_action_without_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.RUNNING, TimeRate.X15))
    manager, _, _ = _manager(tmp_path, monkeypatch, controller=controller)
    paused = await manager.pause_for_watch()
    assert paused.state is SimulationRunState.PAUSED
    assert paused.rate_code == TimeRate.X15.value
    assert controller.calls == [("pause", None)]

    controller.pause_error = BridgeError(ErrorCode.STATE_CONFLICT, "state changed")
    with pytest.raises(BridgeError, match="state changed"):
        await manager.pause_for_watch()
    assert controller.calls == [("pause", None), ("pause", None)]


@pytest.mark.asyncio
async def test_time_set_pauses_before_rate_change_and_reads_back_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.RUNNING, TimeRate.X15))
    manager, _queue, _application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
    )

    result = await manager.time_set(state="paused", rate_code=TimeRate.X5.value)

    assert result.changed is True
    assert result.before.state is SimulationRunState.RUNNING
    assert result.after.state is SimulationRunState.PAUSED
    assert result.after.rate_code == TimeRate.X5.value
    assert controller.calls == [
        ("get_state", None),
        ("pause", None),
        ("set_rate", TimeRate.X5),
    ]


@pytest.mark.asyncio
async def test_time_set_resumes_with_requested_rate_in_one_ui_action(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.PAUSED, TimeRate.X15))
    manager, _queue, _application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
    )

    result = await manager.time_set(state="running", rate_code=TimeRate.X5.value)

    assert result.changed is True
    assert result.after.state is SimulationRunState.RUNNING
    assert result.after.rate_code == TimeRate.X5.value
    assert controller.calls == [
        ("get_state", None),
        ("resume", TimeRate.X5),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("pre_read", [True, False])
async def test_time_set_identifies_failed_phase_without_retrying(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pre_read: bool
) -> None:
    failure = BridgeError(ErrorCode.REQUEST_TIMEOUT, "helper timed out", {"phase": "read_rate"})
    controller = _FakeUiTimeController(
        _ui_state(SimulationRunState.RUNNING, TimeRate.X1),
        get_state_error=failure if pre_read else None,
        pause_error=None if pre_read else failure,
    )
    manager, _queue, _application = _manager(tmp_path, monkeypatch, controller=controller)

    with pytest.raises(BridgeError) as caught:
        await manager.time_set(state="paused")

    assert caught.value.details["time_set_phase"] == ("pre_read" if pre_read else "pause")
    assert caught.value.details["action_may_have_applied"] is (not pre_read)
    assert caught.value.details["phase"] == "read_rate"
    assert controller.calls == (
        [("get_state", None)] if pre_read else [("get_state", None), ("pause", None)]
    )


@pytest.mark.asyncio
async def test_new_notice_during_resume_reports_the_verified_stop_and_next_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class RapidPause(_FakeUiTimeController):
        async def resume(self, rate: TimeRate | None = None) -> UiTimeState:
            raise BridgeError(
                ErrorCode.STATE_CONFLICT,
                "Not running after resume",
                {
                    "helper_code": "ACTION_NOT_OBSERVED",
                    "safety_pause_verified": True,
                    "phase_history": [{"phase": "inspect_dialog"}],
                    "dialog": {
                        "id": "b" * 64,
                        "type": "message",
                        "title": "Unit Lost",
                        "text": "Aircraft lost",
                        "message_count": 1,
                        "allowed_action": "close",
                    },
                },
            )

    controller = RapidPause(_ui_state(SimulationRunState.PAUSED, TimeRate.X15))
    manager, _, _ = _manager(tmp_path, monkeypatch, controller=controller)
    with pytest.raises(BridgeError, match="paused again") as err:
        await manager.time_set(state="running")
    details = err.value.details
    assert details["observed_state"] == "paused" and details["safety_pause_verified"]
    assert details["next_tool"] == "cmo_dialog_acknowledge" and "phase_history" not in details
    assert controller.calls == [("get_state", None)]


@pytest.mark.asyncio
async def test_time_set_rejects_mismatching_verified_action_snapshot_without_extra_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = _FakeUiTimeController(
        _ui_state(SimulationRunState.RUNNING, TimeRate.X1),
        pause_result=_ui_state(SimulationRunState.RUNNING, TimeRate.X1),
    )
    manager, _queue, _application = _manager(tmp_path, monkeypatch, controller=controller)

    with pytest.raises(BridgeError) as caught:
        await manager.time_set(state="paused")

    assert caught.value.details["time_set_phase"] == "verify_result"
    assert caught.value.details["action_may_have_applied"] is True
    assert controller.calls == [("get_state", None), ("pause", None)]


@pytest.mark.asyncio
async def test_time_set_retains_prior_verified_pause_when_rate_change_was_not_attempted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = _FakeUiTimeController(
        _ui_state(SimulationRunState.RUNNING, TimeRate.X1),
        set_rate_error=BridgeError(
            ErrorCode.REQUEST_TIMEOUT,
            "rate preflight timed out",
            {"action_status": "not_attempted", "action_may_have_applied": False},
        ),
    )
    manager, _queue, _application = _manager(tmp_path, monkeypatch, controller=controller)

    with pytest.raises(BridgeError) as caught:
        await manager.time_set(state="paused", rate_code=TimeRate.X15.value)

    assert caught.value.details["time_set_phase"] == "set_rate"
    assert caught.value.details["prior_mutation_verified"] is True
    assert caught.value.details["action_may_have_applied"] is True
    assert controller.calls == [
        ("get_state", None),
        ("pause", None),
        ("set_rate", TimeRate.X15),
    ]


@pytest.mark.asyncio
async def test_running_simulation_rejects_pulse_without_ui_mutation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.RUNNING, TimeRate.X15))
    manager, _queue, application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
    )

    with pytest.raises(BridgeError) as caught:
        await manager.simulation_pulse(handshake=True)

    assert caught.value.code is ErrorCode.STATE_CONFLICT
    assert controller.calls == [("get_state", None)]
    assert application.calls == []


@pytest.mark.asyncio
async def test_paused_handshake_runs_at_1x_then_pauses_and_restores_prior_rate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.PAUSED, TimeRate.X15))
    manager, _queue, application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
    )
    _store_session(tmp_path, controller.state.process)

    result = await manager.simulation_pulse(
        handshake=True,
        accept_lineage_id=str(_ACCEPTED_LINEAGE),
    )

    assert result.ok is True
    assert result.released is True
    assert result.handshake is not None
    assert result.handshake.build == 1868
    assert result.final_pause_verified is True
    assert result.prior_rate_restored is True
    assert result.after is not None
    assert result.after.state is SimulationRunState.PAUSED
    assert result.after.rate_code == TimeRate.X15.value
    assert application.calls == [
        (
            "bridge.status",
            {"accept_lineage_id": str(_ACCEPTED_LINEAGE)},
            None,
        )
    ]
    assert controller.calls == [
        ("get_state", None),
        ("play_1x", None),
        ("pause", None),
        ("set_rate", TimeRate.X15),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "accept_lineage_id",
    [
        "not-a-uuid",
        "11111111-1111-1111-8111-111111111111",
        "11111111-1111-4111-0111-111111111111",
        "11111111-1111-4111-8111-11111111111A",
        "{11111111-1111-4111-8111-111111111111}",
    ],
)
async def test_invalid_lineage_acceptance_identity_fails_before_ui_read_or_release(
    accept_lineage_id: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.PAUSED, TimeRate.X15))
    manager, _queue, application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
    )

    with pytest.raises(BridgeError) as caught:
        await manager.simulation_pulse(
            handshake=True,
            accept_lineage_id=accept_lineage_id,
        )

    assert caught.value.code is ErrorCode.INVALID_ARGUMENT
    assert "canonical UUIDv4" in caught.value.message
    assert controller.calls == []
    assert application.calls == []


@pytest.mark.asyncio
async def test_current_lineage_acceptance_fails_before_ui_read_or_release(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.PAUSED, TimeRate.X15))
    manager, _queue, application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
    )
    _store_session(tmp_path, controller.state.process)

    with pytest.raises(BridgeError) as caught:
        await manager.simulation_pulse(
            handshake=True,
            accept_lineage_id=str(_BOUND_LINEAGE),
        )

    assert caught.value.code is ErrorCode.INVALID_ARGUMENT
    assert caught.value.message == (
        "lineage acceptance requires an exact scenario-changed response"
    )
    assert controller.calls == []
    assert application.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "session_case",
    ["missing", "different_pid", "different_create_time"],
)
async def test_lineage_acceptance_requires_a_continuing_session_before_release(
    session_case: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.PAUSED, TimeRate.X15))
    manager, _queue, application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
    )
    if session_case == "missing":
        _session_store(tmp_path)
    else:
        different = ProcessInfo(
            pid=(
                controller.state.process.pid + 1
                if session_case == "different_pid"
                else controller.state.process.pid
            ),
            create_time=(
                controller.state.process.create_time + 1.0
                if session_case == "different_create_time"
                else controller.state.process.create_time
            ),
            executable=controller.state.process.executable,
        )
        _store_session(tmp_path, different)

    with pytest.raises(BridgeError) as caught:
        await manager.simulation_pulse(
            handshake=True,
            accept_lineage_id=str(_ACCEPTED_LINEAGE),
        )

    assert caught.value.code is ErrorCode.INVALID_ARGUMENT
    assert caught.value.message == ("lineage acceptance requires an existing continuing session")
    assert controller.calls == ([] if session_case == "missing" else [("get_state", None)])
    assert application.calls == []


@pytest.mark.asyncio
async def test_request_pulse_polls_only_local_queue_until_terminal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queue = _FakeQueueService(
        {
            _REQUEST_A: (
                _queued_status(_REQUEST_A, OperationQueueState.QUEUED, sequence=1),
                _queued_status(_REQUEST_A, OperationQueueState.COMPLETED, sequence=1),
            )
        }
    )
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.PAUSED, TimeRate.X30))
    manager, queue, application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
        queue_service=queue,
    )

    result = await manager.simulation_pulse(request_ids=(_REQUEST_A,))

    assert result.ok is True
    assert result.requests[0].state is OperationQueueState.COMPLETED
    assert application.calls == []
    assert queue.wait_calls == 0
    assert queue.get_calls.count(_REQUEST_A) >= 3
    assert queue.nonterminal_list_calls == 1
    assert queue.list_calls == 0
    assert controller.calls == [
        ("get_state", None),
        ("play_1x", None),
        ("pause", None),
        ("set_rate", TimeRate.X30),
    ]


@pytest.mark.asyncio
async def test_request_pulse_does_not_materialize_terminal_queue_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _TerminalHistoryPoison(_FakeQueueService):
        def list(self, *, limit: int | None = None) -> QueuedOperationList:
            del limit
            raise AssertionError("pulse must not materialize rejected/quarantined history")

    queue = _TerminalHistoryPoison(
        {
            _REQUEST_A: (
                _queued_status(_REQUEST_A, OperationQueueState.QUEUED, sequence=1),
                _queued_status(_REQUEST_A, OperationQueueState.COMPLETED, sequence=1),
            )
        }
    )
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.PAUSED, TimeRate.X15))
    manager, _queue, _application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
        queue_service=queue,
    )

    result = await manager.simulation_pulse(request_ids=(_REQUEST_A,))

    assert result.ok is True
    assert result.requests[0].state is OperationQueueState.COMPLETED
    assert queue.nonterminal_list_calls == 1


@pytest.mark.asyncio
async def test_request_pulse_arms_fifo_head_even_when_ids_are_reversed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queue = _FakeQueueService(
        {
            _REQUEST_A: (
                _queued_status(_REQUEST_A, OperationQueueState.QUEUED, sequence=1),
                _queued_status(_REQUEST_A, OperationQueueState.COMPLETED, sequence=1),
            ),
            _REQUEST_B: (
                _queued_status(_REQUEST_B, OperationQueueState.QUEUED, sequence=2),
                _queued_status(_REQUEST_B, OperationQueueState.COMPLETED, sequence=2),
            ),
        }
    )
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.PAUSED, TimeRate.X15))
    manager, _queue, _application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
        queue_service=queue,
    )
    armed: list[UUID] = []

    async def capture_armed(
        _runtime: ApplicationRuntime,
        request_id: UUID,
        *,
        timeout_seconds: float,
    ) -> None:
        del timeout_seconds
        armed.append(request_id)

    manager._queue_lifecycle_started = True  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(manager, "_wait_until_first_request_armed", capture_armed)

    result = await manager.simulation_pulse(request_ids=(_REQUEST_B, _REQUEST_A))

    assert result.ok is True
    assert armed == [_REQUEST_A]


@pytest.mark.asyncio
async def test_failed_pulse_start_repauses_and_restores_prior_rate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failure = BridgeError(ErrorCode.STATE_CONFLICT, "1x verification failed")
    controller = _FakeUiTimeController(
        _ui_state(SimulationRunState.PAUSED, TimeRate.X15),
        play_error=failure,
        play_failure_state=_ui_state(SimulationRunState.PAUSED, TimeRate.X1),
    )
    manager, _queue, _application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
    )

    with pytest.raises(BridgeError, match="1x verification failed"):
        await manager.simulation_pulse(handshake=True)

    assert controller.state.state is SimulationRunState.PAUSED
    assert controller.state.rate is TimeRate.X15
    assert controller.calls == [
        ("get_state", None),
        ("play_1x", None),
        ("pause", None),
        ("set_rate", TimeRate.X15),
    ]


@pytest.mark.asyncio
async def test_request_pulse_timeout_still_pauses_and_restores_prior_rate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queue = _FakeQueueService(
        {_REQUEST_A: (_queued_status(_REQUEST_A, OperationQueueState.ACTIVE, sequence=1),)}
    )
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.PAUSED, TimeRate.X150))
    manager, queue, application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
        queue_service=queue,
    )

    result = await manager.simulation_pulse(
        request_ids=(_REQUEST_A,),
        timeout_seconds=0.01,
    )

    assert result.ok is False
    assert result.timed_out is True
    assert result.requests[0].state is OperationQueueState.ACTIVE
    assert result.final_pause_verified is True
    assert result.prior_rate_restored is True
    assert application.calls == []
    assert queue.wait_calls == 0
    assert controller.calls == [
        ("get_state", None),
        ("play_1x", None),
        ("pause", None),
        ("set_rate", TimeRate.X150),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("state", "quarantine_state", "barrier_active", "expected_message"),
    [
        (
            OperationQueueState.REJECTED,
            None,
            False,
            "simulation pulse durable work did not complete successfully",
        ),
        (
            OperationQueueState.CANCELLED,
            None,
            False,
            "simulation pulse durable work did not complete successfully",
        ),
        (
            OperationQueueState.QUARANTINED,
            "resolved",
            False,
            "simulation pulse durable work did not complete successfully",
        ),
        (
            OperationQueueState.QUARANTINED,
            "unresolved",
            True,
            "simulation pulse stopped at an unresolved Host safety barrier",
        ),
    ],
)
async def test_request_pulse_refreshes_armed_fifo_head_and_blocks_failure_before_release(
    state: OperationQueueState,
    quarantine_state: Literal["unresolved", "resolved"] | None,
    barrier_active: bool,
    expected_message: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queue = _FakeQueueService(
        {
            _REQUEST_A: (
                _queued_status(_REQUEST_A, OperationQueueState.QUEUED, sequence=1),
                _queued_status(
                    _REQUEST_A,
                    state,
                    sequence=1,
                    quarantine_state=quarantine_state,
                    barrier_active=barrier_active,
                ),
            ),
            _REQUEST_B: (_queued_status(_REQUEST_B, OperationQueueState.QUEUED, sequence=2),),
        }
    )
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.PAUSED, TimeRate.X30))
    manager, _queue, application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
        queue_service=queue,
    )
    manager._queue_lifecycle_started = True  # pyright: ignore[reportPrivateUsage]

    result = await asyncio.wait_for(
        manager.simulation_pulse(
            request_ids=(_REQUEST_A, _REQUEST_B),
            timeout_seconds=120.0,
        ),
        timeout=1.0,
    )

    assert result.ok is False
    assert result.released is False
    assert result.timed_out is False
    assert result.work_error is not None
    assert result.work_error.code is ErrorCode.STATE_CONFLICT
    assert result.work_error.message == expected_message
    assert [item.state for item in result.requests] == [
        state,
        OperationQueueState.QUEUED,
    ]
    assert result.final_pause_verified is True
    assert result.prior_rate_restored is True
    assert queue.get_calls.count(_REQUEST_A) == 3
    assert queue.get_calls.count(_REQUEST_B) == 2
    assert application.calls == []
    assert controller.calls == [("get_state", None)]


@pytest.mark.asyncio
async def test_request_pulse_detects_unselected_terminal_quarantine_before_release(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queue = _FakeQueueService(
        {
            _REQUEST_A: (
                _queued_status(
                    _REQUEST_A,
                    OperationQueueState.QUARANTINED,
                    sequence=1,
                    quarantine_state="unresolved",
                    barrier_active=True,
                ),
            ),
            _REQUEST_B: (_queued_status(_REQUEST_B, OperationQueueState.QUEUED, sequence=2),),
        }
    )
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.PAUSED, TimeRate.X30))
    manager, _queue, application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
        queue_service=queue,
    )

    result = await manager.simulation_pulse(
        request_ids=(_REQUEST_B,),
        timeout_seconds=120.0,
    )

    assert result.ok is False
    assert result.released is False
    assert result.timed_out is False
    assert result.requests[0].request_id == _REQUEST_B
    assert result.requests[0].state is OperationQueueState.QUEUED
    assert result.work_error is not None
    assert result.work_error.code is ErrorCode.STATE_CONFLICT
    assert result.work_error.details["barrier_request_ids"] == [str(_REQUEST_A)]
    assert result.work_error.details["barrier_sequences"] == [1]
    assert result.work_error.details["barriers"] == [
        {
            "request_id": str(_REQUEST_A),
            "operation": "mission.create",
            "operation_class": "mutation",
            "host_request_state": "quarantined",
            "queue_state": "quarantined",
            "source": "queue_backed",
            "sequence": 1,
        }
    ]
    assert result.final_pause_verified is True
    assert result.prior_rate_restored is True
    assert queue.nonterminal_list_calls == 0
    assert application.calls == []
    assert controller.calls == [("get_state", None)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("state", "quarantine_state", "barrier_active", "expected_message"),
    [
        (
            OperationQueueState.REJECTED,
            None,
            False,
            "simulation pulse durable work did not complete successfully",
        ),
        (
            OperationQueueState.CANCELLED,
            None,
            False,
            "simulation pulse durable work did not complete successfully",
        ),
        (
            OperationQueueState.QUARANTINED,
            "resolved",
            False,
            "simulation pulse durable work did not complete successfully",
        ),
        (
            OperationQueueState.QUARANTINED,
            "unresolved",
            True,
            "simulation pulse stopped at an unresolved Host safety barrier",
        ),
    ],
)
@pytest.mark.parametrize("handshake", [False, True])
async def test_initial_terminal_failed_request_pulse_is_failure_without_release(
    state: OperationQueueState,
    quarantine_state: Literal["unresolved", "resolved"] | None,
    barrier_active: bool,
    expected_message: str,
    handshake: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queue = _FakeQueueService(
        {
            _REQUEST_A: (
                _queued_status(
                    _REQUEST_A,
                    state,
                    sequence=1,
                    quarantine_state=quarantine_state,
                    barrier_active=barrier_active,
                ),
            )
        }
    )
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.PAUSED, TimeRate.X15))
    manager, _queue, application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
        queue_service=queue,
    )

    result = await manager.simulation_pulse(
        request_ids=(_REQUEST_A,),
        handshake=handshake,
    )

    assert result.ok is False
    assert result.released is False
    assert result.timed_out is False
    assert result.work_error is not None
    assert result.work_error.code is ErrorCode.STATE_CONFLICT
    assert result.work_error.message == expected_message
    assert result.final_pause_verified is True
    assert result.prior_rate_restored is True
    assert result.handshake is None
    assert application.calls == []
    assert controller.calls == [("get_state", None)]


@pytest.mark.asyncio
async def test_request_pulse_rejected_after_release_is_structured_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queue = _FakeQueueService(
        {
            _REQUEST_A: (
                _queued_status(_REQUEST_A, OperationQueueState.QUEUED, sequence=1),
                _queued_status(_REQUEST_A, OperationQueueState.ACTIVE, sequence=1),
                _queued_status(_REQUEST_A, OperationQueueState.REJECTED, sequence=1),
            )
        }
    )
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.PAUSED, TimeRate.X15))
    manager, _queue, _application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
        queue_service=queue,
    )

    result = await manager.simulation_pulse(request_ids=(_REQUEST_A,))

    assert result.ok is False
    assert result.released is True
    assert result.timed_out is False
    assert result.requests[0].state is OperationQueueState.REJECTED
    assert result.work_error is not None
    assert result.work_error.code is ErrorCode.STATE_CONFLICT
    assert result.final_pause_verified is True
    assert result.prior_rate_restored is True
    assert controller.calls == [
        ("get_state", None),
        ("play_1x", None),
        ("pause", None),
        ("set_rate", TimeRate.X15),
    ]


@pytest.mark.asyncio
async def test_terminal_only_request_pulse_does_not_release_time(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queue = _FakeQueueService(
        {_REQUEST_A: (_queued_status(_REQUEST_A, OperationQueueState.COMPLETED, sequence=1),)}
    )
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.PAUSED, TimeRate.X15))
    manager, _queue, _application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
        queue_service=queue,
    )

    result = await manager.simulation_pulse(request_ids=(_REQUEST_A,))

    assert result.ok is True
    assert result.released is False
    assert result.requests[0].state is OperationQueueState.COMPLETED
    assert controller.calls == [("get_state", None)]


@pytest.mark.asyncio
async def test_pulse_rejects_unselected_nonterminal_request_before_release(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queue = _FakeQueueService(
        {
            _REQUEST_A: (_queued_status(_REQUEST_A, OperationQueueState.ACTIVE, sequence=1),),
            _REQUEST_B: (_queued_status(_REQUEST_B, OperationQueueState.QUEUED, sequence=2),),
        }
    )
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.PAUSED, TimeRate.X15))
    manager, _queue, _application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
        queue_service=queue,
    )

    with pytest.raises(BridgeError) as caught:
        await manager.simulation_pulse(request_ids=(_REQUEST_A,))

    assert caught.value.code is ErrorCode.STATE_CONFLICT
    assert caught.value.details["unselected_request_ids"] == [str(_REQUEST_B)]
    assert controller.calls == [("get_state", None)]


@pytest.mark.asyncio
async def test_final_pause_failure_is_returned_as_structured_pulse_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller = _FakeUiTimeController(
        _ui_state(SimulationRunState.PAUSED, TimeRate.X15),
        pause_result=_ui_state(SimulationRunState.RUNNING, TimeRate.X1),
    )
    manager, _queue, _application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
    )

    result = await manager.simulation_pulse(handshake=True)

    assert result.ok is False
    assert result.released is True
    assert result.after is None
    assert result.final_pause_verified is False
    assert result.prior_rate_restored is False
    assert result.pause_error is not None
    assert result.pause_error.code is ErrorCode.STATE_CONFLICT
    assert result.rate_restore_error is None
    assert controller.calls == [
        ("get_state", None),
        ("play_1x", None),
        ("pause", None),
    ]


@pytest.mark.asyncio
async def test_cancelled_pulse_repauses_and_restores_before_propagating_cancel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queue = _FakeQueueService(
        {_REQUEST_A: (_queued_status(_REQUEST_A, OperationQueueState.ACTIVE, sequence=1),)}
    )
    controller = _FakeUiTimeController(_ui_state(SimulationRunState.PAUSED, TimeRate.X30))
    manager, _queue, _application = _manager(
        tmp_path,
        monkeypatch,
        controller=controller,
        queue_service=queue,
    )
    task = asyncio.create_task(
        manager.simulation_pulse(request_ids=(_REQUEST_A,), timeout_seconds=120.0)
    )
    await asyncio.wait_for(controller.played.wait(), timeout=1.0)

    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=1.0)
    assert controller.state.state is SimulationRunState.PAUSED
    assert controller.state.rate is TimeRate.X30
    assert ("pause", None) in controller.calls
    assert ("set_rate", TimeRate.X30) in controller.calls


class _FakeMcpTimeApplication:
    def __init__(self) -> None:
        self.state = McpTimeState(
            state=SimulationRunState.PAUSED,
            rate_code=TimeRate.X15.value,
            multiplier=TimeRate.X15.multiplier,
            process_pid=4321,
            process_create_time=1234.5,
            window_handle=9876,
            window_title="CMO",
        )
        self.calls: list[tuple[str, object]] = []

    async def time_get_state(self) -> McpTimeState:
        self.calls.append(("get", None))
        return self.state

    async def time_set(
        self,
        *,
        state: Literal["paused", "running"],
        rate_code: int | None = None,
    ) -> McpTimeSetResult:
        self.calls.append(("set", (state, rate_code)))
        before = self.state
        code = before.rate_code if rate_code is None else rate_code
        after = before.model_copy(
            update={
                "state": SimulationRunState(state),
                "rate_code": code,
                "multiplier": TimeRate(code).multiplier,
            }
        )
        self.state = after
        return McpTimeSetResult(before=before, after=after, changed=before != after)

    async def simulation_pulse(
        self,
        *,
        request_ids: tuple[UUID, ...] = (),
        handshake: bool = False,
        accept_lineage_id: str | None = None,
        timeout_seconds: float = 10.0,
    ) -> McpSimulationPulseResult:
        self.calls.append(
            (
                "pulse",
                (request_ids, handshake, accept_lineage_id, timeout_seconds),
            )
        )
        return McpSimulationPulseResult(
            ok=True,
            released=True,
            before=self.state,
            after=self.state,
            requests=(),
            handshake=None,
            timed_out=False,
            final_pause_verified=True,
            prior_rate_restored=True,
            work_error=None,
            pause_error=None,
            rate_restore_error=None,
            elapsed_seconds=0.1,
        )


def _structured(value: object) -> dict[str, JsonValue]:
    assert isinstance(value, tuple)
    pair = cast(tuple[object, ...], value)
    assert len(pair) == 2
    _content, structured = pair
    assert isinstance(structured, dict)
    return cast(dict[str, JsonValue], structured)


@pytest.mark.asyncio
async def test_mcp_time_tools_forward_validated_arguments_and_return_structured_models() -> None:
    application = _FakeMcpTimeApplication()
    server = create_mcp_server(cast(McpApplicationPort, application))

    get_result = _structured(await server.call_tool("cmo_time_get_state", {}))
    set_result = _structured(
        await server.call_tool(
            "cmo_time_set",
            {"state": "running", "rate_code": TimeRate.X5.value},
        )
    )
    pulse_result = _structured(
        await server.call_tool(
            "cmo_simulation_pulse",
            {
                "request_ids": [str(_REQUEST_A)],
                "handshake": True,
                "accept_lineage_id": "11111111-1111-4111-8111-111111111111",
                "timeout_seconds": 1.5,
            },
        )
    )

    assert get_result["state"] == "paused"
    assert set_result["changed"] is True
    assert pulse_result["released"] is True
    assert application.calls == [
        ("get", None),
        ("set", ("running", TimeRate.X5.value)),
        (
            "pulse",
            (
                (_REQUEST_A,),
                True,
                "11111111-1111-4111-8111-111111111111",
                1.5,
            ),
        ),
    ]
