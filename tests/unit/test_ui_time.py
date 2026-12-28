from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
import pytest

from cmo_agent_bridge.errors import BridgeError, ErrorCode
from cmo_agent_bridge.transports.file_bridge.process_guard import ProcessInfo
from cmo_agent_bridge.ui_time import (
    SimulationRunState,
    TimeRate,
    UiTimeController,
    UiTimeProcessResult,
    UiTimeProcessTimeout,
    _run_process,  # pyright: ignore[reportPrivateUsage] -- exercise actual pipe cancellation
)


class _Inspector:
    def __init__(self, *results: tuple[ProcessInfo, ...]) -> None:
        self._results = list(results)
        self.calls: list[Path] = []

    def matching_processes(self, command_exe: Path) -> tuple[ProcessInfo, ...]:
        self.calls.append(command_exe)
        if not self._results:
            raise AssertionError("unexpected process inspection")
        return self._results.pop(0)


class _Runner:
    def __init__(self, result: UiTimeProcessResult) -> None:
        self._result = result
        self.calls: list[tuple[tuple[str, ...], Path, float]] = []

    async def __call__(
        self,
        command: Sequence[str],
        *,
        cwd: Path,
        timeout_seconds: float,
    ) -> UiTimeProcessResult:
        self.calls.append((tuple(command), cwd, timeout_seconds))
        return self._result


def _process(tmp_path: Path, *, pid: int = 42, create_time: float = 1000.125) -> ProcessInfo:
    root = tmp_path / "CMO"
    root.mkdir(exist_ok=True)
    executable = root / "Command.exe"
    executable.write_bytes(b"marker")
    return ProcessInfo(pid=pid, create_time=create_time, executable=executable.resolve(strict=True))


def _success(
    process: ProcessInfo,
    *,
    state: str = "paused",
    rate: TimeRate = TimeRate.X1,
) -> UiTimeProcessResult:
    return UiTimeProcessResult(
        returncode=0,
        stdout=json.dumps(
            {
                "ok": True,
                "pid": process.pid,
                "process_start_time_unix_ms": int(process.create_time * 1000),
                "executable": str(process.executable),
                "window_handle": 123456,
                "window_title": "Scenario - Command: Modern Operations",
                "state": state,
                "rate_code": rate.value,
                # The UI helper reports legacy labels for the two flame controls.
                # They identify controls, not guaranteed effective multipliers.
                "rate_multiplier": (1, 2, 5, 15, 30, 150)[rate.value],
            }
        ).encode(),
        stderr=b"",
    )


def _controller(
    process: ProcessInfo,
    runner: _Runner,
    inspector: _Inspector,
) -> UiTimeController:
    return UiTimeController(
        process.executable,
        process_inspector=inspector,
        runner=runner,
        powershell_executable="powershell.exe",
        timeout_seconds=2.5,
    )


@pytest.mark.parametrize(
    ("rate", "multiplier"),
    [
        (TimeRate.X1, 1),
        (TimeRate.X2, 2),
        (TimeRate.X5, 5),
        (TimeRate.X15, 15),
        (TimeRate.COARSE_1_SECOND, None),
        (TimeRate.COARSE_5_SECONDS, None),
    ],
)
def test_time_rate_exposes_only_guaranteed_multiplier(
    rate: TimeRate,
    multiplier: int | None,
) -> None:
    assert rate.value in range(6)
    assert rate.multiplier == multiplier


def test_coarse_rates_preserve_legacy_names_without_claiming_fixed_speed() -> None:
    assert TimeRate.X30 is TimeRate.COARSE_1_SECOND
    assert TimeRate.X150 is TimeRate.COARSE_5_SECONDS
    assert TimeRate.COARSE_1_SECOND.coarse_slice_seconds == 1
    assert TimeRate.COARSE_5_SECONDS.coarse_slice_seconds == 5


@pytest.mark.parametrize(
    ("timeout_override", "expected_timeout"),
    [(None, 15.0), (2.5, 2.5)],
)
async def test_helper_timeout_uses_default_and_honors_explicit_override(
    tmp_path: Path,
    timeout_override: float | None,
    expected_timeout: float,
) -> None:
    process = _process(tmp_path)
    inspector = _Inspector((process,), (process,))
    runner = _Runner(_success(process))
    if timeout_override is None:
        controller = UiTimeController(
            process.executable,
            process_inspector=inspector,
            runner=runner,
            powershell_executable="powershell.exe",
        )
    else:
        controller = UiTimeController(
            process.executable,
            process_inspector=inspector,
            runner=runner,
            powershell_executable="powershell.exe",
            timeout_seconds=timeout_override,
        )

    await controller.get_state()

    assert runner.calls[0][2] == expected_timeout


