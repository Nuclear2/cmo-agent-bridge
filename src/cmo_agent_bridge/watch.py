"""A watch runs only for the duration of one MCP invocation; never a background order."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from time import monotonic
from typing import Literal, TYPE_CHECKING, Self, TypeAlias

from pydantic import Field, model_validator

from cmo_agent_bridge.errors import BridgeError, ErrorCode
from cmo_agent_bridge.mission_control import (
    Change,
    EventKind,
    Observations,
    SituationDelta,
    compare,
)
from cmo_agent_bridge.operations.observations import ObservationArgs, ObservationResult
from cmo_agent_bridge.operations.observations import WorkflowId as Id
from cmo_agent_bridge.operations.planning import Contract
from cmo_agent_bridge.ui_time import UiDialog

if TYPE_CHECKING:
    from cmo_agent_bridge.mcp_server import McpApplicationPort


class WatchCondition(Contract):
    type: EventKind | Literal["scenario_message", "scenario_ended"]
    guid: Id | None = Field(default=None, description="Optional object GUID for this change.")
    contains: str | None = Field(
        default=None,
        min_length=1,
        max_length=160,
        description="Only scenario_message: case-insensitive literal substring of native text.",
    )

    @model_validator(mode="after")
    def validate_filter(self) -> Self:
        if self.type != "scenario_message" and self.contains is not None:
            raise ValueError("Only scenario_message accepts contains")
        if self.type in {"scenario_message", "scenario_ended", "score_changed"} and self.guid:
            raise ValueError("This condition takes no object GUID")
        return self


class WatchMessage(Contract):
    entry_id: str
    scenario_time: str
    side_name: str | None
    text: str
    truncated: bool


StopReason: TypeAlias = Literal[
    "matched",
    "simulation_limit",
    "wall_timeout",
    "paused",
    "modal",
    "scenario_ended",
    "end_report_available",
    "scope_incomplete",
    "session_changed",
    "read_error",
]


class WatchResult(Contract):
    reason: StopReason
    dialog: UiDialog | None = None
    elapsed_seconds: float
    simulation_seconds: float | None = Field(
        description="Sampled simulation time since the supplied checkpoint or first sample."
    )
    simulation_overshoot_seconds: float | None = Field(
        description="Sampled seconds beyond the requested simulation budget, if known."
    )
    samples: int
    matched: list[Change] = Field(
        description="Matching state changes only. A message-only match leaves this empty."
    )
    messages: list[WatchMessage] = Field(
        description="Matching native messages only; these can be newer than the last sample."
    )
    message_cursor: str | None = Field(
        description="Resume scanning after all inspected messages, including filtered-out ones."
    )
    log_replay_cursor: str | None = Field(
        description=(
            "Start of this watch's log scan. Pass to cmo_message_log_read for full visible "
            "history from this point. Keep an independent log cursor across multiple watches."
        )
    )
    filtered_message_count: int = Field(
        ge=0, description="Visible messages skipped by the watch's text filter in this call."
    )
    delta: SituationDelta | None
    pause_attempted: bool
    pause_verified: bool | None
    warnings: list[str]


ReadSample: TypeAlias = Callable[[ObservationArgs], Awaitable[ObservationResult]]


def watch_scope(
    cache: Observations,
    cursor: str | None,
    missions: list[str] | None,
    units: list[str] | None,
    conditions: list[WatchCondition],
) -> tuple[ObservationArgs, ObservationResult | None]:
    scope, prior = cache.resolve(cursor, missions, units)
    selected = list(scope.unit_guids)
    focused = list(scope.mission_guids)
    for condition in conditions:
        guid = condition.guid
        if condition.type.startswith("unit_") and guid and guid not in selected:
            if prior is None or not any(u.guid == guid for u in prior.units):
                selected.append(guid)
        if (
            condition.type in ("coverage_changed", "mission_status_changed")
            and guid
            and guid not in focused
            and not (prior and not focused and condition.type == "mission_status_changed")
        ):
            focused.append(guid)
    if not focused and any(c.type == "coverage_changed" for c in conditions):
        raise BridgeError(ErrorCode.INVALID_ARGUMENT, "coverage_changed needs a mission focus")
    if not selected and not focused and any(c.type.startswith("unit_") for c in conditions):
        raise BridgeError(
            ErrorCode.INVALID_ARGUMENT,
            "Unit watches require unit_guids, mission_guids, or a condition GUID",
        )
    if focused and any(c.type in ("mission_added", "mission_removed") for c in conditions):
        raise BridgeError(
            ErrorCode.INVALID_ARGUMENT, "Mission list changes require an unfiltered mission list"
        )
    return cache.resolve(cursor, focused, selected)


async def watch(
    application: McpApplicationPort,
    cache: Observations,
    read: ReadSample,
    *,
    conditions: list[WatchCondition],
    cursor: str | None,
    mission_guids: list[str] | None,
    unit_guids: list[str] | None,
    message_cursor: str | None,
    max_simulation_seconds: int,
    timeout_seconds: float,
    poll_interval_seconds: float,
    pause_on_match: bool,
) -> WatchResult:
    scope, previous = watch_scope(cache, cursor, mission_guids, unit_guids, conditions)
    message_filters = [c for c in conditions if c.type == "scenario_message"]
    if message_cursor and not message_filters:
        raise BridgeError(ErrorCode.INVALID_ARGUMENT, "message_cursor requires scenario_message")
    start = monotonic()
    origin = previous
    changes: list[Change] = []
    seen: list[Change] = []
    messages: list[WatchMessage] = []
    log_replay_cursor = message_cursor
    filtered_message_count = 0
    warnings: list[str] = []
    samples = 0
    simulation_seconds: float | None = None
    change_count = 0
    pause_verified: bool | None = None

    async def ended() -> bool:
        end = await application.scenario_end_report_get()
        if end.snapshot is None:
            return False
        if previous is not None and (
            end.snapshot.scenario.guid.casefold() != previous.scenario_guid.casefold()
            or str(end.snapshot.activation_id) != previous.activation_id
            or end.snapshot.scenario.player_side_guid not in (None, previous.side_guid)
        ):
            raise BridgeError(
                ErrorCode.SCENARIO_CHANGED,
                "Bound end report does not match the observation session",
            )
        return True

    async def read_messages(side: str) -> None:
        nonlocal message_cursor, log_replay_cursor, filtered_message_count
        # Drain filtered pages without paying for an extra Lua exchange per page.
        # Each page is a bounded native log read. Keep the cursor at the last
        # returned page so a caller can continue even at the wall deadline.
        while True:
            batch = await application.message_log_read(
                side_name=side, cursor=message_cursor, page_size=25, include_unscoped=True
            )
            # A cursorless read uses start="now": its empty page establishes the first
            # forward cursor. Keep that position even across multiple filtered pages.
            if log_replay_cursor is None:
                log_replay_cursor = batch.next_cursor
            message_cursor = batch.next_cursor
            for note in batch.warnings:
                if note not in warnings:
                    warnings.append(note)
            for item in batch.items:
                if any(
                    not c.contains or c.contains.casefold() in item.text.casefold()
                    for c in message_filters
                ):
                    messages.append(
                        WatchMessage(
                            entry_id=item.entry_id,
                            scenario_time=item.scenario_time,
                            side_name=item.side_name,
                            text=item.text,
                            truncated=item.truncated,
                        )
                    )
                else:
                    filtered_message_count += 1
            if messages or not batch.has_more:
                return
            await asyncio.sleep(0)

    async def poll() -> StopReason:
        nonlocal origin, previous, samples, simulation_seconds, change_count
        while True:
            if await ended():
                return "scenario_ended" if previous else "end_report_available"
            try:
                sample = await read(scope)
            except BridgeError as error:
                if error.code in (
                    ErrorCode.SCENARIO_NOT_ADVANCING,
                    ErrorCode.REQUEST_TIMEOUT,
                    ErrorCode.BRIDGE_UNRESPONSIVE,
                ):
                    if await ended():
                        return "scenario_ended" if previous else "end_report_available"
                    if previous and message_filters and message_cursor:
                        try:
                            await read_messages(previous.side_name)
                        except BridgeError as log_error:
                            warnings.append(f"Native log: {log_error.message}")
                raise
            samples += 1
            fresh = compare(previous, sample) if previous else []
            if origin is None:
                origin = sample
            previous = sample
            if sample.time_seconds is not None and origin.time_seconds is not None:
                simulation_seconds = sample.time_seconds - origin.time_seconds
            changes.extend(fresh[: max(0, 100 - len(changes))])
            change_count += len(fresh)
            for change in fresh:
                if any(
                    c.type == change.type and (not c.guid or c.guid == change.guid)
                    for c in conditions
                ):
                    seen.append(change)
            if message_filters and not seen:
                await read_messages(sample.side_name)
            if seen or messages:
                return "matched"
            if simulation_seconds is not None and simulation_seconds >= max_simulation_seconds:
                return "simulation_limit"
            if _incomplete(conditions, sample):
                warnings.append(
                    "A watched section is incomplete; narrow the selection before continuing."
                )
                return "scope_incomplete"
            await asyncio.sleep(poll_interval_seconds)

    reason: StopReason
    dialog: UiDialog | None = None
    try:
        async with asyncio.timeout(timeout_seconds):
            reason = await poll()
    except TimeoutError:
        reason = "wall_timeout"
    except BridgeError as error:
        warnings.append(f"{error.code.value}: {error.message}")
        if error.code == ErrorCode.SCENARIO_NOT_ADVANCING:
            if error.details.get("dialog"):
                dialog = UiDialog.model_validate(error.details["dialog"])
            reason = "modal" if error.details.get("observed_state") == "unknown_modal" else "paused"
        elif error.code in (ErrorCode.SCENARIO_CHANGED, ErrorCode.ACTIVATION_MISMATCH):
            reason = "session_changed"
        else:
            reason = "read_error"
    attempted = pause_on_match and reason == "matched"
    if attempted:
        try:
            pause = await application.time_set(state="paused")
            pause_verified = pause.after.state == "paused"
            dialog = pause.after.dialog
        except BridgeError as error:
            pause_verified = False
            if error.details.get("dialog"):
                dialog = UiDialog.model_validate(error.details["dialog"])
            warnings.append(f"Pause not verified: {error.message}")
    delta = None
    if previous and samples and reason != "session_changed":
        delta = cache.record(
            scope, origin if (cursor or samples > 1) else None, previous, changes=changes
        )
        if change_count > len(changes):
            delta = delta.model_copy(
                update={"change_count": change_count, "truncated": [*delta.truncated, "changes"]}
            )
    if len(seen) > 100:
        warnings.append("Only the first 100 matched changes are shown")
    if filtered_message_count:
        warnings.append(
            "message_cursor advanced past filtered messages; use log_replay_cursor with "
            "cmo_message_log_read to see the full player-visible log from this watch."
        )
    return WatchResult(
        reason=reason,
        dialog=dialog,
        elapsed_seconds=round(monotonic() - start, 3),
        simulation_seconds=simulation_seconds,
        simulation_overshoot_seconds=(
            max(0.0, simulation_seconds - max_simulation_seconds)
            if simulation_seconds is not None
            else None
        ),
        samples=samples,
        matched=seen[:100],
        messages=messages,
        message_cursor=message_cursor,
        log_replay_cursor=log_replay_cursor,
        filtered_message_count=filtered_message_count,
        delta=delta,
        pause_attempted=attempted,
        pause_verified=pause_verified,
        warnings=warnings,
    )


def _incomplete(conditions: list[WatchCondition], sample: ObservationResult) -> bool:
    if sample.time_seconds is None:
        return True
    sections = set(sample.truncated + sample.unavailable)
    for condition in conditions:
        kind = condition.type
        if "contact" in kind and "contacts" in sections:
            return True
        if (kind.startswith("unit_") or kind == "coverage_changed") and sections.intersection(
            {"missions", "units", "assignments"}
        ):
            return True
        if kind.startswith("mission_") and "missions" in sections:
            return True
        if kind == "score_changed" and "score" in sections:
            return True
    return False
