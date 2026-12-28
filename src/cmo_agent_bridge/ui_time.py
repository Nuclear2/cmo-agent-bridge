from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import time
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from importlib.resources import as_file, files
from pathlib import Path
from typing import Literal, Protocol, cast
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from cmo_agent_bridge.errors import BridgeError, ErrorCode
from cmo_agent_bridge.transports.file_bridge.process_guard import (
    CmoProcessInspector,
    ProcessInfo,
    PsutilCmoProcessInspector,
    require_single_instance,
    windows_paths_equal,
)


class UiDialog(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: str | None = Field(pattern=r"^[0-9a-f]{64}$")
    type: Literal["message", "scenario_end", "unknown"]
    title: str
    text: str | None
    message_count: int = Field(ge=0)
    allowed_action: Literal["close", "read_all_and_close", "ok"] | None
    messages: list[str] | None = None


class DialogAcknowledgement(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    closed: Literal[True]
    dialog: UiDialog


class SimulationRunState(StrEnum):
    PAUSED = "paused"
    RUNNING = "running"


class TimeRate(IntEnum):
    X1 = 0
    X2 = 1
    X5 = 2
    X15 = 3
    COARSE_1_SECOND = 4
    COARSE_5_SECONDS = 5

    # Backward-compatible aliases for callers that persisted the old names.  CMO's
    # flame controls may be labelled 30x/150x in the UI, but their effective speed
    # is CPU-driven unless high-simulation-speed synchronisation is enabled.
    X30 = COARSE_1_SECOND
    X150 = COARSE_5_SECONDS

    @property
    def multiplier(self) -> int | None:
        return (1, 2, 5, 15, None, None)[self.value]

    @property
    def coarse_slice_seconds(self) -> int | None:
        return (None, None, None, None, 1, 5)[self.value]


@dataclass(frozen=True, slots=True)
class UiTimeState:
    process: ProcessInfo
    state: SimulationRunState
    rate: TimeRate
    window_handle: int
    window_title: str
    dialog: UiDialog | None = None

    @property
    def multiplier(self) -> int | None:
        return self.rate.multiplier


@dataclass(frozen=True, slots=True)
class UiTimeProcessResult:
    returncode: int
    stdout: bytes
    stderr: bytes


class UiTimeProcessTimeout(TimeoutError):
    """A killed helper's diagnostic output, never evidence of a successful action."""

    def __init__(self, *, stderr: bytes) -> None:
        super().__init__("UI time helper exceeded its deadline")
        self.stderr = stderr


_TRACE_PREFIX = "CMO_UI_TIME_TRACE "


def _helper_diagnostics(stderr: bytes, *, trace_id: str) -> tuple[dict[str, object], str]:
    """Accept only this invocation's bounded phase records; preserve unexpected stderr."""

    latest: dict[str, object] = {}
    phases: list[dict[str, object]] = []
    unexpected: list[str] = []
    for line in stderr.decode("utf-8", errors="replace").splitlines():
        try:
            if not line.startswith(_TRACE_PREFIX):
                raise ValueError
            decoded = cast(object, json.loads(line[len(_TRACE_PREFIX) :]))
            if type(decoded) is not dict:
                raise ValueError
            record = cast(dict[str, object], decoded)
            if (
                set(record) != {"trace_id", "phase", "elapsed_seconds", "action_status"}
                or record["trace_id"] != trace_id
                or not isinstance(record["phase"], str)
                or type(record["elapsed_seconds"]) not in (int, float)
                or record["action_status"] not in ("not_attempted", "possibly_applied", "verified")
            ):
                raise ValueError
            latest = {
                "trace_id": record["trace_id"],
                "phase": record["phase"],
                "helper_elapsed_seconds": record["elapsed_seconds"],
                "action_status": record["action_status"],
            }
            phases.append(latest.copy())
        except (ValueError, TypeError):
            unexpected.append(line)
    if phases:
        latest["phase_history"] = phases[-64:]
    return latest, "\n".join(unexpected)


class UiTimeProcessRunner(Protocol):
    async def __call__(
        self,
        command: Sequence[str],
        *,
        cwd: Path,
        timeout_seconds: float,
    ) -> UiTimeProcessResult: ...


async def _run_process(
    command: Sequence[str],
    *,
    cwd: Path,
    timeout_seconds: float,
) -> UiTimeProcessResult:
    creationflags = cast(int, getattr(subprocess, "CREATE_NO_WINDOW", 0)) if os.name == "nt" else 0
    process = await asyncio.create_subprocess_exec(
        *command,
        cwd=str(cwd),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=creationflags,
    )
    # Shield the pipe reader so timeout cancellation does not discard already-read
    # phase records. The helper is still killed at the original deadline.
    communication = asyncio.create_task(process.communicate())
    try:
        stdout, stderr = await asyncio.wait_for(asyncio.shield(communication), timeout_seconds)
    except (TimeoutError, asyncio.CancelledError) as error:
        # The helper can exit between cancellation and kill while its pipes are
        # still draining. Do not replace the original signal with ProcessLookupError.
        with suppress(ProcessLookupError):
            process.kill()
        _stdout, stderr = await communication
        if isinstance(error, asyncio.CancelledError):
            raise
        raise UiTimeProcessTimeout(stderr=stderr) from error
    return UiTimeProcessResult(
        returncode=process.returncode if process.returncode is not None else -1,
        stdout=stdout,
        stderr=stderr,
    )


def _bridge_failure(
    message: str,
    *,
    details: dict[str, object] | None = None,
    cause: BaseException | None = None,
) -> BridgeError:
    error = BridgeError(ErrorCode.STATE_CONFLICT, message, details)
    if cause is not None:
        error.__cause__ = cause
    return error


def _require_exact_keys(
    payload: dict[str, object],
    expected: set[str],
    *,
    description: str,
) -> None:
    actual = set(payload)
    if actual != expected:
        raise _bridge_failure(
            f"{description} has an invalid shape",
            details={
                "missing": sorted(expected - actual),
                "unknown": sorted(actual - expected),
            },
        )


def _parse_error_payload(
    payload: dict[str, object], *, returncode: int, stderr: str
) -> BridgeError:
    _require_exact_keys(
        payload, {"ok", "code", "message", "details"}, description="UI helper error"
    )
    if payload["ok"] is not False:
        raise _bridge_failure(
            "UI helper returned a contradictory failure payload",
            details={"returncode": returncode},
        )
    code = payload["code"]
    message = payload["message"]
    details = payload["details"]
    if type(code) is not str or type(message) is not str or type(details) is not dict:
        raise _bridge_failure(
            "UI helper returned an invalid failure payload",
            details={"returncode": returncode},
        )
    merged = cast(dict[str, object], details).copy()
    merged.update({"helper_code": code, "returncode": returncode})
    if stderr:
        merged["stderr"] = stderr
    return _bridge_failure(f"CMO UI time control failed: {message}", details=merged)


def _parse_success_payload(payload: dict[str, object], process: ProcessInfo) -> UiTimeState:
    payload = payload.copy()
    raw_dialog = payload.pop("dialog", None)
    _require_exact_keys(
        payload,
        {
            "ok",
            "pid",
            "process_start_time_unix_ms",
            "executable",
            "window_handle",
            "window_title",
            "state",
            "rate_code",
            "rate_multiplier",
        },
        description="UI helper result",
    )
    if payload["ok"] is not True:
        raise _bridge_failure("UI helper returned a contradictory success payload")

    pid = payload["pid"]
    start_ms = payload["process_start_time_unix_ms"]
    executable = payload["executable"]
    window_handle = payload["window_handle"]
    window_title = payload["window_title"]
    state_value = payload["state"]
    rate_code = payload["rate_code"]
    rate_multiplier = payload["rate_multiplier"]
    scalar_types_are_valid = (
        type(pid) is int
        and type(start_ms) is int
        and type(executable) is str
        and type(window_handle) is int
        and type(window_title) is str
        and type(state_value) is str
        and type(rate_code) is int
        and type(rate_multiplier) is int
    )
    if not scalar_types_are_valid:
        raise _bridge_failure("UI helper result contains invalid field types")

    expected_start_ms = int(process.create_time * 1000)
    if (
        pid != process.pid
        or start_ms != expected_start_ms
        or not windows_paths_equal(Path(cast(str, executable)), process.executable)
    ):
        raise _bridge_failure(
            "UI helper acted on a different CMO process identity",
            details={
                "expected_pid": process.pid,
                "observed_pid": pid,
                "expected_start_time_unix_ms": expected_start_ms,
                "observed_start_time_unix_ms": start_ms,
            },
        )
    if cast(int, window_handle) <= 0:
        raise _bridge_failure("UI helper returned an invalid CMO window handle")

    try:
        state = SimulationRunState(cast(str, state_value))
        rate = TimeRate(cast(int, rate_code))
    except ValueError as error:
        raise _bridge_failure("UI helper returned an unknown simulation state or rate", cause=error)
    # The helper preserves legacy UI label values (30/150) for the two flame
    # controls so it can identify older CMO builds.  Those labels are not a
    # guarantee of effective simulation speed and are deliberately not exposed
    # as multipliers by ``UiTimeState``.
    helper_multiplier = (1, 2, 5, 15, 30, 150)[rate.value]
    if helper_multiplier != rate_multiplier:
        raise _bridge_failure(
            "UI helper returned contradictory time-compression values",
            details={"rate_code": rate.value, "rate_multiplier": rate_multiplier},
        )
    try:
        dialog = UiDialog.model_validate(raw_dialog) if raw_dialog is not None else None
    except ValidationError as error:
        raise _bridge_failure("CMO UI helper returned an invalid dialog", cause=error)
    return UiTimeState(
        process=process,
        state=state,
        rate=rate,
        window_handle=cast(int, window_handle),
        window_title=cast(str, window_title),
        dialog=dialog,
    )


class UiTimeController:
    """Control CMO's host UI through exact Windows UI Automation identities."""

    def __init__(
        self,
        command_exe: Path,
        *,
        process_inspector: CmoProcessInspector | None = None,
        runner: UiTimeProcessRunner | None = None,
        powershell_executable: str | None = None,
        timeout_seconds: float = 15.0,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self._command_exe = Path(command_exe)
        self._process_inspector = process_inspector or PsutilCmoProcessInspector()
        self._runner = runner or _run_process
        self._powershell_executable = powershell_executable
        self._timeout_seconds = timeout_seconds
        self._lock = asyncio.Lock()

    async def get_state(self) -> UiTimeState:
        return await self._execute("get")

    async def acknowledge_dialog(self, dialog_id: str) -> DialogAcknowledgement:
        async with self._lock:
            payload, _ = await self._call_helper("acknowledge-dialog", dialog_id=dialog_id)
            try:
                result = DialogAcknowledgement.model_validate(
                    {k: v for k, v in payload.items() if k != "ok"}
                )
            except ValidationError as error:
                raise _bridge_failure("Invalid CMO dialog acknowledgement", cause=error)
            if result.dialog.id != dialog_id or not result.dialog.allowed_action:
                raise _bridge_failure("CMO returned a different dialog acknowledgement")
            return result

    async def pause(self) -> UiTimeState:
        return await self._execute("pause")

    async def resume(self, rate: TimeRate | None = None) -> UiTimeState:
        if rate is TimeRate.X1:
            return await self.play_1x()
        return await self._execute_running_transition("resume", rate=rate)

    async def set_rate(self, rate: TimeRate) -> UiTimeState:
        return await self._execute("set-rate", rate=rate)

    async def play_1x(self) -> UiTimeState:
        """Ensure the simulation is running at 1x through PlayButtonAt1Time."""

        return await self._execute_running_transition("play-1x")

    async def _execute_running_transition(
        self,
        action: str,
        *,
        rate: TimeRate | None = None,
    ) -> UiTimeState:
        async with self._lock:
            try:
                return await self._execute_unlocked(action, rate=rate)
            except asyncio.CancelledError:
                cleanup = asyncio.create_task(self._execute_unlocked("pause"))
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    try:
                        await cleanup
                    except Exception:
                        pass
                except Exception:
                    pass
                raise
            except Exception as error:
                # The desktop helper can observe a new notice immediately after Play.
                # Do not invoke Pause a second time, or lose the notice to a modal error.
                if isinstance(error, BridgeError) and (
                    error.details.get("safety_pause_verified") is True
                    or error.details.get("helper_code") in ("DIALOG_PENDING", "MODAL_WINDOW")
                ):
                    raise
                try:
                    paused = await self._execute_unlocked("pause")
                except Exception as pause_error:
                    raise _bridge_failure(
                        "CMO may still be running after a failed transition to running",
                        details={
                            "action_may_have_applied": True,
                            "safety_pause_attempted": True,
                            "safety_pause_verified": False,
                            "original_error": str(error),
                            "safety_pause_error": str(pause_error),
                        },
                        cause=error,
                    )
                if isinstance(error, BridgeError):
                    details = error.details.copy()
                    if paused.dialog:
                        details["dialog"] = paused.dialog.model_dump(mode="json")
                    details.update(
                        {
                            "action_may_have_applied": True,
                            "safety_pause_attempted": True,
                            "safety_pause_verified": True,
                        }
                    )
                    raise BridgeError(error.code, error.message, details) from error
                raise

    async def _execute(self, action: str, *, rate: TimeRate | None = None) -> UiTimeState:
        async with self._lock:
            return await self._execute_unlocked(action, rate=rate)

    async def _execute_unlocked(
        self,
        action: str,
        *,
        rate: TimeRate | None = None,
    ) -> UiTimeState:
        payload, process = await self._call_helper(action, rate=rate)
        return _parse_success_payload(payload, process)

    async def _call_helper(
        self, action: str, *, rate: TimeRate | None = None, dialog_id: str | None = None
    ) -> tuple[dict[str, object], ProcessInfo]:
        started_at = time.monotonic()
        trace_id = uuid4().hex
        process = require_single_instance(self._process_inspector, self._command_exe)
        powershell = self._powershell_executable or shutil.which("powershell.exe")
        powershell = powershell or shutil.which("pwsh.exe")
        powershell = powershell or shutil.which("powershell") or shutil.which("pwsh")
        if powershell is None:
            raise _bridge_failure("PowerShell is unavailable on this Windows host")

        script = files("cmo_agent_bridge.host_assets").joinpath("ui_time_controller.ps1")
        arguments = [
            powershell,
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
        ]
        try:
            with as_file(script) as script_path:
                command = [
                    *arguments,
                    str(script_path),
                    "-ProcessId",
                    str(process.pid),
                    "-ExpectedExecutable",
                    str(process.executable),
                    "-ExpectedCreateTimeUnixMs",
                    str(int(process.create_time * 1000)),
                    "-Action",
                    action,
                    "-TraceId",
                    trace_id,
                ]
                if rate is not None:
                    command.extend(("-RateCode", str(rate.value)))
                if dialog_id is not None:
                    command.extend(("-DialogId", dialog_id))
                result = await self._runner(
                    command,
                    cwd=process.executable.parent,
                    timeout_seconds=self._timeout_seconds,
                )
        except TimeoutError as error:
            diagnostics, unexpected_stderr = _helper_diagnostics(
                error.stderr if isinstance(error, UiTimeProcessTimeout) else b"",
                trace_id=trace_id,
            )
            details: dict[str, object] = {
                "action": action,
                "timeout_seconds": self._timeout_seconds,
                "trace_id": trace_id,
                "phase": "helper_start",
                "elapsed_seconds": time.monotonic() - started_at,
                # A helper without a phase record might already have acted.
                "action_status": "not_attempted" if action == "get" else "possibly_applied",
            }
            details.update(diagnostics)
            details["action_may_have_applied"] = (
                action != "get" and details["action_status"] != "not_attempted"
            )
            if unexpected_stderr:
                details["stderr"] = unexpected_stderr
            raise BridgeError(
                ErrorCode.REQUEST_TIMEOUT,
                "CMO UI time control timed out",
                details,
            ) from error
        except OSError as error:
            raise _bridge_failure(
                "PowerShell could not run the CMO UI time helper",
                details={"action": action},
                cause=error,
            )

        replacement = require_single_instance(self._process_inspector, self._command_exe)
        if replacement != process:
            raise _bridge_failure(
                "CMO process identity changed during UI time control",
                details={
                    "original_pid": process.pid,
                    "replacement_pid": replacement.pid,
                    "original_create_time": process.create_time,
                    "replacement_create_time": replacement.create_time,
                },
            )

        diagnostics, stderr = _helper_diagnostics(result.stderr, trace_id=trace_id)
        try:
            decoded = cast(object, json.loads(result.stdout.decode("utf-8-sig")))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise _bridge_failure(
                "CMO UI time helper returned invalid JSON",
                details={"returncode": result.returncode, "stderr": stderr},
                cause=error,
            )
        if type(decoded) is not dict:
            raise _bridge_failure(
                "CMO UI time helper returned a non-object payload",
                details={"returncode": result.returncode},
            )
        payload = cast(dict[str, object], decoded)
        if result.returncode != 0 or payload.get("ok") is not True:
            error = _parse_error_payload(payload, returncode=result.returncode, stderr=stderr)
            details = {**diagnostics, **error.details, "trace_id": trace_id, "action": action}
            raise BridgeError(error.code, error.message, details) from error
        if stderr:
            raise _bridge_failure(
                "CMO UI time helper wrote unexpected diagnostic output",
                details={"stderr": stderr},
            )
        return payload, process