async def test_get_state_binds_exact_process_identity_and_parses_snapshot(tmp_path: Path) -> None:
    process = _process(tmp_path)
    inspector = _Inspector((process,), (process,))
    runner = _Runner(_success(process, state="running", rate=TimeRate.X15))
    controller = _controller(process, runner, inspector)

    state = await controller.get_state()

    assert state.process is process
    assert state.state is SimulationRunState.RUNNING
    assert state.rate is TimeRate.X15
    assert state.multiplier == 15
    assert state.window_handle == 123456
    assert state.window_title.startswith("Scenario")
    assert inspector.calls == [process.executable, process.executable]
    command, cwd, timeout = runner.calls[0]
    assert command[0] == "powershell.exe"
    assert command[command.index("-ProcessId") + 1] == "42"
    assert command[command.index("-ExpectedExecutable") + 1] == str(process.executable)
    assert command[command.index("-ExpectedCreateTimeUnixMs") + 1] == "1000125"
    assert command[command.index("-Action") + 1] == "get"
    assert "-RateCode" not in command
    assert command[command.index("-File") + 1].endswith("ui_time_controller.ps1")
    assert cwd == process.executable.parent
    assert timeout == 2.5


async def test_get_state_accepts_legacy_x150_label_as_cpu_driven_coarse_rate(
    tmp_path: Path,
) -> None:
    process = _process(tmp_path)
    inspector = _Inspector((process,), (process,))
    runner = _Runner(_success(process, state="running", rate=TimeRate.COARSE_5_SECONDS))
    controller = _controller(process, runner, inspector)

    state = await controller.get_state()

    assert state.rate is TimeRate.COARSE_5_SECONDS
    assert state.multiplier is None
    assert state.rate.coarse_slice_seconds == 5


@pytest.mark.parametrize(
    ("method", "rate", "expected_action", "expected_rate_code"),
    [
        ("pause", None, "pause", None),
        ("resume", None, "resume", None),
        ("resume", TimeRate.X15, "resume", "3"),
        ("resume", TimeRate.X1, "play-1x", None),
        ("set_rate", TimeRate.X30, "set-rate", "4"),
        ("play_1x", None, "play-1x", None),
    ],
)
async def test_mutation_methods_select_only_semantic_ui_actions(
    tmp_path: Path,
    method: str,
    rate: TimeRate | None,
    expected_action: str,
    expected_rate_code: str | None,
) -> None:
    process = _process(tmp_path)
    inspector = _Inspector((process,), (process,))
    result_rate = rate or TimeRate.X1
    runner = _Runner(_success(process, state="paused", rate=result_rate))
    controller = _controller(process, runner, inspector)

    if method == "pause":
        await controller.pause()
    elif method == "resume":
        await controller.resume(rate)
    elif method == "set_rate":
        assert rate is not None
        await controller.set_rate(rate)
    elif method == "play_1x":
        await controller.play_1x()
    else:
        raise AssertionError(f"unknown test method: {method}")

    command = runner.calls[0][0]
    assert command[command.index("-Action") + 1] == expected_action
    if expected_rate_code is None:
        assert "-RateCode" not in command
    else:
        assert command[command.index("-RateCode") + 1] == expected_rate_code


async def test_process_replacement_after_helper_call_fails_closed(tmp_path: Path) -> None:
    original = _process(tmp_path)
    replacement = ProcessInfo(
        pid=original.pid,
        create_time=original.create_time + 1,
        executable=original.executable,
    )
    inspector = _Inspector((original,), (replacement,))
    runner = _Runner(_success(original))
    controller = _controller(original, runner, inspector)

    with pytest.raises(BridgeError) as caught:
        await controller.pause()

    assert caught.value.code is ErrorCode.STATE_CONFLICT
    assert "identity changed" in caught.value.message


async def test_helper_error_payload_is_structured_and_fails_closed(tmp_path: Path) -> None:
    process = _process(tmp_path)
    inspector = _Inspector((process,), (process,))
    runner = _Runner(
        UiTimeProcessResult(
            returncode=1,
            stdout=json.dumps(
                {
                    "ok": False,
                    "code": "CONTROL_AMBIGUOUS",
                    "message": "required control count was 2",
                    "details": {"automation_id": "PlayButton", "count": 2},
                }
            ).encode(),
            stderr=b"",
        )
    )
    controller = _controller(process, runner, inspector)

    with pytest.raises(BridgeError) as caught:
        await controller.pause()

    assert caught.value.code is ErrorCode.STATE_CONFLICT
    assert caught.value.details["helper_code"] == "CONTROL_AMBIGUOUS"
    assert caught.value.details["automation_id"] == "PlayButton"


async def test_success_payload_must_match_process_and_rate_contract(tmp_path: Path) -> None:
    process = _process(tmp_path)
    inspector = _Inspector((process,), (process,))
    payload = json.loads(_success(process).stdout)
    payload["rate_multiplier"] = 2
    runner = _Runner(
        UiTimeProcessResult(returncode=0, stdout=json.dumps(payload).encode(), stderr=b"")
    )
    controller = _controller(process, runner, inspector)

    with pytest.raises(BridgeError) as caught:
        await controller.get_state()

    assert caught.value.code is ErrorCode.STATE_CONFLICT
    assert "contradictory" in caught.value.message


