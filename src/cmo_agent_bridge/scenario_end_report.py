"""Read a ScenEnded snapshot locally, without polling or changing simulation time."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Literal, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from cmo_agent_bridge.operations.models import SideLossEntryResult
from cmo_agent_bridge.state.session_store import SessionRecord


class EndSideReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    side_guid: str
    side_name: str
    losses_available: bool
    losses: list[SideLossEntryResult]
    expenditures: list[SideLossEntryResult]
    score: int | None
    errors: list[str]


class EndScenarioState(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    guid: str
    title: str
    file_name: str
    player_side_guid: str | None
    current_time: str | None
    current_time_seconds: float | None


class ScenarioEndSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    format: Literal["cmo-agent-bridge/scenario-end/1"]
    scenario_lineage_id: UUID
    activation_id: UUID
    runtime_tag: str
    source: Literal["ScenEnded"]
    lifecycle: Literal["ended"]
    finality: Literal["scenario_end_event_snapshot"]
    termination_reason: None
    scoring_thresholds: None
    captured_at_utc: str | None
    scenario: EndScenarioState
    sides: list[EndSideReport]
    errors: list[str]
    complete: Literal[True]


class ScenarioEndReportResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    status: Literal["available", "partial", "unavailable"]
    requires_lua_poll: Literal[False] = False
    binding_basis: Literal["last_successful_handshake"] = "last_successful_handshake"
    live_scenario_identity_verified: Literal[False] = False
    snapshot: ScenarioEndSnapshot | None = None
    path: str | None = None
    file_modified_at_ms: int | None = None
    read_at_ms: int = Field(default_factory=lambda: time.time_ns() // 1_000_000)
    unavailable_reason: str | None = None
    warnings: list[str] = Field(default_factory=list)


def read_scenario_end_report(
    import_export: Path,
    session: SessionRecord | None,
) -> ScenarioEndReportResult:
    """Only select the bound activation; never guess by newest file or scenario title."""
    if session is None:
        return ScenarioEndReportResult(
            status="unavailable",
            unavailable_reason="no_successful_handshake",
        )
    stem = f"CMOAgentBridge_End_{session.activation_id}"
    failures: list[str] = []
    for suffix in (".json", ".inst"):
        path = import_export / (stem + suffix)
        try:
            with path.open("rb") as stream:
                raw = stream.read(8_000_001)
            if len(raw) > 8_000_000:
                raise ValueError("end report container exceeds 8 MB")
            if suffix == ".inst":
                outer: object = json.loads(raw)
                comments = (
                    cast(dict[str, object], outer).get("Comments")
                    if isinstance(outer, dict)
                    else None
                )
                if not isinstance(comments, str):
                    raise ValueError("end report has no Comments JSON")
                raw = comments.encode("utf-8")
            if len(raw) > 2_000_000:
                raise ValueError("end report payload exceeds 2 MB")
            snapshot = ScenarioEndSnapshot.model_validate_json(raw)
            if (
                snapshot.scenario_lineage_id != session.scenario_lineage_id
                or snapshot.activation_id != session.activation_id
                or snapshot.runtime_tag != session.runtime_snapshot.runtime_tag
            ):
                raise ValueError("end report does not match the bound session")
            if UUID(snapshot.scenario.guid) != snapshot.scenario_lineage_id:
                raise ValueError("end report contains a conflicting scenario GUID")
            side_ids = [side.side_guid.strip().casefold() for side in snapshot.sides]
            if any(not guid for guid in side_ids) or len(set(side_ids)) != len(side_ids):
                raise ValueError("end report contains empty or duplicate side GUIDs")
            modified = path.stat().st_mtime_ns // 1_000_000
        except FileNotFoundError:
            continue
        except (OSError, ValueError, ValidationError) as error:
            failures.append(f"{suffix}: {error}")
            continue
        partial = bool(
            snapshot.errors
            or any(
                side.errors or not side.losses_available or side.score is None
                for side in snapshot.sides
            )
        )
        return ScenarioEndReportResult(
            status="partial" if partial else "available",
            snapshot=snapshot,
            path=str(path),
            file_modified_at_ms=modified,
            warnings=[
                "Captured inside ScenEnded; later scenario-author end actions may change totals.",
                "This is the last handshake's run, not a fresh check of the currently loaded scenario.",
            ],
        )
    return ScenarioEndReportResult(
        status="unavailable",
        unavailable_reason="invalid_or_incomplete_capture" if failures else "no_end_capture",
        warnings=failures,
    )