async def test_controller_serializes_ui_actions(tmp_path: Path) -> None:
    process = _process(tmp_path)
    inspector = _Inspector((process,), (process,), (process,), (process,))
    active = 0
    maximum_active = 0

    async def runner(
        command: Sequence[str],
        *,
        cwd: Path,
        timeout_seconds: float,
    ) -> UiTimeProcessResult:
        nonlocal active, maximum_active
        del command, cwd, timeout_seconds
        active += 1
        maximum_active = max(maximum_active, active)
        await asyncio.sleep(0.01)
        active -= 1
        return _success(process)

    controller = UiTimeController(
        process.executable,
        process_inspector=inspector,
        runner=runner,
        powershell_executable="powershell.exe",
    )

    await asyncio.gather(controller.get_state(), controller.get_state())

    assert maximum_active == 1


async def test_timeout_is_reported_without_parsing_an_unknown_outcome(tmp_path: Path) -> None:
    process = _process(tmp_path)
    inspector = _Inspector((process,), (process,), (process,))
    actions: list[str] = []

    async def runner(
        command: Sequence[str],
        *,
        cwd: Path,
        timeout_seconds: float,
    ) -> UiTimeProcessResult:
        del cwd, timeout_seconds
        action = command[command.index("-Action") + 1]
        actions.append(action)
        if action == "play-1x":
            raise TimeoutError
        return _success(process)

    controller = UiTimeController(
        process.executable,
        process_inspector=inspector,
        runner=runner,
        powershell_executable="powershell.exe",
    )

    with pytest.raises(BridgeError) as caught:
        await controller.play_1x()

    assert caught.value.code is ErrorCode.REQUEST_TIMEOUT
    assert caught.value.details["action_may_have_applied"] is True
    assert caught.value.details["safety_pause_attempted"] is True
    assert caught.value.details["safety_pause_verified"] is True
    assert actions == ["play-1x", "pause"]


@pytest.mark.parametrize("action", ["get", "set-rate"])
@pytest.mark.parametrize("status", ["not_attempted", "possibly_applied", "verified"])
async def test_timeout_preserves_last_phase_and_mutation_ambiguity(
    tmp_path: Path, action: str, status: str
) -> None:
    process = _process(tmp_path)

    async def runner(
        command: Sequence[str], *, cwd: Path, timeout_seconds: float
    ) -> UiTimeProcessResult:
        del cwd, timeout_seconds
        trace_id = command[command.index("-TraceId") + 1]
        record = {
            "trace_id": trace_id,
            "phase": "restore_foreground" if status == "verified" else "select_rate",
            "elapsed_seconds": 0.7,
            "action_status": status,
        }
        raise UiTimeProcessTimeout(stderr=("CMO_UI_TIME_TRACE " + json.dumps(record)).encode())

    controller = UiTimeController(
        process.executable,
        process_inspector=_Inspector((process,)),
        runner=runner,
        powershell_executable="powershell.exe",
    )
    with pytest.raises(BridgeError) as caught:
        if action == "get":
            await controller.get_state()
        else:
            await controller.set_rate(TimeRate.X15)

    details = caught.value.details
    assert caught.value.code is ErrorCode.REQUEST_TIMEOUT
    assert details["action"] == action
    assert details["action_status"] == status
    assert details["phase"] == ("restore_foreground" if status == "verified" else "select_rate")
    assert details["helper_elapsed_seconds"] == 0.7
    assert details["action_may_have_applied"] is (action != "get" and status != "not_attempted")
    assert len(str(details["trace_id"])) == 32


@pytest.mark.parametrize("unexpected", ["", "unrecognized diagnostic", "CMO_UI_TIME_TRACE {}"])
async def test_success_accepts_only_correlated_phase_records(
    tmp_path: Path, unexpected: str
) -> None:
    process = _process(tmp_path)

    async def runner(
        command: Sequence[str], *, cwd: Path, timeout_seconds: float
    ) -> UiTimeProcessResult:
        del cwd, timeout_seconds
        result = _success(process)
        record = {
            "trace_id": command[command.index("-TraceId") + 1],
            "phase": "complete",
            "elapsed_seconds": 0.1,
            "action_status": "verified",
        }
        return UiTimeProcessResult(
            returncode=0,
            stdout=result.stdout,
            stderr=("CMO_UI_TIME_TRACE " + json.dumps(record) + "\n" + unexpected).encode(),
        )

    controller = UiTimeController(
        process.executable,
        process_inspector=_Inspector((process,), (process,)),
        runner=runner,
        powershell_executable="powershell.exe",
    )
    if unexpected:
        with pytest.raises(BridgeError, match="unexpected diagnostic output"):
            await controller.get_state()
    else:
        assert (await controller.get_state()).state is SimulationRunState.PAUSED


@pytest.mark.parametrize("cancel", [True, False])
async def test_helper_exit_during_pipe_cleanup_preserves_cancel_or_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel: bool
) -> None:
    reading, eof = asyncio.Event(), asyncio.Event()

    class ExitedHelper:
        async def communicate(self) -> tuple[bytes, bytes]:
            reading.set()
            await eof.wait()
            return b"", b"last phase"

        def kill(self) -> None:
            eof.set()
            raise ProcessLookupError("already exited")

    async def spawn(*args: object, **kwargs: object) -> ExitedHelper:
        return ExitedHelper()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    async with asyncio.timeout(2):
        task = asyncio.create_task(
            _run_process(["helper"], cwd=tmp_path, timeout_seconds=5.0 if cancel else 0.02)
        )
        await reading.wait()
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            with pytest.raises(UiTimeProcessTimeout) as caught:
                await task
            assert caught.value.stderr == b"last phase"


async def test_process_timeout_retains_diagnostics_written_before_deadline(tmp_path: Path) -> None:
    # A standalone Python child exercises pipe cancellation; this never opens CMO or UIA.
    with pytest.raises(UiTimeProcessTimeout) as caught:
        await _run_process(
            [
                sys.executable,
                "-c",
                "import sys,time; sys.stderr.write('phase before blocking\\n'); "
                "sys.stderr.flush(); time.sleep(60)",
            ],
            cwd=tmp_path,
            timeout_seconds=1.0,
        )
    assert b"phase before blocking" in caught.value.stderr


async def test_verified_pause_on_notice_does_not_invoke_pause_again(tmp_path: Path) -> None:
    process = _process(tmp_path)
    result = UiTimeProcessResult(
        returncode=1,
        stdout=json.dumps(
            {
                "ok": False,
                "code": "ACTION_NOT_OBSERVED",
                "message": "CMO paused again",
                "details": {"safety_pause_verified": True, "dialog": {"title": "Unit Lost"}},
            }
        ).encode(),
        stderr=b"",
    )
    runner = _Runner(result)
    controller = _controller(process, runner, _Inspector((process,), (process,)))
    with pytest.raises(BridgeError) as caught:
        await controller.resume()
    assert caught.value.details["safety_pause_verified"]
    assert caught.value.details["dialog"] == {"title": "Unit Lost"}
    assert len(runner.calls) == 1


@pytest.mark.parametrize("second", ["Second", "First"])
async def test_ui_acknowledgement_requires_this_exact_dialog(tmp_path: Path, second: str) -> None:
    process = _process(tmp_path)
    identifier = "1" * 64
    notice = {
        "id": identifier,
        "type": "message",
        "title": "2 new messages of type: Unit Lost",
        "text": "First",
        "message_count": 2,
        "allowed_action": "read_all_and_close",
    }
    payload = json.loads(_success(process).stdout)
    payload["dialog"] = notice
    reader = _Runner(UiTimeProcessResult(0, json.dumps(payload).encode(), b""))
    state = await _controller(process, reader, _Inspector((process,), (process,))).get_state()
    assert state.dialog and state.dialog.id == identifier and state.dialog.messages is None
    closed = {"ok": True, "closed": True, "dialog": {**notice, "messages": ["First", second]}}
    runner = _Runner(UiTimeProcessResult(0, json.dumps(closed).encode(), b""))
    controller = _controller(process, runner, _Inspector(*[(process,)] * 4))
    reply = await controller.acknowledge_dialog(identifier)
    assert reply.closed and reply.dialog.messages == ["First", second]
    cmd = runner.calls[0][0]
    assert cmd[cmd.index("-Action") + 1] == "acknowledge-dialog"
    assert cmd[cmd.index("-DialogId") + 1] == identifier
    with pytest.raises(BridgeError, match="different dialog"):
        await controller.acknowledge_dialog("2" * 64)


async def test_failed_1x_release_and_failed_safety_pause_report_unknown_run_state(
    tmp_path: Path,
) -> None:
    process = _process(tmp_path)
    inspector = _Inspector((process,), (process,))
    actions: list[str] = []

    async def runner(
        command: Sequence[str],
        *,
        cwd: Path,
        timeout_seconds: float,
    ) -> UiTimeProcessResult:
        del cwd, timeout_seconds
        actions.append(command[command.index("-Action") + 1])
        raise TimeoutError

    controller = UiTimeController(
        process.executable,
        process_inspector=inspector,
        runner=runner,
        powershell_executable="powershell.exe",
    )

    with pytest.raises(BridgeError) as caught:
        await controller.play_1x()

    assert caught.value.code is ErrorCode.STATE_CONFLICT
    assert "may still be running" in caught.value.message
    assert caught.value.details["action_may_have_applied"] is True
    assert caught.value.details["safety_pause_attempted"] is True
    assert caught.value.details["safety_pause_verified"] is False
    assert actions == ["play-1x", "pause"]


async def test_failed_high_rate_resume_uses_the_same_verified_safety_pause(
    tmp_path: Path,
) -> None:
    process = _process(tmp_path)
    inspector = _Inspector((process,), (process,), (process,))
    actions: list[str] = []

    async def runner(
        command: Sequence[str],
        *,
        cwd: Path,
        timeout_seconds: float,
    ) -> UiTimeProcessResult:
        del cwd, timeout_seconds
        action = command[command.index("-Action") + 1]
        actions.append(action)
        if action == "resume":
            raise TimeoutError
        return _success(process)

    controller = UiTimeController(
        process.executable,
        process_inspector=inspector,
        runner=runner,
        powershell_executable="powershell.exe",
    )

    with pytest.raises(BridgeError) as caught:
        await controller.resume(TimeRate.X15)

    assert caught.value.code is ErrorCode.REQUEST_TIMEOUT
    assert caught.value.details["safety_pause_verified"] is True
    assert actions == ["resume", "pause"]


@pytest.mark.skipif(os.name != "nt", reason="Windows process identity fallback")
def test_process_identity_without_path_still_checks_executable_and_start_time() -> None:
    """Use this PowerShell child's own PID, never inspect CMO or access the desktop."""
    powershell = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
    if powershell is None:
        pytest.skip("PowerShell is unavailable")
    helper = Path(__file__).parents[2] / "src/cmo_agent_bridge/host_assets/ui_time_controller.ps1"
    source = helper.read_text(encoding="utf-8")
    native = source.split('Add-Type @"\n', 1)[1].split("public static class CmoForegroundWindow", 1)[0]
    functions = source[source.index("function Get-CmoProcessIdentity"):source.index("function Get-UniqueControl")]
    script = (
        "$ErrorActionPreference='Stop'\n"
        + 'Add-Type @"\n' + native + '\n"@\n'
        + functions
        + r"""
        function Throw-UiFailure($Code, $Message, $Details) { throw $Code }
        $self = Get-Process -Id $PID
        $ProcessId = $PID
        $ExpectedExecutable = $self.Path
        $ExpectedCreateTimeUnixMs = ([DateTimeOffset]$self.StartTime).ToUnixTimeMilliseconds()
        $normal = Get-CmoProcessIdentity $self
        Update-TypeData -TypeName System.Diagnostics.Process -MemberType ScriptProperty `
            -MemberName Path -Value { $null } -Force
        $fallback = Get-CmoProcessIdentity $self
        if ($null -ne $self.Path -or $fallback.Executable -ne $normal.Executable -or
            $fallback.StartMs -ne $normal.StartMs) { throw 'Wrong fallback identity' }
        $null = Assert-ProcessIdentity
        foreach ($mode in 'time','path') {
            if ($mode -eq 'time') { $ExpectedCreateTimeUnixMs++ }
            else { $ExpectedCreateTimeUnixMs--; $ExpectedExecutable += '.wrong' }
            try { $null = Assert-ProcessIdentity; throw 'accepted wrong identity' }
            catch { if ($_.Exception.Message -ne 'PROCESS_IDENTITY_MISMATCH') { throw } }
        }
        [Console]::Out.Write('identity ok')
    """
    )
    result = subprocess.run(
        [powershell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        timeout=20,
        creationflags=subprocess.CREATE_NO_WINDOW,
        check=False,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert result.stdout == b"identity ok"


@pytest.mark.skipif(os.name != "nt", reason="Windows UI Automation main form selection")
def test_time_control_finds_game_form_when_windows_reports_same_process_popup() -> None:
    """Run the shipped resolver against fake top-level windows, without accessing a desktop."""
    powershell = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
    if powershell is None:
        pytest.skip("PowerShell is unavailable")
    helper = Path(__file__).parents[2] / "src/cmo_agent_bridge/host_assets/ui_time_controller.ps1"
    source = helper.read_text(encoding="utf-8")
    assert ".MainWindowHandle" not in source
    functions = source[
        source.index("function Resolve-CmoMainWindow") : source.index("function Get-StateClassification")
    ]
    script = (
        "$ErrorActionPreference='Stop'\nSet-StrictMode -Version Latest\n"
        "Add-Type -AssemblyName UIAutomationClient\nAdd-Type -AssemblyName UIAutomationTypes\n"
        + functions
        + r"""
        $ProcessId = 123
        $ExpectedCreateTimeUnixMs = 0
        function Write-Phase {}
        function Assert-ProcessIdentity { @{ MainWindowHandle = [IntPtr]22 } }
        function Get-CmoTopLevelWindows { $script:windows }
        function Read-CmoDialog { @{ type = "unknown" } }
        function Get-TimeControlRoot($Root) { $Root }
        function Throw-UiFailure($Code, $Message, $Details) { throw $Code }
        function Get-UniqueControl($Root, $AutomationId, $ControlType) {
            if ($AutomationId -ne "TimeComboBox" -or !$Root.combo) { throw 'NO_COMBO' }
            return $Root.combo
        }
        function Get-RunControl($Root) {
            if (!$Root.run) { throw 'NO_BUTTON' }
            return $Root.run
        }
        function Form($number, $id, $combo, $run) {
            $root = [pscustomobject]@{
                combo = $combo; run = $run
                Current = @{ Name = ""; IsEnabled = $true }
            }
            $root | Add-Member ScriptMethod FindFirst {
                param($scope, $condition)
                if ($condition.Value -ne 'TimeComboBox') { throw 'wrong search' }
                return $this.combo
            }
            @{ pid = 123; handle = [IntPtr]$number; native_handle = $number
               automation_id = $id; type = [Windows.Automation.ControlType]::Window
               framework = 'WinForm'; root = $root }
        }
        function ExpectError($code, $expected = 0) {
            try { $null = Get-WindowContext -ExpectedHandle $expected; throw 'unexpected success' }
            catch { if ($_.Exception.Message -ne $code) { throw } }
        }
        $popup = Form 22 "NewMessageForm" $null $null
        $game = Form 11 "MainForm" "15x" "PlayButton"
        $other = Form 33 "MainForm" "1x" "PauseButton"
        $other.pid = 456
        $windows = @($popup, $other, $game)
        $before = Get-WindowContext
        if ($before.handle -ne 11 -or $before.combo -ne '15x' -or
            $before.run_control -ne 'PlayButton') { throw 'selected a different window' }
        $popup.automation_id = $game.automation_id = ''
        $windows = @($game, $popup)
        $after = Get-WindowContext -ExpectedHandle $before.handle
        if ($after.handle -ne 11) { throw 'missed unnamed game form' }
        $game.root.Current.IsEnabled = $false
        ExpectError 'MODAL_WINDOW'
        $game.root.Current.IsEnabled = $true
        ExpectError 'WINDOW_IDENTITY_MISMATCH' 22
        $other.pid = 123
        $other.automation_id = ''
        $windows = @($other, $game)
        ExpectError 'WINDOW_AMBIGUOUS'
        $game.automation_id = $other.automation_id = 'MainForm'
        ExpectError 'WINDOW_AMBIGUOUS'
        $game.native_handle = 55
        $popup.type = [Windows.Automation.ControlType]::Pane
        $windows = @($popup, $game)
        ExpectError 'WINDOW_NOT_FOUND'
        $game.native_handle = 11
        $game.root.run = $null
        ExpectError 'NO_BUTTON'
        $game.root.combo = $null
        ExpectError 'NO_COMBO'
        [Console]::Out.Write('resolver ok')
    """
    )
    result = subprocess.run(
        [powershell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        timeout=15,
        creationflags=subprocess.CREATE_NO_WINDOW,
        check=False,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert result.stdout == b"resolver ok"


@pytest.mark.skipif(os.name != "nt", reason="Windows time transition snapshots")
def test_time_action_reports_observations_without_restarting_a_transition() -> None:
    """Run the shipped snapshot code with a fake toolbar; no game or desktop access."""
    powershell = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
    if powershell is None:
        pytest.skip("PowerShell is unavailable")
    source = (
        Path(__file__).parents[2] / "src/cmo_agent_bridge/host_assets/ui_time_controller.ps1"
    ).read_text(encoding="utf-8")
    snapshot = source[source.index("function Get-Snapshot") : source.index("function Wait-Original")]
    script = (
        "$ErrorActionPreference='Stop'\nSet-StrictMode -Version Latest\n"
        + snapshot
        + r"""
        $ProcessId = 123
        $Context = @{
            controls = 'toolbar'; run_control = 'toggle'; combo = 'combo'
            process = 123; root = @{Current=@{Name='test'}}; handle = [IntPtr]10
        }
        function Get-CmoProcessIdentity { @{ StartMs = 10; Executable = 'test' } }
        function Get-RunControl($Root) { if ($Root -ne 'toolbar') { throw 'wrong root' }; 'toggle' }
        function Get-RunState($RunControl) { $script:seen += 'state'; 'running' }
        function Get-RateCode($ComboBox) { $script:seen += 'rate'; 3 }
        function Wait-RunState($Root, $ExpectedState) {
            if ($Root -ne 'toolbar') { throw 'wrong state root' }
            $script:seen += "state:$ExpectedState"; 'paused'
        }
        function Wait-TimeRate($Root, $ExpectedRateCode) {
            if ($Root -ne 'toolbar') { throw 'wrong rate root' }
            $script:seen += "rate:$ExpectedRateCode"; 4
        }
        function Verify($Action, [int]$RateCode, $calls, $state, $rate) {
            $script:seen = @()
            $result = Get-Snapshot -Context $Context
            if (($script:seen -join ',') -ne $calls -or
                $result.state -ne $state -or $result.rate_code -ne $rate) {
                throw "Unexpected $Action $RateCode / $script:seen / $($result.state) $($result.rate_code)"
            }
        }
        Verify 'get' -1 'state,rate' 'running' 3
        Verify 'pause' -1 'state:paused,rate' 'paused' 3
        Verify 'resume' -1 'state:running,rate' 'paused' 3
        Verify 'resume' 5 'state:running,rate:5' 'paused' 4
        Verify 'set-rate' 1 'state,rate:1' 'running' 4
        Verify 'play-1x' -1 'state:running,rate:0' 'paused' 4
        [Console]::Out.Write('snapshot ok')
    """
    )
    result = subprocess.run(
        [powershell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        timeout=15,
        creationflags=subprocess.CREATE_NO_WINDOW,
        check=False,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert result.stdout == b"snapshot ok"


def test_packaged_helper_uses_semantic_controls_without_input_injection() -> None:
    script = (
        Path(__file__).parents[2]
        / "src"
        / "cmo_agent_bridge"
        / "host_assets"
        / "ui_time_controller.ps1"
    ).read_text(encoding="utf-8")

    for required in (
        "UIAutomationClient",
        "UIAutomationTypes",
        '"PlayButton"',
        '"PauseButton"',
        'AutomationId "PlayButtonAt1Time"',
        'AutomationId "TimeComboBox"',
        '"TimeItem1x"',
        '"TimeItem2x"',
        '"TimeItem5x"',
        '"TimeItem15x"',
        '"TimeItemTurbo"',
        '"TimeItemDoubleFlame"',
        "InvokePattern",
        "SelectionItemPattern",
        "ExpectedExecutable",
        "ExpectedCreateTimeUnixMs",
        'Code "MODAL_WINDOW"',
        "root.Current.IsEnabled",
        "GetForegroundWindow",
        "SetForegroundWindow",
        "TrySetForegroundWindowFromProcess",
    ):
        assert required in script
    dialogs = (
        Path(__file__).parents[2] / "src/cmo_agent_bridge/host_assets/CmoDialog.cs"
    ).read_text(encoding="utf-8")
    for forbidden in (
        "SendInput",
        "SendKeys",
        "mouse_event",
        "keybd_event",
        "Cursor.Position",
        "SetFocus()",
    ):
        assert forbidden not in script and forbidden not in dialogs
    for forbidden in ("SetForegroundWindow", "SetActiveWindow", ".SetFocus(", ".Invoke("):
        assert forbidden not in dialogs
    assert 'page.ToolbarButton(pid, "Close");' in dialogs
    assert 'ToolbarButton(pid, "Close + Resume")' not in dialogs
    assert "WindowPattern" not in dialogs


def test_packaged_helper_restores_only_from_cmo_with_detached_input_fallback() -> None:
    script = (
        Path(__file__).parents[2]
        / "src"
        / "cmo_agent_bridge"
        / "host_assets"
        / "ui_time_controller.ps1"
    ).read_text(encoding="utf-8")
    restore_start = script.index("function Restore-OriginalForeground")
    restore_end = script.index("$originalForeground = [IntPtr]::Zero")
    restore = script[restore_start:restore_end]

    for required in (
        "GetWindowThreadProcessId",
        "GetWindowProcessId",
        "GetCurrentThreadId",
        "IsWindowOwnedByProcess",
        "TrySetForegroundWindowFromProcess",
        "AttachThreadInput",
        "$currentProcessId -ne $ProcessId",
        "finally",
    ):
        assert required in script

    assert "$currentForeground -ne $CmoWindow" not in script
    assert restore.count("AttachThreadInput(") == 4
    assert restore.count("$false") >= 2
    assert restore.index("finally") < restore.rindex("$false")
    assert "AutomationElement]::FromHandle($OriginalForeground)" not in restore


def test_helper_read_and_rate_search_avoid_redundant_or_desktop_subtree_scans() -> None:
    script = (
        Path(__file__).parents[2] / "src/cmo_agent_bridge/host_assets/ui_time_controller.ps1"
    ).read_text(encoding="utf-8")
    assert "$verified = $context" in script
    assert 'if ($Action -eq "get")' in script
    assert "if ($matches.Count -eq 0)" in script
    assert "SelectionContainer" in script
    desktop_search = script[script.index("::RootElement.FindAll(") :]
    assert desktop_search.lstrip().startswith(
        "::RootElement.FindAll(\n                [Windows.Automation.TreeScope]::Children"
    )
    assert "[Console]::Error.Flush()" in script
    assert script.index('Write-Phase "select_rate"') < script.index(
        "([Windows.Automation.SelectionItemPattern]$selectionObject).Select()"
    )


@pytest.mark.skipif(os.name != "nt", reason="validates installed Windows UI Automation API")
def test_helper_compiles_against_uia_and_checks_message_navigation() -> None:
    """Exercise page checks and reflect UIA calls without creating UI or accessing CMO."""

    powershell = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
    if powershell is None:
        pytest.skip("PowerShell is unavailable")
    path = Path(__file__).parents[2] / "src/cmo_agent_bridge/host_assets/ui_time_controller.ps1"
    script = r"""
        $ErrorActionPreference = 'Stop'
        Add-Type -AssemblyName UIAutomationClient
        $tokens = $null
        $parseErrors = $null
        $ast = [System.Management.Automation.Language.Parser]::ParseFile(
            $env:CMO_UI_HELPER_TEST_PATH, [ref]$tokens, [ref]$parseErrors)
        if ($parseErrors.Count) { throw 'Helper contains PowerShell syntax errors' }
        # Compile through the shipped loader, including its assembly list, without running
        # the helper entry point or enumerating any desktop windows.
        Add-Type -AssemblyName UIAutomationTypes
        $loader = $ast.Find({ param($node)
            $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
            $node.Name -eq 'Import-DialogReader'
        }, $true)
        & $loader.Body.GetScriptBlock()
        if (![CmoDialog].GetMethod('Inspect') -or ![CmoDialog].GetMethod('Acknowledge')) {
            throw 'CMO dialog methods are missing'
        }
        # Exercise the actual page transition predicate without a live window.
        $flags = [Reflection.BindingFlags]'NonPublic, Instance'
        function Page([bool]$prev, [bool]$next, [string]$body) {
            $row = New-Object CmoDialog
            $row.allowed_action = 'read_all_and_close'
            $row.text = $body
            [CmoDialog].GetField('previous', $flags).SetValue($row, $prev)
            [CmoDialog].GetField('next', $flags).SetValue($row, $next)
            return $row
        }
        $first = Page $false $true 'same'
        $middle = Page $true $true 'same'
        $other = Page $true $true 'different'
        $last = Page $true $false 'same'
        $advanced = [CmoDialog].GetMethod('PageAdvanced', $flags)
        function Advanced($source, $target, $forward) {
            return $advanced.Invoke($source, @($target.PSObject.BaseObject, $forward))
        }
        if (!(Advanced $first $last $true) -or
            !(Advanced $last $first $false) -or
            !(Advanced $first $middle $true) -or
            !(Advanced $middle $last $true) -or
            !(Advanced $middle $other $true) -or
            (Advanced $middle $middle $true) -or
            (Advanced $first $first $true) -or
            (Advanced $last $first $true)) {
            throw 'CMO page transition not verified correctly'
        }
        # Two identical middle pages have identical buttons. The WebView
        # replaces its document; a missing runtime ID must not look like motion.
        $again = Page $true $true 'same'
        $doc = [CmoDialog].GetField('documentId', $flags)
        $doc.SetValue($middle, 'one')
        if ((Advanced $middle $again $true) -or (Advanced $again $middle $false)) {
            throw 'Transient missing document was treated as a new page'
        }
        $doc.SetValue($again, 'one')
        if ((Advanced $middle $again $true)) { throw 'Same document counted twice' }
        $doc.SetValue($again, 'two')
        if (!(Advanced $middle $again $true) -or !(Advanced $again $middle $false)) {
            throw 'New document with identical text and buttons was lost'
        }
        $last.allowed_action = $null
        if ((Advanced $first $last $true)) { throw 'Unreadable page accepted' }
        $calls = @($ast.FindAll({ param($node)
            $node -is [System.Management.Automation.Language.InvokeMemberExpressionAst] -and
            $node.Static -and $node.Member.Value -eq 'Compare'
        }, $true))
        $pairs = @($calls | ForEach-Object { $_.Arguments.Extent.Text -join ',' })
        foreach ($pair in '$Root,$parent', '$container,$ComboBox', '$window,$Root') {
            if ($pair -notin $pairs) { throw ('Missing UIA identity comparison: ' + $pair) }
        }
        foreach ($call in $calls) {
            $type = $call.Expression.TypeName.GetReflectionType()
            if ($null -eq $type) { throw 'Comparison declaring type was not found' }
            $method = $type.GetMethod('Compare', [type[]]@(
                [Windows.Automation.AutomationElement],
                [Windows.Automation.AutomationElement]))
            if ($null -eq $method -or -not $method.IsStatic -or
                $method.ReturnType -ne [bool] -or $call.Arguments.Count -ne 2) {
                throw ('Missing static bool Compare(AutomationElement, AutomationElement): ' + $type)
            }
        }
        [Console]::Out.Write('validated UIA comparison signatures')
    """
    result = subprocess.run(
        [powershell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
        env={**os.environ, "CMO_UI_HELPER_TEST_PATH": str(path)},
        capture_output=True,
        timeout=15,
        creationflags=subprocess.CREATE_NO_WINDOW,
        check=False,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert result.stdout == b"validated UIA comparison signatures"
