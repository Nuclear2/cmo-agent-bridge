from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, cast
from uuid import UUID

import pytest
import jsonschema  # pyright: ignore[reportMissingTypeStubs]
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import CallToolResult, TextContent
from pydantic import ConfigDict, JsonValue, TypeAdapter, ValidationError

from cmo_agent_bridge.application.models import InvocationOutcome
from cmo_agent_bridge.application.queue_models import (
    ActiveQueueQuarantineBarrier,
    CancelQueuedOperationResult,
    QueueSummary,
    QueueWaitResult,
    QueuedOperationList,
    QueuedOperationReceipt,
    QueuedOperationState,
    QueuedOperationStatus,
)
from cmo_agent_bridge.operations.kinds import OperationClass
from cmo_agent_bridge.mcp_runtime import (
    McpBridgeDiagnostic,
    McpBridgePrepareResult,
    McpSimulationPulseResult,
    McpTimeSetResult,
    McpTimeState,
)
from cmo_agent_bridge import __version__
from cmo_agent_bridge.mcp_server import create_mcp_server
from cmo_agent_bridge.scenario_context import SavedFileQuery, SavedScenarioResult
from cmo_agent_bridge.scenario_end_report import ScenarioEndReportResult
from cmo_agent_bridge.message_log import MessageLogReadResult, MessageLogStatusResult
from cmo_agent_bridge.operations.models import (
    DoctrineGetArgs,
    DoctrineSetArgs,
    DoctrineWraGetArgs,
    DoctrineWraSetArgs,
    ScenarioContextResult,
)
from cmo_agent_bridge.state.models import HostRequestState
from cmo_agent_bridge.ui_time import DialogAcknowledgement, SimulationRunState


_ERROR_ADAPTER: TypeAdapter[dict[str, JsonValue]] = TypeAdapter(
    dict[str, JsonValue],
    config=ConfigDict(strict=True),
)


@dataclass(frozen=True, slots=True)
class _Call:
    operation: str
    arguments: dict[str, JsonValue]
    confirmation_token: str | None


class _FakeApplication:
    def __init__(self, outcomes: Mapping[str, InvocationOutcome]) -> None:
        self._outcomes = dict(outcomes)
        self.calls: list[_Call] = []
        self.submissions: list[_Call] = []
        self._submitted: dict[UUID, QueuedOperationStatus] = {}
        self.worker_start_count = 0
        self.worker_stop_count = 0
        self.message_log_reads: list[dict[str, object]] = []
        self.queue_list_calls: list[
            tuple[int | None, frozenset[QueuedOperationState] | None, int | None]
        ] = []
        self.time_state = McpTimeState(
            state=SimulationRunState.PAUSED,
            rate_code=3,
            multiplier=15,
            process_pid=123,
            process_create_time=1.0,
            window_handle=456,
            window_title="CMO",
        )

    async def start_queue_worker(self) -> None:
        self.worker_start_count += 1

    async def stop_queue_worker(self) -> None:
        self.worker_stop_count += 1

    async def execute(
        self,
        operation: str,
        arguments: Mapping[str, JsonValue],
        *,
        confirmation_token: str | None = None,
    ) -> InvocationOutcome:
        self.calls.append(_Call(operation, dict(arguments), confirmation_token))
        return self._outcomes[operation]

    async def submit(
        self,
        operation: str,
        arguments: Mapping[str, JsonValue],
    ) -> QueuedOperationReceipt:
        call = _Call(operation, dict(arguments), None)
        self.calls.append(call)
        self.submissions.append(call)
        sequence = len(self._submitted) + 1
        request_id = UUID(int=sequence)
        status = QueuedOperationStatus(
            request_id=request_id,
            operation=operation,
            sequence=sequence,
            state=QueuedOperationState.QUEUED,
            submitted_at_ms=0,
        )
        self._submitted[request_id] = status
        return QueuedOperationReceipt(
            request_id=request_id,
            operation=operation,
            sequence=sequence,
            state=QueuedOperationState.QUEUED,
            submitted_at_ms=0,
        )

    async def queue_get(self, request_id: UUID) -> QueuedOperationStatus:
        return self._submitted[request_id]

    async def queue_wait(self, request_id: UUID, timeout_seconds: float) -> QueueWaitResult:
        del timeout_seconds
        return QueueWaitResult(operation=await self.queue_get(request_id), timed_out=True)

    async def queue_list(
        self,
        limit: int | None = 50,
        *,
        states: frozenset[QueuedOperationState] | None = None,
        cursor: int | None = None,
    ) -> QueuedOperationList:
        self.queue_list_calls.append((limit, states, cursor))
        items = tuple(
            item
            for item in reversed(self._submitted.values())
            if (states is None or item.state in states)
            and (cursor is None or item.sequence < cursor)
        )
        page = items if limit is None else items[:limit]
        return QueuedOperationList(
            items=page,
            next_cursor=page[-1].sequence if limit is not None and len(items) > limit else None,
        )

    async def queue_cancel(self, request_id: UUID) -> CancelQueuedOperationResult:
        status = self._submitted[request_id]
        return CancelQueuedOperationResult(operation=status, cancelled=False)

    async def queue_summary(self, game_root: str | None = None) -> QueueSummary:
        return QueueSummary(
            queued=len(self._submitted),
            active=0,
            completed=0,
            rejected=0,
            quarantined=0,
            cancelled=0,
            barrier_active=True,
            active_barriers=(
                ActiveQueueQuarantineBarrier(
                    request_id=UUID("00000000-0000-0000-0000-000000000999"),
                    operation="doctrine.set",
                    operation_class=OperationClass.MUTATION,
                    host_request_state=HostRequestState.QUARANTINED,
                    queue_state=None,
                    source="host_only",
                    sequence=None,
                ),
            ),
        )

    async def diagnose(self) -> McpBridgeDiagnostic:
        return McpBridgeDiagnostic(
            runtime_state="ready",
            ready=True,
            bridge_version="0.1.2",
            runtime_tag="0_1_2-" + "a" * 64,
            config_path="config.toml",
            game_root="CMO",
            dispatcher_path="dispatcher.lua",
            inbox_path="request.lua",
            poll_path="poll.lua",
            lua_action="return true",
            error_code=None,
            error_message=None,
            required_next_action="Call cmo_bridge_status.",
        )

    async def prepare(
        self,
        *,
        game_root: str | None = None,
        replace_saved_game_root: bool = False,
    ) -> McpBridgePrepareResult:
        del game_root, replace_saved_game_root
        return McpBridgePrepareResult(
            ready=True,
            bridge_version="0.1.2",
            runtime_tag="0_1_2-" + "a" * 64,
            game_root="CMO",
            dispatcher_path="dispatcher.lua",
            inbox_path="request.lua",
            poll_path="poll.lua",
            lua_action="return true",
            next_step="Call cmo_bridge_status.",
        )

    async def scenario_file_get(
        self,
        scenario_path: str,
        page: SavedFileQuery,
        *,
        game_root: str | None = None,
    ) -> SavedScenarioResult:
        raise AssertionError("Unexpected saved scenario call")

    async def scenario_context_get(self) -> ScenarioContextResult:
        return ScenarioContextResult.model_validate(_scenario_context_result())

    async def scenario_end_report_get(self) -> ScenarioEndReportResult:
        return ScenarioEndReportResult(status="unavailable", unavailable_reason="no_end_capture")

    async def message_log_status(self) -> MessageLogStatusResult:
        return MessageLogStatusResult(
            state="ready",
            available=True,
            process_pid=123,
            process_create_time=1.0,
            session_lineage_id=UUID("11111111-1111-4111-8111-111111111111"),
            session_activation_id=UUID("22222222-2222-4222-8222-222222222222"),
            session_validated_at_ms=100,
            native_logging_enabled=True,
            log_path="C:\\CMO\\Logs\\2026-07-18_23.09.25.txt",
            log_size_bytes=100,
            log_modified_time=2.0,
            candidate_count=1,
            next_step="Open a cursor.",
        )

    async def message_log_read(
        self,
        *,
        side_name: str,
        cursor: str | None = None,
        start: Literal["now", "recent"] = "now",
        page_size: int = 50,
        include_unscoped: bool = True,
        include_raw: bool = False,
    ) -> MessageLogReadResult:
        self.message_log_reads.append(
            {
                "side_name": side_name,
                "cursor": cursor,
                "start": start,
                "page_size": page_size,
                "include_unscoped": include_unscoped,
                "include_raw": include_raw,
            }
        )
        return MessageLogReadResult(
            process_pid=123,
            process_create_time=1.0,
            session_lineage_id=UUID("11111111-1111-4111-8111-111111111111"),
            session_activation_id=UUID("22222222-2222-4222-8222-222222222222"),
            side_name=side_name,
            log_path="C:\\CMO\\Logs\\2026-07-18_23.09.25.txt",
            items=(),
            next_cursor="ml1.cursor",
            has_more=False,
            pending_partial_record=False,
            history_truncated=False,
            pre_session_history_may_be_included=start == "recent",
            suppressed_other_side=0,
            suppressed_unscoped=0,
            scan_start_offset=100,
            read_through_offset=100,
            snapshot_size_bytes=100,
            limited_by=None,
        )

    async def time_get_state(self) -> McpTimeState:
        return self.time_state

    async def pause_for_watch(self) -> McpTimeState:
        return (await self.time_set(state="paused")).after

    async def dialog_acknowledge(self, dialog_id: str) -> DialogAcknowledgement:
        dialog = self.time_state.dialog
        assert dialog and dialog.id == dialog_id
        return DialogAcknowledgement(closed=True, dialog=dialog)

    async def time_set(
        self,
        *,
        state: Literal["paused", "running"],
        rate_code: int | None = None,
    ) -> McpTimeSetResult:
        before = self.time_state
        code = before.rate_code if rate_code is None else rate_code
        assert code is not None
        self.time_state = before.model_copy(
            update={
                "state": SimulationRunState(state),
                "rate_code": code,
                "multiplier": (1, 2, 5, 15, 30, 150)[code],
            }
        )
        return McpTimeSetResult(
            before=before,
            after=self.time_state,
            changed=before != self.time_state,
        )

    async def simulation_pulse(
        self,
        *,
        request_ids: tuple[UUID, ...] = (),
        handshake: bool = False,
        accept_lineage_id: str | None = None,
        timeout_seconds: float = 10.0,
    ) -> McpSimulationPulseResult:
        del accept_lineage_id, handshake, timeout_seconds
        return McpSimulationPulseResult(
            ok=True,
            released=True,
            before=self.time_state,
            after=self.time_state,
            requests=tuple(self._submitted[item] for item in request_ids),
            handshake=None,
            timed_out=False,
            final_pause_verified=True,
            prior_rate_restored=True,
            work_error=None,
            pause_error=None,
            rate_restore_error=None,
            elapsed_seconds=0.1,
        )


def _success(result: JsonValue) -> InvocationOutcome:
    return InvocationOutcome(
        protocol="cmo-agent-bridge/1",
        request_id=None,
        ok=True,
        result=result,
        error=None,
    )


def _failure(error: dict[str, JsonValue]) -> InvocationOutcome:
    return InvocationOutcome(
        protocol="cmo-agent-bridge/1",
        request_id=None,
        ok=False,
        result=None,
        error=error,
    )


def _status_result() -> dict[str, JsonValue]:
    asset_sha256 = "b" * 64
    return {
        "protocol": "cmo-agent-bridge/1",
        "runtime_version": "0.1.0",
        "runtime_tag": f"0_1_0-{asset_sha256}",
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
        "poll_interval_seconds": 5,
        "safe_payload_bytes": 65_536,
        "verified_ledger_entries": 32,
        "effective_ledger_capacity": 32,
    }


def _scenario_result() -> dict[str, JsonValue]:
    return {
        "guid": "SCENARIO-1",
        "title": "J-36 vs F-35",
        "file_name": "test.scen",
        "file_name_path": "C:\\CMO\\Scenarios",
        "current_time": "2026/5/22 17:03:05",
        "current_time_seconds": 1_779_469_385.0,
        "start_time": "2026/5/22 16:58:49",
        "start_time_seconds": 1_779_469_129.0,
        "duration": "1.00:00:00",
        "duration_seconds": 86_400.0,
        "complexity": 1,
        "difficulty": 2,
        "setting": "Pacific",
        "database": "DB3K_517.db3",
        "save_version": "Command: Modern Operations Build 1868",
        "started": True,
        "player_side_guid": "SIDE-BLUE",
        "time_compression": 1.0,
        "campaign_score": 0,
    }


def _scenario_context_result() -> dict[str, JsonValue]:
    return {
        "status": "available",
        "scenario_guid": "SCENARIO-1",
        "title": "J-36 vs F-35",
        "player_side_guid": "SIDE-BLUE",
        "player_side_name": "PLAAF",
        "scenario_file": "C:\\CMO\\Scenarios\\test.scen",
        "scenario_description": "Defend the airbase.",
        "side_briefing": "Destroy all hostile fighters.",
        "scoring_thresholds": {
            "major_defeat": -100,
            "minor_defeat": -50,
            "average": 0,
            "minor_victory": 50,
            "major_victory": 100,
        },
        "description_truncated": False,
        "briefing_truncated": False,
        "saved_snapshot": True,
        "warnings": [],
    }


def _side_list_result() -> dict[str, JsonValue]:
    return {
        "items": [
            {
                "guid": "SIDE-1",
                "name": "PLAAF",
                "awareness": "AutoSideID",
                "proficiency": "Regular",
                "computer_controlled_only": False,
                "unit_count": 71,
                "contact_count": 1,
                "mission_count": 1,
            }
        ],
        "next_cursor": "1",
    }


def _side_losses_result() -> dict[str, JsonValue]:
    return {
        "side_guid": "SIDE-1",
        "side_name": "PLAAF",
        "losses": [
            {
                "type": "Aircraft",
                "dbid": 6611,
                "name": "J-36",
                "count": 2,
                "is_custom": False,
            }
        ],
        "expenditures": [
            {
                "type": "Weapon",
                "dbid": 2001,
                "name": "PL-XX",
                "count": 8,
                "is_custom": False,
            }
        ],
    }


def _unit_result() -> dict[str, JsonValue]:
    return {
        "guid": "UNIT-1",
        "dbid": 6611,
        "name": "J-36 #1",
        "side_name": "PLAAF",
        "type": "Aircraft",
        "subtype": "Fighter",
        "category": "Fighter",
        "class_name": "J-36",
        "latitude": 23.1,
        "longitude": 121.2,
        "altitude": 10_000.0,
        "speed": 480.0,
        "heading": 90.0,
        "throttle": "Cruise",
        "proficiency": "Regular",
        "fuel_state": "None",
        "weapon_state": "None",
        "unit_state": "Unassigned",
        "operating": True,
        "mission_guid": "MISSION-1",
        "mission_name": "CAP",
        "loadout_dbid": 12345,
    }


def _unit_list_result() -> dict[str, JsonValue]:
    return {"items": [_unit_result()], "next_cursor": "1"}


def _unit_catalog_result() -> dict[str, JsonValue]:
    return {
        "side_guid": "SIDE-1",
        "side_name": "PLAAF",
        "total_count": 1,
        "items": [{"guid": "UNIT-1", "name": "J-36 #1", "type": "Aircraft"}],
        "next_cursor": None,
    }


def _unit_overview_result() -> dict[str, JsonValue]:
    return {
        "side_guid": "SIDE-1",
        "side_name": "PLAAF",
        "item_count": 1,
        "text": "--- CMO UNIT BEGIN ---\nGUID: UNIT-1\nNATIVE:\nunit { type = 'Aircraft' }",
        "next_cursor": "uc1.cursor",
    }


def _unit_operational_status_batch_result() -> dict[str, JsonValue]:
    return {
        "items": [
            {
                "unit_guid": "UNIT-1",
                "name": "J-36 #1",
                "type": "Aircraft",
                "latitude": 23.1,
                "longitude": 121.2,
                "altitude": 10_000.0,
                "speed": 480.0,
                "heading": 90.0,
                "operating": True,
                "condition": "Airborne",
                "unit_state": "OnPatrol",
                "fuel_state": "None",
                "weapon_state": "None",
                "mission_guid": "MISSION-1",
                "mission_name": "CAP",
                "loadout_dbid": 12345,
            }
        ]
    }


def _unit_set_result() -> dict[str, JsonValue]:
    return {
        "unit_guid": "UNIT-1",
        "name": "J-36 Lead",
        "speed": 500.0,
        "altitude": 11_000.0,
        "heading": 95.0,
        "course": [
            {
                "latitude": 24.0,
                "longitude": 122.0,
                "altitude": 12_000.0,
            }
        ],
    }


def _unit_assign_mission_result() -> dict[str, JsonValue]:
    return {
        "unit_guid": "UNIT-1",
        "mission_guid": "MISSION-1",
        "escort": True,
    }


def _unit_combat_status_result() -> dict[str, JsonValue]:
    return {
        "unit_guid": "UNIT-1",
        "operating": True,
        "destroyed": False,
        "sinking": False,
        "condition": "Airborne",
        "condition_code": "AIRBORNE",
        "unit_state": "On mission",
        "fuel_state": "None",
        "weapon_state": "None",
        "ready_time_seconds": 0.0,
        "airborne_time_seconds": 600.0,
        "loadout_dbid": 12345,
        "damage": {
            "dp": 100.0,
            "start_dp": 100.0,
            "dp_percent": 0.0,
            "dp_percent_now": 0.0,
            "fires": "None",
            "flood": "None",
        },
        "fuels": [
            {
                "type_code": 1001,
                "name": "JP-8",
                "current": 7_500.0,
                "max": 10_000.0,
                "percent": 75.0,
            }
        ],
        "target_contact_guid": "CONTACT-1",
        "firing_at_contact_guids": ["CONTACT-1"],
        "fired_on_by_unit_guids": ["UNIT-ENEMY-1"],
        "targeted_by_unit_guids": ["UNIT-ENEMY-1"],
    }


def _unit_loadout_result() -> dict[str, JsonValue]:
    return {
        "unit_guid": "UNIT-1",
        "loadout_dbid": 12345,
        "name": "Air Superiority",
        "ready_time_seconds": 1_800.0,
        "weapons": [
            {
                "guid": "WEAPON-RECORD-1",
                "dbid": 2001,
                "name": "AAM",
                "type_code": 200,
                "current": 4,
                "max_capacity": 6,
                "default": 6,
            }
        ],
    }


def _unit_engagement_options_result() -> dict[str, JsonValue]:
    return {
        "attacker_unit_guid": "UNIT-1",
        "contact_guid": "CONTACT-1",
        "contact_name": "Bogey #1",
        "contact_type": "Air",
        "contact_type_code": 0,
        "target_domain": "air",
        "horizontal_range_nm": 45.0,
        "slant_range_nm": 45.1,
        "requested_quantity": 2,
        "weapon_dbid": 2001,
        "mount_dbid": None,
        "options": [
            {
                "weapon_dbid": 2001,
                "weapon_name": "AAM",
                "weapon_type_code": 200,
                "requested_quantity": 2,
                "available_quantity": 4,
                "quantity_sufficient": True,
                "sources": [
                    {
                        "source": "loadout",
                        "mount_guid": None,
                        "mount_dbid": None,
                        "mount_name": None,
                        "mount_status": None,
                        "quantity": 4,
                        "available": True,
                    }
                ],
                "nominal_min_range_nm": 2.0,
                "nominal_max_range_nm": 100.0,
                "valid_target_types": ["Aircraft"],
                "range_status": "within_nominal_range",
                "assessment": "appears_possible",
                "limitations": [],
            }
        ],
        "limitations": ["Not a complete firing solution."],
    }


def _unit_command_result(command: str) -> dict[str, JsonValue]:
    return {
        "unit_guid": "UNIT-1",
        "command": command,
        "accepted": True,
        "operating": True,
        "condition": "Command accepted",
        "condition_code": "COMMAND_ACCEPTED",
        "unit_state": "Tasked",
    }


def _unit_attack_contact_result() -> dict[str, JsonValue]:
    return {
        "attacker_unit_guid": "UNIT-1",
        "contact_guid": "CONTACT-1",
        "mode": "manual_weapon",
        "accepted": True,
        "primary_target_contact_guid": "CONTACT-1",
        "firing_at_contact_guids": ["CONTACT-1"],
        "targeted_by_attacker": True,
    }


def _contact_list_result() -> dict[str, JsonValue]:
    return {
        "items": [
            {
                "guid": "CONTACT-1",
                "name": "Bogey #1",
                "observer_side_guid": "SIDE-1",
                "type": "Air",
                "type_description": "Aircraft",
                "classification": "KnownClass",
                "posture": "Hostile",
                "latitude": 24.1,
                "longitude": 122.2,
                "altitude": 9_000.0,
                "speed": 450.0,
                "heading": 270.0,
                "actual_unit_guid": None,
                "actual_unit_dbid": None,
            }
        ],
        "next_cursor": None,
    }


def _mission_result() -> dict[str, JsonValue]:
    return {
        "guid": "MISSION-1",
        "name": "CAP",
        "side_name": "PLAAF",
        "mission_class": "patrol",
        "mission_class_string": "Patrol",
        "category": "mission",
        "parent_task_pool_guid": None,
        "package_guids": [],
        "active": True,
        "start_time": None,
        "end_time": None,
        "assigned_unit_guids": ["UNIT-1"],
        "target_guids": [],
        "patrol_type": "aaw",
        "strike_type": None,
        "reference_point_guids": ["RP-1", "RP-2", "RP-3", "RP-4"],
        "prosecution_zone_reference_point_guids": None,
        "destination_guid": None,
        "flight_size": 2,
        "use_flight_size": True,
        "minimum_aircraft_required": 2,
        "on_station": 1,
        "one_time_only": None,
        "preplanned_only": None,
        "one_third_rule": True,
    }


def _mission_list_result() -> dict[str, JsonValue]:
    return {"items": [_mission_result()], "next_cursor": None}


def _reference_point_result() -> dict[str, JsonValue]:
    return {
        "guid": "RP-1",
        "name": "Northwest",
        "side_guid": "SIDE-1",
        "latitude": 24.0,
        "longitude": 122.0,
        "relative_to_type": None,
        "relative_to_guid": None,
        "relative_bearing_deg": None,
        "relative_distance_nm": None,
        "bearing_type": None,
    }


def _reference_point_list_result() -> dict[str, JsonValue]:
    return {"items": [_reference_point_result()], "next_cursor": None}


def _doctrine_result() -> dict[str, JsonValue]:
    return {
        "scope": "mission",
        "target_guid": "MISSION-1",
        "actual": True,
        "weapon_control_air": "Tight",
        "weapon_control_surface": "Hold",
        "weapon_control_subsurface": "Hold",
        "weapon_control_land": "Hold",
        "nuclear_use": False,
        "refuel_unrep": "Always_ExceptTankersRefuellingTankers",
        "radar": "Passive",
        "sonar": "Passive",
        "oecm": "Passive",
    }


def _unit_add_result() -> dict[str, JsonValue]:
    return {
        "unit_guid": "UNIT-2",
        "name": "J-36 #2",
        "side_guid": "SIDE-1",
        "dbid": 6611,
        "latitude": 23.2,
        "longitude": 121.3,
    }


def _mission_create_result() -> dict[str, JsonValue]:
    return {
        "mission_guid": "MISSION-2",
        "name": "North CAP",
        "side_guid": "SIDE-1",
        "mission_class": "patrol",
        "subtype": "aaw",
        "category": "mission",
        "parent_task_pool_guid": None,
        "active": False,
    }


def _mission_update_result() -> dict[str, JsonValue]:
    return {
        "mission_guid": "MISSION-2",
        "name": "North CAP",
        "active": True,
        "start_time": None,
        "end_time": None,
        "flight_size": 2,
        "use_flight_size": True,
        "minimum_aircraft_required": 2,
        "on_station": 1,
        "one_time_only": None,
        "preplanned_only": None,
        "one_third_rule": False,
        "reference_point_guids": ["RP-1", "RP-2", "RP-3", "RP-4"],
        "prosecution_zone_reference_point_guids": ["RP-5", "RP-6", "RP-7"],
    }


def _doctrine_set_result() -> dict[str, JsonValue]:
    return {
        "scope": "mission",
        "target_guid": "MISSION-2",
        "weapon_control_air": None,
        "weapon_control_surface": None,
        "weapon_control_subsurface": None,
        "weapon_control_land": None,
        "nuclear_use": None,
        "refuel_unrep": None,
    }


def _emcon_set_result() -> dict[str, JsonValue]:
    return {
        "scope": "mission",
        "target_guid": "MISSION-2",
        "inherit": True,
        "radar": None,
        "sonar": None,
        "oecm": None,
    }


def _unit_unassign_mission_result() -> dict[str, JsonValue]:
    return {
        "unit_guid": "UNIT-1",
        "mission_guid": None,
        "escort": False,
    }


def _mission_target_add_result() -> dict[str, JsonValue]:
    return {
        "mission_guid": "MISSION-2",
        "target_guid": "CONTACT-1",
        "assigned": True,
        "target_guids": ["CONTACT-1"],
    }


def _mission_target_remove_result() -> dict[str, JsonValue]:
    return {
        "mission_guid": "MISSION-2",
        "target_guid": "CONTACT-1",
        "assigned": False,
        "target_guids": [],
    }


def _score_result() -> dict[str, JsonValue]:
    return {"side": "PLAAF", "score": 100}


def _time_compression_result() -> dict[str, JsonValue]:
    return {"code": 2, "observed_time_compression": 5.0, "accepted": True}


def _side_posture_result() -> dict[str, JsonValue]:
    return {"side_a_guid": "SIDE-1", "side_b_guid": "SIDE-2", "posture": "H"}


def _contact_detail_result() -> dict[str, JsonValue]:
    items = cast(list[JsonValue], _contact_list_result()["items"])
    contact = cast(dict[str, JsonValue], items[0])
    return {
        **contact,
        "age_seconds": 45.0,
        "area_of_uncertainty": [{"latitude": 24.0, "longitude": 122.0}],
        "detection_by": {
            "radar": 5.0,
            "esm": 10.0,
        },
        "emissions": [
            {
                "name": "Fire-control radar",
                "age_seconds": 8.0,
                "solid": True,
                "sensor_dbid": 4001,
                "sensor_name": "Radar",
                "sensor_type": "Radar",
                "sensor_role": "FireControl",
                "sensor_max_range_nm": 120.0,
            }
        ],
        "last_detections": [
            {
                "detector_guid": "UNIT-1",
                "detect_sensor_guid": "SENSOR-1",
                "age_seconds": 5.0,
                "range_nm": 80.0,
            },
            {"detector_guid": "FORMER-UNIT?", "age_seconds": 62.0},
        ],
        "potential_matches": [
            {
                "dbid": 9001,
                "name": "Fighter",
                "category": "Aircraft",
                "type": "Fighter",
                "subtype": 1,
            }
        ],
        "bda": {"fires": "None", "structural": "Light"},
        "missile_defence": None,
        "detected_by_side_guid": "SIDE-1",
        "observer_side_guid_shared": None,
        "observer_posture": "H",
        "marked_as_decoy": False,
        "filter_out": False,
        "targeted_by_unit_guids": ["UNIT-1"],
        "fired_on_by_unit_guids": ["UNIT-1"],
        "firing_at_contact_guids": [],
    }


def _contact_weapon_allocations_result() -> dict[str, JsonValue]:
    return {
        "contact_guid": "CONTACT-1",
        "allocations": [
            {
                "shooter_guid": "UNIT-1",
                "quantity_assigned": 2,
                "weapon_dbid": 2001,
                "weapon_name": "AAM",
                "target_guid": "CONTACT-1",
                "quantity_fired": 1,
            }
        ],
    }


def _unit_inventory_result() -> dict[str, JsonValue]:
    return {
        "unit_guid": "UNIT-1",
        "sensors": [
            {
                "guid": "SENSOR-1",
                "dbid": 4001,
                "name": "Radar",
                "max_range_nm": 120.0,
                "active": True,
                "status": "Operational",
                "role": "Search",
                "type": "Radar",
            }
        ],
        "mounts": [
            {
                "guid": "MOUNT-1",
                "dbid": 3001,
                "name": "Launcher",
                "status": "Operational",
                "status_readable": "Operational",
                "rate_of_fire": 2.0,
                "capacity": 8,
                "weapons": [
                    {
                        "guid": "MOUNT-WEAPON-1",
                        "dbid": 2001,
                        "name": "AAM",
                        "type_code": 200,
                        "current": 6,
                        "max_capacity": 8,
                        "default": 8,
                    }
                ],
            }
        ],
        "magazines": [
            {
                "guid": "MAG-1",
                "dbid": 5001,
                "name": "Main Magazine",
                "status": "Operational",
                "status_readable": "Operational",
                "is_aviation_magazine": False,
                "capacity": 100,
                "weapons": [
                    {
                        "guid": "MAG-WEAPON-1",
                        "dbid": 2001,
                        "name": "AAM",
                        "type_code": 200,
                        "current": 40,
                        "max_capacity": 60,
                        "default": 60,
                    }
                ],
            }
        ],
        "cargo": [
            {
                "guid": "CARGO-1",
                "object_type": 1,
                "storage_type": "Internal",
                "dbid": 6001,
                "name": "Supplies",
                "status": "Ready",
                "status_readable": "Ready",
                "quantity": 2,
                "area": 10.0,
                "crew": 0,
                "mass": 5.0,
                "required_size": 2.0,
                "container_cargo": False,
            }
        ],
    }


def _unit_sensor_set_result() -> dict[str, JsonValue]:
    return {
        "unit_guid": "UNIT-1",
        "sensor_guid": "SENSOR-1",
        "active": True,
        "obey_emcon": False,
    }


def _unit_cargo_transfer_result() -> dict[str, JsonValue]:
    return {
        "from_unit_guid": "UNIT-1",
        "to_unit_guid": "UNIT-2",
        "command": "transfer",
        "accepted": True,
    }


def _unit_cargo_unload_result() -> dict[str, JsonValue]:
    return {"unit_guid": "UNIT-2", "command": "unload", "accepted": True}


def _mission_cargo_update_result() -> dict[str, JsonValue]:
    return {
        "mission_guid": "MISSION-2",
        "action": "assign",
        "assigned_cargo": [{"object_type": 1, "dbid": 6001, "guid": "CARGO-1", "quantity": 1}],
    }


def _doctrine_wra_result() -> dict[str, JsonValue]:
    return {
        "scope": "mission",
        "target_guid": "MISSION-2",
        "level": "Mission",
        "target_type": "Air_Contact_Unknown_Type",
        "entries": [
            {
                "weapon_dbid": 2001,
                "weapon_name": "AAM",
                "weapons_per_salvo": 2,
                "shooters_per_salvo": 1,
                "firing_range": "75ofmax",
                "self_defence_range": "max",
            }
        ],
    }


def _special_action_list_result() -> dict[str, JsonValue]:
    return {
        "items": [
            {
                "guid": "ACTION-1",
                "name": "Request reinforcements",
                "description": "Request available reinforcements.",
                "active": True,
                "repeatable": False,
            }
        ]
    }


def _special_action_execute_result() -> dict[str, JsonValue]:
    return {
        "action_guid": "ACTION-1",
        "name": "Request reinforcements",
        "accepted": True,
        "active": False,
        "repeatable": False,
    }


def _structured_result(value: object) -> dict[str, JsonValue]:
    assert isinstance(value, tuple)
    pair = cast(tuple[object, ...], value)
    assert len(pair) == 2
    content, structured = pair
    assert isinstance(content, list)
    assert isinstance(structured, dict)
    return cast(dict[str, JsonValue], structured)


def _assert_queued_result(value: object, operation: str) -> None:
    result = _structured_result(value)
    assert result["operation"] == operation
    assert result["state"] == "queued"
    assert isinstance(result["request_id"], str)


@pytest.mark.asyncio
async def test_server_lifespan_starts_and_stops_durable_queue_worker() -> None:
    application = _FakeApplication({})
    server = create_mcp_server(application)
    lifespan = server.settings.lifespan
    assert lifespan is not None

    async with lifespan(server):
        assert application.worker_start_count == 1
        assert application.worker_stop_count == 0

    assert application.worker_stop_count == 1


@pytest.mark.asyncio
async def test_terrain_tools_are_callable_ordered_reads_and_publish_bounds() -> None:
    point: dict[str, JsonValue] = {"latitude": -12.0, "longitude": 52.0}
    sample: dict[str, JsonValue] = {
        **point,
        "elevation_m": -45.0,
        "is_land": False,
        "slope": None,
        "cover_text": "Water",
        "cover_value": 0,
        "classification_reason": "water land-cover",
    }
    ids = ["水" * 42 + "ab", "a"]
    inputs: dict[str, JsonValue] = {"items": [dict(point, query_id=q) for q in ids]}
    output: dict[str, JsonValue] = {"items": [dict(sample, query_id=q) for q in ids]}
    app = _FakeApplication({"terrain.point": _success(sample), "terrain.batch": _success(output)})
    server = create_mcp_server(app)
    tools = {t.name: t for t in await server.list_tools()}
    for name in ("cmo_terrain_point", "cmo_terrain_batch"):
        tool = tools[name]
        assert tool.annotations is not None and tool.annotations.readOnlyHint is True
        assert tool.outputSchema is not None
    bounds = tools["cmo_terrain_batch"].inputSchema["properties"]["items"]
    assert (bounds["minItems"], bounds["maxItems"]) == (1, 100)
    assert _structured_result(await server.call_tool("cmo_terrain_point", point)) == sample
    assert _structured_result(await server.call_tool("cmo_terrain_batch", inputs)) == output
    invalid: tuple[tuple[str, dict[str, JsonValue]], ...] = (
        ("cmo_terrain_point", {"latitude": 90.1, "longitude": 52}),
        ("cmo_terrain_batch", {"items": []}),
        ("cmo_terrain_batch", {"items": [dict(point, query_id="水" * 43)]}),
    )
    for name, args in invalid:
        with pytest.raises(ToolError):
            await server.call_tool(name, args)
    assert app.calls == [
        _Call("terrain.point", point, None),
        _Call("terrain.batch", inputs, None),
    ]
    assert not app.submissions


@pytest.mark.asyncio
async def test_server_exposes_local_tools_with_operation_annotations() -> None:
    server = create_mcp_server(_FakeApplication({}))
    init = server._mcp_server.create_initialization_options()  # pyright: ignore[reportPrivateUsage]
    assert init.server_version == __version__
    assert "cmo_scenario_file_get" in (server.instructions or "")

    tools = await server.list_tools()
    tools_by_name = {tool.name: tool for tool in tools}

    assert set(tools_by_name) == {
        "cmo_bridge_diagnose",
        "cmo_bridge_prepare",
        "cmo_bridge_status",
        "cmo_message_log_status",
        "cmo_message_log_read",
        "cmo_time_get_state",
        "cmo_dialog_acknowledge",
        "cmo_time_set",
        "cmo_simulation_pulse",
        "cmo_request_get",
        "cmo_request_wait",
        "cmo_request_list",
        "cmo_request_cancel",
        "cmo_queue_status",
        "cmo_scenario_get",
        "cmo_terrain_point",
        "cmo_terrain_batch",
        "cmo_editor_object_get",
        "cmo_editor_object_delete_preview",
        "cmo_editor_object_delete_confirm",
        "cmo_unit_editor_get",
        "cmo_unit_initial_set",
        "cmo_unit_host",
        "cmo_formation_get",
        "cmo_formation_set",
        "cmo_mission_flight_waypoint_edit",
        "cmo_zone_list",
        "cmo_zone_add",
        "cmo_zone_update",
        "cmo_editor_fields_get",
        "cmo_operation_get",
        "cmo_operation_set",
        "cmo_mission_planner_set",
        "cmo_unit_mission_queue_get",
        "cmo_unit_mission_queue_set",
        "cmo_scenario_file_get",
        "cmo_situation_get",
        "cmo_plan_preview",
        "cmo_plan_apply",
        "cmo_mission_execution_get",
        "cmo_mission_snapshot",
        "cmo_situation_delta",
        "cmo_watch",
        "cmo_end_capture_ensure",
        "cmo_scenario_context_get",
        "cmo_scenario_end_report_get",
        "cmo_scenario_time_compression_set",
        "cmo_side_list",
        "cmo_side_losses_get",
        "cmo_side_posture_get",
        "cmo_unit_list",
        "cmo_unit_catalog",
        "cmo_unit_overview",
        "cmo_unit_get",
        "cmo_unit_combat_status_get",
        "cmo_unit_operational_status_batch",
        "cmo_unit_loadout_get",
        "cmo_unit_engagement_options_get",
        "cmo_unit_inventory_get",
        "cmo_unit_sensor_set",
        "cmo_unit_magazine_adjust",
        "cmo_unit_mount_reload_adjust",
        "cmo_unit_set",
        "cmo_unit_assign_mission",
        "cmo_unit_loadout_set",
        "cmo_unit_launch",
        "cmo_unit_rtb",
        "cmo_unit_refuel",
        "cmo_unit_cargo_transfer",
        "cmo_unit_cargo_unload",
        "cmo_unit_attack_contact",
        "cmo_contact_list",
        "cmo_contact_get",
        "cmo_contact_posture_set",
        "cmo_contact_weapon_allocations_get",
        "cmo_mission_list",
        "cmo_mission_get",
        "cmo_reference_point_list",
        "cmo_reference_point_add",
        "cmo_reference_point_update",
        "cmo_doctrine_get",
        "cmo_unit_add",
        "cmo_unit_unassign_mission",
        "cmo_mission_create",
        "cmo_mission_update",
        "cmo_mission_air_refueling_update",
        "cmo_mission_flight_plan_list",
        "cmo_mission_flight_plan_create",
        "cmo_mission_target_add",
        "cmo_mission_target_remove",
        "cmo_mission_cargo_update",
        "cmo_doctrine_set",
        "cmo_doctrine_wra_get",
        "cmo_doctrine_wra_set",
        "cmo_emcon_set",
        "cmo_special_action_list",
        "cmo_special_action_execute",
        "cmo_score_get",
        "cmo_scenario_weather_get",
        "cmo_scenario_weather_set",
        "cmo_scenario_title_set",
        "cmo_scenario_timeline_set",
        "cmo_side_add",
        "cmo_side_options_set",
        "cmo_side_posture_set",
        "cmo_score_set",
        "cmo_event_list",
        "cmo_event_get",
        "cmo_event_set",
        "cmo_event_component_set",
        "cmo_event_component_link",
        "cmo_special_action_create",
        "cmo_special_action_update",
        "cmo_unit_delete_preview",
        "cmo_unit_delete_confirm",
        "cmo_mission_delete_preview",
        "cmo_mission_delete_confirm",
    }
    mutation_tools = {
        "cmo_plan_apply",
        "cmo_watch",
        "cmo_editor_object_delete_confirm",
        "cmo_unit_initial_set",
        "cmo_unit_host",
        "cmo_formation_set",
        "cmo_mission_flight_waypoint_edit",
        "cmo_zone_add",
        "cmo_zone_update",
        "cmo_operation_set",
        "cmo_mission_planner_set",
        "cmo_unit_mission_queue_set",
        "cmo_end_capture_ensure",
        "cmo_bridge_prepare",
        "cmo_dialog_acknowledge",
        "cmo_time_set",
        "cmo_simulation_pulse",
        "cmo_request_cancel",
        "cmo_scenario_time_compression_set",
        "cmo_unit_sensor_set",
        "cmo_unit_magazine_adjust",
        "cmo_unit_mount_reload_adjust",
        "cmo_unit_set",
        "cmo_unit_assign_mission",
        "cmo_unit_loadout_set",
        "cmo_unit_launch",
        "cmo_unit_rtb",
        "cmo_unit_refuel",
        "cmo_unit_cargo_transfer",
        "cmo_unit_cargo_unload",
        "cmo_unit_attack_contact",
        "cmo_contact_posture_set",
        "cmo_unit_add",
        "cmo_unit_unassign_mission",
        "cmo_reference_point_add",
        "cmo_reference_point_update",
        "cmo_mission_create",
        "cmo_mission_update",
        "cmo_mission_air_refueling_update",
        "cmo_mission_flight_plan_create",
        "cmo_mission_target_add",
        "cmo_mission_target_remove",
        "cmo_mission_cargo_update",
        "cmo_doctrine_set",
        "cmo_doctrine_wra_set",
        "cmo_emcon_set",
        "cmo_special_action_execute",
        "cmo_scenario_weather_set",
        "cmo_scenario_title_set",
        "cmo_scenario_timeline_set",
        "cmo_side_add",
        "cmo_side_options_set",
        "cmo_side_posture_set",
        "cmo_score_set",
        "cmo_event_set",
        "cmo_event_component_set",
        "cmo_event_component_link",
        "cmo_special_action_create",
        "cmo_special_action_update",
        "cmo_unit_delete_confirm",
        "cmo_mission_delete_confirm",
    }
    non_idempotent_tools = {
        "cmo_plan_apply",
        "cmo_watch",
        "cmo_editor_object_delete_confirm",
        "cmo_mission_flight_waypoint_edit",
        "cmo_zone_add",
        "cmo_simulation_pulse",
        "cmo_unit_add",
        "cmo_unit_magazine_adjust",
        "cmo_unit_mount_reload_adjust",
        "cmo_unit_loadout_set",
        "cmo_unit_launch",
        "cmo_unit_rtb",
        "cmo_unit_refuel",
        "cmo_unit_cargo_transfer",
        "cmo_unit_cargo_unload",
        "cmo_reference_point_add",
        "cmo_mission_create",
        "cmo_mission_flight_plan_create",
        "cmo_mission_cargo_update",
        "cmo_unit_attack_contact",
        "cmo_special_action_execute",
        "cmo_side_add",
        "cmo_event_set",
        "cmo_event_component_set",
        "cmo_event_component_link",
        "cmo_special_action_create",
        "cmo_special_action_update",
        "cmo_unit_delete_confirm",
        "cmo_mission_delete_confirm",
    }
    destructive_tools = {
        "cmo_mission_flight_plan_create",
        "cmo_editor_object_delete_confirm",
        "cmo_mission_flight_waypoint_edit",
        "cmo_unit_attack_contact",
        "cmo_special_action_execute",
        "cmo_event_set",
        "cmo_event_component_set",
        "cmo_event_component_link",
        "cmo_special_action_update",
        "cmo_unit_delete_confirm",
        "cmo_mission_delete_confirm",
    }
    for name, tool in tools_by_name.items():
        if name == "cmo_unit_overview":
            assert tool.outputSchema is None
        else:
            assert tool.outputSchema is not None
        assert tool.annotations is not None
        assert tool.annotations.readOnlyHint is (name not in mutation_tools)
        assert tool.annotations.destructiveHint is (name in destructive_tools)
        assert tool.annotations.idempotentHint is (name not in non_idempotent_tools)
        assert tool.annotations.openWorldHint is False

    for name in {
        "cmo_unit_launch",
        "cmo_unit_rtb",
        "cmo_unit_refuel",
        "cmo_unit_attack_contact",
    }:
        description = tools_by_name[name].description
        assert description is not None
        assert "accepted, not completed" in description

    attack_description = tools_by_name["cmo_unit_attack_contact"].description
    assert attack_description is not None
    assert "rejected order" in attack_description
    assert "error.details.reason" in (tools_by_name["cmo_unit_refuel"].description or "")
    loadout_description = tools_by_name["cmo_unit_loadout_set"].description or ""
    assert "operation.result.verified" in loadout_description
    assert "ready_time_seconds" in loadout_description
    assert "ignore_magazines=false" in loadout_description
    assert "active Patrol" in attack_description
    assert "mission and doctrine" in attack_description

    compression_description = tools_by_name["cmo_scenario_time_compression_set"].description
    assert compression_description is not None
    assert "0=1x" in compression_description
    assert "3=15x" in compression_description
    assert "preserve the current code" in compression_description
    assert "not guaranteed effective multipliers" in compression_description

    scenario_tool = tools_by_name["cmo_scenario_get"]
    assert scenario_tool.description is not None
    assert "current player-side GUID" in scenario_tool.description
    scenario_schema = cast(dict[str, JsonValue], scenario_tool.outputSchema)
    scenario_properties = cast(dict[str, JsonValue], scenario_schema["properties"])
    assert "player_side_guid" in scenario_properties
    assert "player_side_guid" in cast(list[JsonValue], scenario_schema["required"])
    context_tool = tools_by_name["cmo_scenario_context_get"]
    assert context_tool.description is not None
    assert "current player side's briefing" in context_tool.description
    message_tool = tools_by_name["cmo_message_log_read"]
    assert message_tool.description is not None
    assert "while CMO is paused" in message_tool.description
    message_schema = cast(dict[str, JsonValue], message_tool.inputSchema)
    message_properties = cast(dict[str, JsonValue], message_schema["properties"])
    assert cast(dict[str, JsonValue], message_properties["page_size"])["maximum"] == 100
    unscoped_property = cast(dict[str, JsonValue], message_properties["include_unscoped"])
    assert unscoped_property["default"] is True
    assert "no side attribution" in str(unscoped_property["description"])
    assert "side_name" in cast(list[JsonValue], message_schema["required"])
    overview_tool = tools_by_name["cmo_unit_overview"]
    assert overview_tool.description is not None
    assert "1 through 50" in overview_tool.description
    overview_schema = cast(dict[str, JsonValue], overview_tool.inputSchema)
    overview_properties = cast(dict[str, JsonValue], overview_schema["properties"])
    overview_page_size = cast(dict[str, JsonValue], overview_properties["page_size"])
    assert overview_page_size["minimum"] == 1
    assert overview_page_size["maximum"] == 50
    assert overview_page_size["default"] == 40
    assert "1 through 50" in str(overview_page_size["description"])


@pytest.mark.asyncio
async def test_final_campaign_contract_is_reflected_in_mcp_input_schemas() -> None:
    server = create_mcp_server(_FakeApplication({}))
    tools_by_name = {tool.name: tool for tool in await server.list_tools()}

    def property_schema(tool_name: str, field_name: str) -> dict[str, JsonValue]:
        schema = cast(dict[str, JsonValue], tools_by_name[tool_name].inputSchema)
        properties = cast(dict[str, JsonValue], schema["properties"])
        return cast(dict[str, JsonValue], properties[field_name])

    assert property_schema("cmo_dialog_acknowledge", "dialog_id")["pattern"] == "^[0-9a-f]{64}$"
    pulse_wait = property_schema("cmo_simulation_pulse", "timeout_seconds")
    assert pulse_wait["default"] == 10
    assert pulse_wait["exclusiveMinimum"] == 0 and pulse_wait["maximum"] == 120
    assert "mission plan" in str(pulse_wait["description"])
    assert "request IDs" in str(pulse_wait["description"])
    assert "scenario_message" in str(property_schema("cmo_watch", "message_cursor")["description"])

    def any_of(tool_name: str, field_name: str) -> list[dict[str, JsonValue]]:
        field_schema = property_schema(tool_name, field_name)
        return [
            cast(dict[str, JsonValue], branch)
            for branch in cast(list[JsonValue], field_schema["anyOf"])
        ]

    def enum_branch(tool_name: str, field_name: str) -> dict[str, JsonValue]:
        return next(branch for branch in any_of(tool_name, field_name) if "enum" in branch)

    def enum_values(schema: dict[str, JsonValue]) -> set[JsonValue]:
        values = set(cast(list[JsonValue], schema.get("enum", [])))
        for branch in cast(list[JsonValue], schema.get("anyOf", [])):
            values.update(enum_values(cast(dict[str, JsonValue], branch)))
        return values

    def schema_branches(schema: dict[str, JsonValue]) -> list[dict[str, JsonValue]]:
        branches = [schema]
        for branch in cast(list[JsonValue], schema.get("anyOf", [])):
            branches.extend(schema_branches(cast(dict[str, JsonValue], branch)))
        return branches

    manual_throttle_schema = property_schema("cmo_unit_set", "manual_throttle")
    manual_throttle_value_schema = next(
        cast(dict[str, JsonValue], branch)
        for branch in cast(list[JsonValue], manual_throttle_schema["anyOf"])
        if cast(dict[str, JsonValue], branch).get("type") != "null"
    )
    assert enum_values(manual_throttle_schema) == {
        "OFF",
        "FullStop",
        "Loiter",
        "Cruise",
        "Full",
        "Flank",
        0,
        1,
        2,
        3,
        4,
    }
    assert "manual-throttle" in str(manual_throttle_value_schema["description"])
    assert "manual_speed" in str(manual_throttle_value_schema["description"])
    speed = str(property_schema("cmo_unit_set", "manual_speed")["description"])
    assert "knots" in speed and "manual_throttle" in speed and "OFF" in speed

    unit_throttle = enum_branch("cmo_unit_set", "throttle")
    assert cast(list[JsonValue], unit_throttle["enum"]) == [
        "FullStop",
        "Loiter",
        "Cruise",
        "Full",
        "Flank",
    ]
    unit_add_type = property_schema("cmo_unit_add", "unit_type")
    assert cast(list[JsonValue], unit_add_type["enum"]) == [
        "Aircraft",
        "Ship",
        "Sub",
        "Facility",
        "Satellite",
        "Weapon",
    ]

    mission_throttle_fields = (
        "transit_throttle_aircraft",
        "transit_throttle_ship",
        "transit_throttle_submarine",
        "station_throttle_aircraft",
        "station_throttle_ship",
        "station_throttle_submarine",
        "attack_throttle_aircraft",
        "attack_throttle_ship",
        "attack_throttle_submarine",
    )
    expected_mission_throttles = {
        "FullStop",
        "Loiter",
        "Cruise",
        "Full",
        "Flank",
        "None",
        0,
        1,
        2,
        3,
        4,
        5,
    }
    for field_name in mission_throttle_fields:
        throttle = property_schema("cmo_mission_update", field_name)
        assert enum_values(throttle) == expected_mission_throttles
        value_schema = next(
            cast(dict[str, JsonValue], branch)
            for branch in cast(list[JsonValue], throttle["anyOf"])
            if cast(dict[str, JsonValue], branch).get("type") != "null"
        )
        assert "Other names and codes are rejected" in str(value_schema["description"])

    doctrine_fields = (
        "engaging_ambiguous_targets",
        "fuel_state_planned",
        "fuel_state_rtb",
        "weapon_state_planned",
        "weapon_state_rtb",
        "withdraw_on_attack",
        "withdraw_on_damage",
        "withdraw_on_defence",
        "withdraw_on_fuel",
        "bvr_logic",
        "dipping_sonar",
        "use_aip",
        "recharge_on_attack",
        "recharge_on_patrol",
    )
    for field_name in doctrine_fields:
        doctrine_value = property_schema("cmo_doctrine_set", field_name)
        assert "inherit" in enum_values(doctrine_value)
        assert any(
            "description" in cast(dict[str, JsonValue], branch)
            for branch in cast(list[JsonValue], doctrine_value["anyOf"])
        )

    for tool_name in (
        "cmo_side_losses_get",
        "cmo_unit_list",
        "cmo_unit_catalog",
        "cmo_unit_overview",
        "cmo_contact_list",
        "cmo_contact_get",
        "cmo_mission_list",
        "cmo_mission_get",
        "cmo_reference_point_list",
    ):
        for field_name in ("side_guid", "side_name"):
            assert "exactly one of side_guid or side_name" in str(
                property_schema(tool_name, field_name)["description"]
            )
    for tool_name in ("cmo_unit_get", "cmo_special_action_list"):
        assert "exactly one of side_guid or side_name" not in str(
            property_schema(tool_name, "side_guid").get("description", "")
        )

    contact_type = enum_branch("cmo_contact_list", "contact_type")
    detection_help = tools_by_name["cmo_contact_get"].description or ""
    assert "detector_guid" in detection_help and "historical" in detection_help
    assert "Air" in cast(list[JsonValue], contact_type["enum"])
    assert "ActivationPoint" in cast(list[JsonValue], contact_type["enum"])
    mission_class = enum_branch("cmo_mission_list", "mission_class")
    assert property_schema("cmo_mission_list", "page_size")["default"] == 8
    assert "next_cursor" in (tools_by_name["cmo_mission_list"].description or "")
    assert "unverified" in (tools_by_name["cmo_mission_flight_waypoint_edit"].description or "")
    assert set(cast(list[JsonValue], mission_class["enum"])) == {
        "none",
        "strike",
        "patrol",
        "support",
        "ferry",
        "mining",
        "mine_clearing",
        "escort",
        "cargo",
    }

    assert enum_values(property_schema("cmo_mission_update", "group_size")) == {1, 2, 3, 4, 6}
    assert enum_values(property_schema("cmo_mission_update", "flight_size")) == {1, 2, 3, 4, 6}
    assert enum_values(property_schema("cmo_mission_update", "minimum_aircraft_required")) == {
        0,
        1,
        2,
        3,
        4,
        6,
        8,
        12,
    }
    flight_size_schema = property_schema("cmo_mission_update", "flight_size")
    minimum_flights_schema = property_schema("cmo_mission_update", "minimum_aircraft_required")
    on_station_schema = property_schema("cmo_mission_update", "on_station")
    assert flight_size_schema["title"] == "Aircraft Per Flight"
    assert "not a flight count" in str(flight_size_schema["description"])
    assert minimum_flights_schema["title"] == "Minimum Flight Quantity"
    assert "Flight_x4" in str(minimum_flights_schema["description"])
    assert "use_flight_size=true" in str(minimum_flights_schema["description"])
    assert "16-aircraft" in str(minimum_flights_schema["description"])
    assert on_station_schema["title"] == "Individual Units On Station"
    assert "on_station=8 means two flights" in str(on_station_schema["description"])

    mission_get_schema = cast(dict[str, JsonValue], tools_by_name["cmo_mission_get"].outputSchema)
    mission_get_properties = cast(dict[str, JsonValue], mission_get_schema["properties"])
    assert (
        cast(dict[str, JsonValue], mission_get_properties["minimum_aircraft_required"])["title"]
        == "Minimum Flight Quantity"
    )
    assert "nonnumeric All" in str(
        cast(dict[str, JsonValue], mission_get_properties["minimum_aircraft_required"])[
            "description"
        ]
    )
    mission_list_schema = cast(dict[str, JsonValue], tools_by_name["cmo_mission_list"].outputSchema)
    mission_result_schema = cast(
        dict[str, JsonValue],
        cast(dict[str, JsonValue], mission_list_schema["$defs"])["MissionResult"],
    )
    mission_result_properties = cast(dict[str, JsonValue], mission_result_schema["properties"])
    assert (
        cast(dict[str, JsonValue], mission_result_properties["on_station"])["title"]
        == "Individual Units On Station"
    )
    assert enum_values(property_schema("cmo_mission_update", "loop_type")) == {0, 1, 2}
    assert enum_values(property_schema("cmo_mission_update", "laying_method")) == {0, 1}
    assert enum_values(property_schema("cmo_mission_cargo_update", "object_type")) == {
        2,
        3,
        4,
        5,
    }
    assert enum_values(property_schema("cmo_scenario_time_compression_set", "code")) == set(
        range(6)
    )
    assert enum_values(property_schema("cmo_time_set", "rate_code")) == set(range(6))

    for field_name in (
        "strike_min_distance_aircraft",
        "strike_max_distance_aircraft",
        "strike_min_distance_ship",
        "strike_max_distance_ship",
    ):
        distance_branches = schema_branches(property_schema("cmo_mission_update", field_name))
        assert all(
            branch.get("minimum") == 0
            for branch in distance_branches
            if branch.get("type") in {"integer", "number"}
        )
        assert not any(branch.get("type") == "string" for branch in distance_branches)

    arming_delay = schema_branches(property_schema("cmo_mission_update", "arming_delay"))
    arming_delay_string = next(branch for branch in arming_delay if branch.get("type") == "string")
    assert arming_delay_string["pattern"] == r"^\d+:\d{1,2}:\d{1,2}:\d{1,2}$"
    assert "hours must be 0-23" in str(arming_delay_string["description"])

    strike_trigger = property_schema("cmo_mission_update", "strike_minimum_trigger")
    assert enum_values(strike_trigger) == {
        "Neutral",
        "Friendly",
        "Unfriendly",
        "Hostile",
        "Unknown",
        0,
        1,
        2,
        3,
        4,
    }
    assert any(
        "Canonical CMO contact stance" in str(branch.get("description", ""))
        for branch in schema_branches(strike_trigger)
    )

    assert enum_values(property_schema("cmo_doctrine_set", "weapon_control_air")) == {
        "Free",
        "Tight",
        "Hold",
        "inherit",
        0,
        1,
        2,
    }
    assert enum_values(property_schema("cmo_doctrine_set", "refuel_unrep")) == {
        "Always_ExceptTankersRefuellingTankers",
        "Never",
        "Always_IncludingTankersRefuellingTankers",
        "inherit",
        0,
        1,
        2,
    }
    nuclear_use = schema_branches(property_schema("cmo_doctrine_set", "nuclear_use"))
    assert any(branch.get("type") == "boolean" for branch in nuclear_use)
    assert any(branch.get("const") == "inherit" for branch in nuclear_use)

    doctrine_boolean = any_of("cmo_doctrine_set", "engage_opportunity_targets")
    assert any(branch.get("type") == "boolean" for branch in doctrine_boolean)
    assert any(branch.get("const") == "inherit" for branch in doctrine_boolean)

    for tool_name in {"cmo_doctrine_wra_get", "cmo_doctrine_wra_set"}:
        target_type_schema = property_schema(tool_name, "target_type")
        target_type = schema_branches(target_type_schema)
        assert any(
            branch.get("type") == "string" and branch.get("minLength") == 1
            for branch in target_type
        )
        assert any(branch.get("type") == "integer" for branch in target_type)
        assert any(
            "runtime/readback" in str(branch.get("description", "")) for branch in target_type
        )

    expected_salvo_tokens = {"inherit", "system", "max", "none"}
    for field_name in ("weapons_per_salvo", "shooters_per_salvo"):
        field_schema = property_schema("cmo_doctrine_wra_set", field_name)
        branches = cast(list[JsonValue], field_schema["anyOf"])
        salvo_enum_values = next(
            cast(list[JsonValue], cast(dict[str, JsonValue], branch)["enum"])
            for branch in branches
            if "enum" in cast(dict[str, JsonValue], branch)
        )
        assert set(salvo_enum_values) == expected_salvo_tokens
        assert all(
            cast(dict[str, JsonValue], branch).get("minimum") == 0
            for branch in branches
            if cast(dict[str, JsonValue], branch).get("type") in {"integer", "number"}
        )
        assert "non-negative number" in str(field_schema["description"])

    firing_range_schema = property_schema("cmo_doctrine_wra_set", "firing_range")
    firing_range_branches = cast(list[JsonValue], firing_range_schema["anyOf"])
    firing_range_tokens = next(
        cast(list[JsonValue], cast(dict[str, JsonValue], branch)["enum"])
        for branch in firing_range_branches
        if "enum" in cast(dict[str, JsonValue], branch)
    )
    assert set(firing_range_tokens) == {
        "inherit",
        "max",
        "none",
        "25ofmax",
        "50ofmax",
        "75ofmax",
    }
    assert "system" not in firing_range_tokens
    assert "system is not valid" in str(firing_range_schema["description"])

    self_defence_schema = property_schema("cmo_doctrine_wra_set", "self_defence_range")
    self_defence_branches = cast(list[JsonValue], self_defence_schema["anyOf"])
    self_defence_tokens = next(
        cast(list[JsonValue], cast(dict[str, JsonValue], branch)["enum"])
        for branch in self_defence_branches
        if "enum" in cast(dict[str, JsonValue], branch)
    )
    assert set(self_defence_tokens) == expected_salvo_tokens
    assert "self-defence-range" in str(self_defence_schema["description"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "arguments"),
    [
        (
            "cmo_mission_update",
            {
                "side_guid": "SIDE-1",
                "mission_guid": "MISSION-1",
                "attack_throttle_aircraft": "Military",
            },
        ),
        (
            "cmo_mission_update",
            {
                "side_guid": "SIDE-1",
                "mission_guid": "MISSION-1",
                "group_size": 5,
            },
        ),
        (
            "cmo_mission_update",
            {
                "side_guid": "SIDE-1",
                "mission_guid": "MISSION-1",
                "strike_min_distance_aircraft": "20",
            },
        ),
        (
            "cmo_mission_update",
            {
                "side_guid": "SIDE-1",
                "mission_guid": "MISSION-1",
                "arming_delay": "0:24:00:00",
            },
        ),
        (
            "cmo_mission_update",
            {
                "side_guid": "SIDE-1",
                "mission_guid": "MISSION-1",
                "strike_minimum_trigger": "hostile",
            },
        ),
        (
            "cmo_mission_cargo_update",
            {
                "side_guid": "SIDE-1",
                "mission_guid": "MISSION-1",
                "action": "assign",
                "cargo_kind": "object",
                "dbid": 6001,
                "object_type": 1,
                "cargo_guid": "CARGO-1",
            },
        ),
        (
            "cmo_unit_set",
            {"unit_guid": "UNIT-1", "manual_throttle": 2.5},
        ),
        (
            "cmo_unit_add",
            {
                "side_guid": "SIDE-1",
                "unit_type": "Submarine",
                "dbid": 1,
                "name": "Alpha",
                "latitude": 1,
                "longitude": 2,
            },
        ),
        (
            "cmo_doctrine_set",
            {
                "scope": "side",
                "side_guid": "SIDE-1",
                "bvr_logic": "Aggressive",
            },
        ),
        (
            "cmo_doctrine_set",
            {
                "scope": "side",
                "side_guid": "SIDE-1",
                "weapon_control_air": True,
            },
        ),
        (
            "cmo_doctrine_set",
            {
                "scope": "side",
                "side_guid": "SIDE-1",
                "refuel_unrep": 2.0,
            },
        ),
        (
            "cmo_doctrine_wra_set",
            {
                "scope": "side",
                "side_guid": "SIDE-1",
                "target_type": "Air_Contact_Unknown_Type",
                "weapon_dbid": 2001,
                "weapons_per_salvo": "automatic",
                "shooters_per_salvo": "max",
                "firing_range": "75ofmax",
                "self_defence_range": "none",
            },
        ),
        (
            "cmo_doctrine_wra_set",
            {
                "scope": "side",
                "side_guid": "SIDE-1",
                "target_type": "Air_Contact_Unknown_Type",
                "weapon_dbid": 2001,
                "weapons_per_salvo": "SYSTEM",
                "shooters_per_salvo": "max",
                "firing_range": "50ofmax",
                "self_defence_range": "none",
            },
        ),
        (
            "cmo_scenario_time_compression_set",
            {"code": True},
        ),
        (
            "cmo_time_set",
            {"state": "running", "rate_code": 2.0},
        ),
        (
            "cmo_doctrine_wra_set",
            {
                "scope": "side",
                "side_guid": "SIDE-1",
                "target_type": "Air_Contact_Unknown_Type",
                "weapon_dbid": 2001,
                "weapons_per_salvo": "inherit",
                "shooters_per_salvo": "max",
                "firing_range": "system",
                "self_defence_range": "none",
            },
        ),
        (
            "cmo_doctrine_wra_set",
            {
                "scope": "side",
                "side_guid": "SIDE-1",
                "target_type": "Air_Contact_Unknown_Type",
                "weapon_dbid": 2001,
                "weapons_per_salvo": -1,
                "shooters_per_salvo": "max",
                "firing_range": "50ofmax",
                "self_defence_range": "none",
            },
        ),
    ],
)
async def test_mcp_rejects_unknown_enums_before_queue_submission(
    tool_name: str,
    arguments: dict[str, JsonValue],
) -> None:
    application = _FakeApplication({})
    server = create_mcp_server(application)

    with pytest.raises(ToolError):
        await server.call_tool(tool_name, arguments)

    assert application.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "arguments"),
    [
        (
            "cmo_mission_update",
            {
                "side_guid": "SIDE-1",
                "mission_guid": "MISSION-1",
                "active": 1,
            },
        ),
        (
            "cmo_mission_update",
            {
                "side_guid": "SIDE-1",
                "mission_guid": "MISSION-1",
                "one_third_rule": "false",
            },
        ),
        (
            "cmo_mission_update",
            {
                "side_guid": "SIDE-1",
                "mission_guid": "MISSION-1",
                "transit_altitude_aircraft": True,
            },
        ),
        (
            "cmo_unit_set",
            {
                "unit_guid": "UNIT-1",
                "speed": True,
            },
        ),
    ],
)
async def test_mcp_rejects_coercive_mutation_scalars_before_queue_submission(
    tool_name: str,
    arguments: dict[str, JsonValue],
) -> None:
    application = _FakeApplication({})
    server = create_mcp_server(application)

    with pytest.raises(ToolError):
        await server.call_tool(tool_name, arguments)

    assert application.calls == []
    assert application.submissions == []


@pytest.mark.asyncio
async def test_native_message_log_tools_map_to_host_application_methods() -> None:
    application = _FakeApplication({})
    server = create_mcp_server(application)

    status = _structured_result(await server.call_tool("cmo_message_log_status", {}))
    result = _structured_result(
        await server.call_tool(
            "cmo_message_log_read",
            {
                "side_name": "PRC",
                "start": "recent",
                "page_size": 25,
                "include_raw": True,
            },
        )
    )

    assert status["state"] == "ready"
    assert status["requires_lua_poll"] is False
    assert result["side_name"] == "PRC"
    assert result["next_cursor"] == "ml1.cursor"
    assert application.message_log_reads == [
        {
            "side_name": "PRC",
            "cursor": None,
            "start": "recent",
            "page_size": 25,
            "include_unscoped": True,
            "include_raw": True,
        }
    ]


@pytest.mark.asyncio
async def test_mutations_submit_and_request_tools_observe_without_cancelling() -> None:
    application = _FakeApplication({})
    server = create_mcp_server(application)

    receipt_response = await server.call_tool("cmo_unit_launch", {"unit_guid": "UNIT-1"})
    receipt = _structured_result(receipt_response)
    request_id = cast(str, receipt["request_id"])

    get_response = await server.call_tool("cmo_request_get", {"request_id": request_id})
    wait_response = await server.call_tool(
        "cmo_request_wait",
        {"request_id": request_id, "timeout_seconds": 0},
    )
    list_response = await server.call_tool("cmo_request_list", {"limit": 1})
    cancel_response = await server.call_tool("cmo_request_cancel", {"request_id": request_id})
    summary_response = await server.call_tool("cmo_queue_status", {})

    assert _structured_result(get_response)["operation"] == "unit.launch"
    wait = _structured_result(wait_response)
    assert wait["timed_out"] is True
    assert cast(dict[str, JsonValue], wait["operation"])["state"] == "queued"
    assert len(cast(list[JsonValue], _structured_result(list_response)["items"])) == 1
    assert _structured_result(cancel_response)["cancelled"] is False
    summary = _structured_result(summary_response)
    assert summary["queued"] == 1
    assert summary["barrier_active"] is True
    assert summary["active_barriers"] == [
        {
            "request_id": "00000000-0000-0000-0000-000000000999",
            "operation": "doctrine.set",
            "operation_class": "mutation",
            "host_request_state": "quarantined",
            "queue_state": None,
            "source": "host_only",
            "sequence": None,
        }
    ]
    assert application.calls == [_Call("unit.launch", {"unit_guid": "UNIT-1"}, None)]
    assert application.submissions == application.calls


@pytest.mark.asyncio
async def test_request_list_defaults_filters_and_sequence_cursor_are_public() -> None:
    application = _FakeApplication({})
    server = create_mcp_server(application)
    tools = {tool.name: tool for tool in await server.list_tools()}
    schema = tools["cmo_request_list"].inputSchema
    assert schema["properties"]["limit"]["default"] == 50
    assert "states" in schema["properties"] and "cursor" in schema["properties"]
    output_schema = tools["cmo_request_list"].outputSchema
    assert output_schema is not None
    assert "next_cursor" in output_schema["properties"]
    await server.call_tool("cmo_request_list", {})
    await server.call_tool(
        "cmo_request_list", {"limit": None, "states": ["queued", "active"], "cursor": 30}
    )
    await server.call_tool("cmo_request_list", {"states": []})
    assert application.queue_list_calls == [
        (50, None, None),
        (None, frozenset({QueuedOperationState.QUEUED, QueuedOperationState.ACTIVE}), 30),
        (50, frozenset(), None),
    ]
    for invalid in ({"limit": 0}, {"cursor": True}, {"cursor": 0}, {"states": ["pending"]}):
        with pytest.raises(ToolError):
            await server.call_tool("cmo_request_list", invalid)
    assert len(application.queue_list_calls) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name",
    [
        "cmo_doctrine_get",
        "cmo_doctrine_set",
        "cmo_doctrine_wra_get",
        "cmo_doctrine_wra_set",
    ],
)
async def test_advertised_doctrine_selector_schema_matches_runtime_models(name: str) -> None:
    server = create_mcp_server(_FakeApplication({}))
    tools = {tool.name: tool for tool in await server.list_tools()}
    schema = tools[name].inputSchema
    validator = cast(Any, jsonschema).Draft202012Validator(schema)
    validator.check_schema(schema)
    models = {
        "cmo_doctrine_get": DoctrineGetArgs,
        "cmo_doctrine_set": DoctrineSetArgs,
        "cmo_doctrine_wra_get": DoctrineWraGetArgs,
        "cmo_doctrine_wra_set": DoctrineWraSetArgs,
    }
    base: dict[str, object] = {}
    if "wra" in name:
        base["target_type"] = "Aircraft"
        if name.endswith("get"):
            base["full_wra"] = True
            fields = cast(dict[str, Any], schema["properties"])
            assert "empty entries" in fields["weapon_dbid"]["description"]
        else:
            base.update(
                {
                    "weapon_dbid": 301,
                    "weapons_per_salvo": "max",
                    "shooters_per_salvo": "max",
                    "firing_range": "max",
                    "self_defence_range": "max",
                }
            )
    elif name.endswith("set"):
        base["weapon_control_air"] = "Hold"
    cases: list[tuple[dict[str, object], bool]] = [
        ({"scope": "side", "side_guid": "SIDE-1"}, True),
        ({"scope": "unit", "unit_guid": "UNIT-1"}, True),
        ({"scope": "unit", "unit_guid": "UNIT-1", "side_guid": None}, True),
        ({"scope": "unit", "unit_guid": "UNIT-1", "side_guid": "SIDE-1"}, True),
        ({"scope": "mission", "side_guid": "SIDE-1", "mission_guid": "M-1"}, True),
        ({"scope": "side"}, False),
        ({"scope": "unit", "side_guid": "SIDE-1"}, False),
        ({"scope": "unit", "unit_guid": "U-1", "mission_guid": "M-1"}, False),
        ({"scope": "side", "side_guid": "SIDE-1", "unit_guid": "U-1"}, False),
        ({"scope": "mission", "mission_guid": "M-1"}, False),
        ({"scope": "unit", "unit_guid": ""}, False),
    ]
    if "wra" in name:
        for full_wra in (False, True):
            # The get flag never relaxes target selection; set has no such flag.
            extra = {"full_wra": full_wra} if name.endswith("get") else {}
            for targets, valid in (
                ({"target_type": None}, False),
                ({"contact_guid": "C-1"}, False),
                ({"target_type": None, "contact_guid": "C-1"}, True),
                ({"target_type": 2001}, True),
            ):
                cases.append(({"scope": "unit", "unit_guid": "U-1", **extra, **targets}, valid))
    for selector, expected in cases:
        arguments = {**base, **selector}
        assert validator.is_valid(arguments) is expected, arguments
        if expected:
            models[name].model_validate(arguments)
        else:
            with pytest.raises(ValidationError):
                models[name].model_validate(arguments)

    tools_by_name = {tool.name: tool for tool in await server.list_tools()}
    wait_description = tools_by_name["cmo_request_wait"].description
    assert wait_description is not None
    assert "never cancels" in wait_description
    launch_description = tools_by_name["cmo_unit_launch"].description
    assert launch_description is not None
    assert "only submits the mutation" in launch_description


@pytest.mark.asyncio
async def test_unit_read_tools_split_catalog_native_text_and_narrow_batch() -> None:
    application = _FakeApplication(
        {
            "unit.catalog": _success(_unit_catalog_result()),
            "unit.overview": _success(_unit_overview_result()),
            "unit.operational_status.batch": _success(_unit_operational_status_batch_result()),
        }
    )
    server = create_mcp_server(application)

    catalog_response = await server.call_tool(
        "cmo_unit_catalog",
        {"side_guid": "SIDE-1"},
    )
    overview_response = await server.call_tool(
        "cmo_unit_overview",
        {"side_guid": "SIDE-1", "unit_guids": ["UNIT-1"]},
    )
    batch_response = await server.call_tool(
        "cmo_unit_operational_status_batch",
        {"unit_guids": ["UNIT-1"]},
    )

    assert _structured_result(catalog_response) == _unit_catalog_result()
    assert isinstance(overview_response, CallToolResult)
    assert overview_response.structuredContent is None
    assert overview_response.isError is False
    assert len(overview_response.content) == 1
    content = overview_response.content[0]
    assert isinstance(content, TextContent)
    assert "GUID: UNIT-1" in content.text
    assert 'NEXT_CURSOR_JSON: "uc1.cursor"' in content.text
    assert _structured_result(batch_response) == _unit_operational_status_batch_result()

    tools = {tool.name: tool for tool in await server.list_tools()}
    assert tools["cmo_unit_overview"].outputSchema is None
    assert tools["cmo_unit_catalog"].outputSchema is not None
    assert application.calls == [
        _Call(
            "unit.catalog",
            {
                "side_guid": "SIDE-1",
                "side_name": None,
                "page_size": 500,
                "cursor": None,
                "unit_type": None,
                "name_contains": None,
            },
            None,
        ),
        _Call(
            "unit.overview",
            {
                "side_guid": "SIDE-1",
                "side_name": None,
                "page_size": 40,
                "cursor": None,
                "unit_guids": ["UNIT-1"],
                "unit_type": None,
                "name_contains": None,
            },
            None,
        ),
        _Call(
            "unit.operational_status.batch",
            {"unit_guids": ["UNIT-1"]},
            None,
        ),
    ]


@pytest.mark.asyncio
async def test_batch_readiness_is_one_call_and_schema_explains_mission_routes() -> None:
    result = _unit_operational_status_batch_result()
    row = cast(list[dict[str, JsonValue]], result["items"])[0]
    row["readiness"] = {"ready_time_seconds": 0, "airborne_time_seconds": None, "fuels": []}
    app = _FakeApplication({"unit.operational_status.batch": _success(result)})
    server = create_mcp_server(app)
    args: dict[str, JsonValue] = {"unit_guids": ["UNIT-1"], "include_readiness": True}
    response = await server.call_tool("cmo_unit_operational_status_batch", args)
    assert _structured_result(response) == result
    assert app.calls == [_Call("unit.operational_status.batch", args, None)]
    tools = {tool.name: tool for tool in await server.list_tools()}
    for name, option in [
        ("cmo_unit_operational_status_batch", "include_readiness"),
        ("cmo_situation_delta", "include_unit_status"),
    ]:
        schema = tools[name].inputSchema["properties"][option]
        assert schema["default"] is False and "fuel" in schema["description"]
    course = tools["cmo_unit_set"].inputSchema["properties"]["course"]
    assert "cmo_mission_flight_plan_list" in course["description"]
    assert "cmo_unit_get" in (tools["cmo_unit_set"].description or "")


@pytest.mark.asyncio
async def test_campaign_extension_tools_map_to_operations_and_structured_results() -> None:
    time_compression = _time_compression_result()
    side_posture = _side_posture_result()
    contact = _contact_detail_result()
    allocations = _contact_weapon_allocations_result()
    inventory = _unit_inventory_result()
    sensor = _unit_sensor_set_result()
    cargo_transfer = _unit_cargo_transfer_result()
    cargo_unload = _unit_cargo_unload_result()
    mission_cargo = _mission_cargo_update_result()
    wra = _doctrine_wra_result()
    special_actions = _special_action_list_result()
    special_action = _special_action_execute_result()
    application = _FakeApplication(
        {
            "scenario.time_compression.set": _success(time_compression),
            "side.posture.get": _success(side_posture),
            "contact.get": _success(contact),
            "contact.posture.set": _success(contact),
            "contact.weapon_allocations.get": _success(allocations),
            "unit.inventory.get": _success(inventory),
            "unit.sensor.set": _success(sensor),
            "unit.magazine.adjust": _success(inventory),
            "unit.mount_reload.adjust": _success(inventory),
            "unit.cargo.transfer": _success(cargo_transfer),
            "unit.cargo.unload": _success(cargo_unload),
            "mission.cargo.update": _success(mission_cargo),
            "doctrine.wra.get": _success(wra),
            "doctrine.wra.set": _success(wra),
            "special_action.list": _success(special_actions),
            "special_action.execute": _success(special_action),
        }
    )
    server = create_mcp_server(application)

    responses = [
        await server.call_tool("cmo_scenario_time_compression_set", {"code": 2}),
        await server.call_tool(
            "cmo_side_posture_get",
            {"side_a_guid": "SIDE-1", "side_b_guid": "SIDE-2"},
        ),
        await server.call_tool(
            "cmo_contact_get",
            {"side_guid": "SIDE-1", "contact_guid": "CONTACT-1"},
        ),
        await server.call_tool(
            "cmo_contact_posture_set",
            {"side_guid": "SIDE-1", "contact_guid": "CONTACT-1", "posture": "H"},
        ),
        await server.call_tool(
            "cmo_contact_weapon_allocations_get",
            {"side_guid": "SIDE-1", "contact_guid": "CONTACT-1"},
        ),
        await server.call_tool("cmo_unit_inventory_get", {"unit_guid": "UNIT-1"}),
        await server.call_tool(
            "cmo_unit_sensor_set",
            {
                "unit_guid": "UNIT-1",
                "sensor_guid": "SENSOR-1",
                "active": True,
                "obey_emcon": False,
            },
        ),
        await server.call_tool(
            "cmo_unit_magazine_adjust",
            {
                "unit_guid": "UNIT-1",
                "magazine_guid": "MAG-1",
                "weapon_dbid": 2001,
                "mode": "add",
                "quantity": 2,
                "max_capacity": 60,
                "allow_new": True,
            },
        ),
        await server.call_tool(
            "cmo_unit_mount_reload_adjust",
            {
                "unit_guid": "UNIT-1",
                "mount_guid": "MOUNT-1",
                "weapon_dbid": 2001,
                "mode": "fill",
                "add_as_cell": False,
            },
        ),
        await server.call_tool(
            "cmo_unit_cargo_transfer",
            {
                "from_unit_guid": "UNIT-1",
                "to_unit_guid": "UNIT-2",
                "items": [
                    {"cargo_guid": "CARGO-1"},
                    {"dbid": 6001, "quantity": 1},
                ],
            },
        ),
        await server.call_tool("cmo_unit_cargo_unload", {"unit_guid": "UNIT-2"}),
        await server.call_tool(
            "cmo_mission_cargo_update",
            {
                "side_guid": "SIDE-1",
                "mission_guid": "MISSION-2",
                "action": "assign",
                "cargo_kind": "object",
                "dbid": 6001,
                "object_type": 2,
                "cargo_guid": "CARGO-1",
            },
        ),
        await server.call_tool(
            "cmo_doctrine_wra_get",
            {
                "scope": "mission",
                "side_guid": "SIDE-1",
                "mission_guid": "MISSION-2",
                "target_type": "Air_Contact_Unknown_Type",
                "full_wra": True,
            },
        ),
        await server.call_tool(
            "cmo_doctrine_wra_set",
            {
                "scope": "mission",
                "side_guid": "SIDE-1",
                "mission_guid": "MISSION-2",
                "weapon_dbid": 2001,
                "target_type": "Air_Contact_Unknown_Type",
                "weapons_per_salvo": 2,
                "shooters_per_salvo": 1,
                "firing_range": "75ofmax",
                "self_defence_range": "max",
            },
        ),
        await server.call_tool("cmo_special_action_list", {"side_guid": "SIDE-1"}),
        await server.call_tool(
            "cmo_special_action_execute",
            {"side_guid": "SIDE-1", "action_guid": "ACTION-1"},
        ),
    ]

    expected_results: list[dict[str, JsonValue] | str] = [
        "scenario.time_compression.set",
        side_posture,
        contact,
        "contact.posture.set",
        allocations,
        inventory,
        "unit.sensor.set",
        "unit.magazine.adjust",
        "unit.mount_reload.adjust",
        "unit.cargo.transfer",
        "unit.cargo.unload",
        "mission.cargo.update",
        wra,
        "doctrine.wra.set",
        special_actions,
        "special_action.execute",
    ]
    for response, expected in zip(responses, expected_results, strict=True):
        if isinstance(expected, str):
            _assert_queued_result(response, expected)
        else:
            assert _structured_result(response) == expected
    assert application.calls == [
        _Call("scenario.time_compression.set", {"code": 2}, None),
        _Call(
            "side.posture.get",
            {"side_a_guid": "SIDE-1", "side_b_guid": "SIDE-2"},
            None,
        ),
        _Call(
            "contact.get",
            {"side_guid": "SIDE-1", "side_name": None, "contact_guid": "CONTACT-1"},
            None,
        ),
        _Call(
            "contact.posture.set",
            {"side_guid": "SIDE-1", "contact_guid": "CONTACT-1", "posture": "H"},
            None,
        ),
        _Call(
            "contact.weapon_allocations.get",
            {"side_guid": "SIDE-1", "contact_guid": "CONTACT-1"},
            None,
        ),
        _Call("unit.inventory.get", {"unit_guid": "UNIT-1"}, None),
        _Call(
            "unit.sensor.set",
            {
                "unit_guid": "UNIT-1",
                "sensor_guid": "SENSOR-1",
                "active": True,
                "obey_emcon": False,
            },
            None,
        ),
        _Call(
            "unit.magazine.adjust",
            {
                "unit_guid": "UNIT-1",
                "magazine_guid": "MAG-1",
                "weapon_dbid": 2001,
                "mode": "add",
                "quantity": 2,
                "max_capacity": 60,
                "allow_new": True,
            },
            None,
        ),
        _Call(
            "unit.mount_reload.adjust",
            {
                "unit_guid": "UNIT-1",
                "mount_guid": "MOUNT-1",
                "weapon_dbid": 2001,
                "mode": "fill",
                "quantity": None,
                "add_as_cell": False,
            },
            None,
        ),
        _Call(
            "unit.cargo.transfer",
            {
                "from_unit_guid": "UNIT-1",
                "to_unit_guid": "UNIT-2",
                "items": [
                    {"cargo_guid": "CARGO-1", "dbid": None, "quantity": None},
                    {"cargo_guid": None, "dbid": 6001, "quantity": 1},
                ],
            },
            None,
        ),
        _Call("unit.cargo.unload", {"unit_guid": "UNIT-2"}, None),
        _Call(
            "mission.cargo.update",
            {
                "side_guid": "SIDE-1",
                "mission_guid": "MISSION-2",
                "action": "assign",
                "cargo_kind": "object",
                "dbid": 6001,
                "object_type": 2,
                "cargo_guid": "CARGO-1",
                "quantity": None,
            },
            None,
        ),
        _Call(
            "doctrine.wra.get",
            {
                "scope": "mission",
                "side_guid": "SIDE-1",
                "unit_guid": None,
                "mission_guid": "MISSION-2",
                "weapon_dbid": None,
                "contact_guid": None,
                "target_type": "Air_Contact_Unknown_Type",
                "full_wra": True,
            },
            None,
        ),
        _Call(
            "doctrine.wra.set",
            {
                "scope": "mission",
                "side_guid": "SIDE-1",
                "unit_guid": None,
                "mission_guid": "MISSION-2",
                "weapon_dbid": 2001,
                "contact_guid": None,
                "target_type": "Air_Contact_Unknown_Type",
                "weapons_per_salvo": 2,
                "shooters_per_salvo": 1,
                "firing_range": "75ofmax",
                "self_defence_range": "max",
            },
            None,
        ),
        _Call(
            "special_action.list",
            {"side_guid": "SIDE-1", "side_name": None},
            None,
        ),
        _Call(
            "special_action.execute",
            {"side_guid": "SIDE-1", "action_guid": "ACTION-1"},
            None,
        ),
    ]


@pytest.mark.asyncio
async def test_existing_tools_forward_extended_campaign_options() -> None:
    unit_set = _unit_set_result()
    mission_update = _mission_update_result()
    doctrine_set = _doctrine_set_result()
    application = _FakeApplication(
        {
            "unit.set": _success(unit_set),
            "mission.update": _success(mission_update),
            "doctrine.set": _success(doctrine_set),
        }
    )
    server = create_mcp_server(application)

    unit_response = await server.call_tool(
        "cmo_unit_set",
        {
            "unit_guid": "UNIT-1",
            "depth": -80.0,
            "throttle": "Loiter",
            "force_speed": True,
            "desired_heading": 180.0,
            "move_to": True,
            "manual_throttle": 2,
            "manual_speed": 12.0,
            "manual_altitude": -60.0,
            "hold_position": False,
            "hold_fire": True,
            "sprint_drift": True,
            "avoid_cavitation": True,
            "obey_emcon": False,
        },
    )
    mission_response = await server.call_tool(
        "cmo_mission_update",
        {
            "side_guid": "SIDE-1",
            "mission_guid": "MISSION-2",
            "destination_guid": "UNIT-DESTINATION",
            "loop_type": 1,
            "active_emcon": True,
            "check_opa": True,
            "check_wwr": False,
            "group_size": 2,
            "use_group_size": True,
            "transit_throttle_aircraft": "Cruise",
            "transit_throttle_ship": "Cruise",
            "transit_throttle_submarine": "Loiter",
            "station_throttle_aircraft": "Loiter",
            "station_throttle_ship": "Loiter",
            "station_throttle_submarine": "Loiter",
            "attack_throttle_aircraft": "Full",
            "attack_throttle_ship": "Full",
            "attack_throttle_submarine": "Full",
            "transit_altitude_aircraft": 9_000.0,
            "station_altitude_aircraft": 10_000.0,
            "attack_altitude_aircraft": 6_000.0,
            "transit_depth_submarine": -80.0,
            "station_depth_submarine": -120.0,
            "attack_depth_submarine": -60.0,
            "strike_minimum_trigger": 3,
            "strike_max_flights": 4,
            "strike_auto_planner": True,
            "strike_min_distance_aircraft": 20.0,
            "strike_max_distance_aircraft": 500.0,
            "strike_min_distance_ship": 10.0,
            "strike_max_distance_ship": 300.0,
            "focus_on_strike": True,
            "arming_delay": "0:00:10:00",
            "mines_per_set": 4,
            "mine_spacing_m": 500.0,
            "set_spacing_m": 2_000.0,
            "laying_method": 1,
            "cargo_subtype": "transfer",
            "move_all_cargo": True,
            "allow_ground_self_delivery": False,
        },
    )
    doctrine_response = await server.call_tool(
        "cmo_doctrine_set",
        {
            "scope": "mission",
            "side_guid": "SIDE-1",
            "mission_guid": "MISSION-2",
            "engage_opportunity_targets": "inherit",
            "automatic_evasion": True,
            "ignore_plotted_course": False,
            "ignore_emcon_while_under_attack": "inherit",
            "maintain_standoff": True,
            "use_sams_in_anti_surface_mode": "inherit",
            "engaging_ambiguous_targets": "Optimistic",
            "fuel_state_planned": "Joker40Percent",
            "fuel_state_rtb": "YesLeaveGroup",
            "weapon_state_planned": "Winchester",
            "weapon_state_rtb": "YesLastUnit",
            "withdraw_on_attack": "Percent50",
            "withdraw_on_damage": "Percent25",
            "withdraw_on_defence": "Exhausted",
            "withdraw_on_fuel": "Bingo",
            "bvr_logic": 1,
            "dipping_sonar": 0,
            "use_aip": 1,
            "recharge_on_attack": 30,
            "recharge_on_patrol": 60,
        },
    )

    _assert_queued_result(unit_response, "unit.set")
    _assert_queued_result(mission_response, "mission.update")
    _assert_queued_result(doctrine_response, "doctrine.set")
    assert application.calls == [
        _Call(
            "unit.set",
            {
                "unit_guid": "UNIT-1",
                "name": None,
                "speed": None,
                "altitude": None,
                "depth": -80.0,
                "heading": None,
                "throttle": "Loiter",
                "force_speed": True,
                "desired_heading": 180.0,
                "move_to": True,
                "manual_throttle": 2,
                "manual_speed": 12.0,
                "manual_altitude": -60.0,
                "hold_position": False,
                "hold_fire": True,
                "sprint_drift": True,
                "avoid_cavitation": True,
                "obey_emcon": False,
                "course": None,
            },
            None,
        ),
        _Call(
            "mission.update",
            {
                "side_guid": "SIDE-1",
                "mission_guid": "MISSION-2",
                "destination_guid": "UNIT-DESTINATION",
                "loop_type": 1,
                "active_emcon": True,
                "check_opa": True,
                "check_wwr": False,
                "group_size": 2,
                "use_group_size": True,
                "transit_throttle_aircraft": "Cruise",
                "transit_throttle_ship": "Cruise",
                "transit_throttle_submarine": "Loiter",
                "station_throttle_aircraft": "Loiter",
                "station_throttle_ship": "Loiter",
                "station_throttle_submarine": "Loiter",
                "attack_throttle_aircraft": "Full",
                "attack_throttle_ship": "Full",
                "attack_throttle_submarine": "Full",
                "transit_altitude_aircraft": 9_000.0,
                "station_altitude_aircraft": 10_000.0,
                "attack_altitude_aircraft": 6_000.0,
                "transit_depth_submarine": -80.0,
                "station_depth_submarine": -120.0,
                "attack_depth_submarine": -60.0,
                "strike_minimum_trigger": 3,
                "strike_max_flights": 4,
                "strike_auto_planner": True,
                "strike_min_distance_aircraft": 20.0,
                "strike_max_distance_aircraft": 500.0,
                "strike_min_distance_ship": 10.0,
                "strike_max_distance_ship": 300.0,
                "focus_on_strike": True,
                "arming_delay": "0:00:10:00",
                "mines_per_set": 4,
                "mine_spacing_m": 500.0,
                "set_spacing_m": 2_000.0,
                "laying_method": 1,
                "cargo_subtype": "transfer",
                "move_all_cargo": True,
                "allow_ground_self_delivery": False,
            },
            None,
        ),
        _Call(
            "doctrine.set",
            {
                "scope": "mission",
                "side_guid": "SIDE-1",
                "unit_guid": None,
                "mission_guid": "MISSION-2",
                "engage_opportunity_targets": "inherit",
                "automatic_evasion": True,
                "ignore_plotted_course": False,
                "ignore_emcon_while_under_attack": "inherit",
                "maintain_standoff": True,
                "use_sams_in_anti_surface_mode": "inherit",
                "engaging_ambiguous_targets": "Optimistic",
                "fuel_state_planned": "Joker40Percent",
                "fuel_state_rtb": "YesLeaveGroup",
                "weapon_state_planned": "Winchester",
                "weapon_state_rtb": "YesLastUnit",
                "withdraw_on_attack": "Percent50",
                "withdraw_on_damage": "Percent25",
                "withdraw_on_defence": "Exhausted",
                "withdraw_on_fuel": "Bingo",
                "bvr_logic": 1,
                "dipping_sonar": 0,
                "use_aip": 1,
                "recharge_on_attack": 30,
                "recharge_on_patrol": 60,
            },
            None,
        ),
    ]


@pytest.mark.asyncio
async def test_tools_map_to_bridge_operations_and_return_structured_results() -> None:
    status = _status_result()
    scenario = _scenario_result()
    sides = _side_list_result()
    side_losses = _side_losses_result()
    units = _unit_list_result()
    unit = _unit_result()
    unit_set = _unit_set_result()
    unit_assignment = _unit_assign_mission_result()
    combat_status = _unit_combat_status_result()
    loadout = _unit_loadout_result()
    engagement_options = _unit_engagement_options_result()
    launch = _unit_command_result("launch")
    rtb = _unit_command_result("rtb")
    refuel = _unit_command_result("refuel")
    attack = _unit_attack_contact_result()
    contacts = _contact_list_result()
    missions = _mission_list_result()
    mission = _mission_result()
    reference_points = _reference_point_list_result()
    reference_point = _reference_point_result()
    doctrine = _doctrine_result()
    unit_add = _unit_add_result()
    unit_unassignment = _unit_unassign_mission_result()
    mission_create = _mission_create_result()
    mission_update = _mission_update_result()
    target_add = _mission_target_add_result()
    target_remove = _mission_target_remove_result()
    doctrine_set = _doctrine_set_result()
    emcon_set = _emcon_set_result()
    score = _score_result()
    application = _FakeApplication(
        {
            "bridge.status": _success(status),
            "scenario.get": _success(scenario),
            "side.list": _success(sides),
            "side.losses.get": _success(side_losses),
            "unit.list": _success(units),
            "unit.get": _success(unit),
            "unit.combat_status.get": _success(combat_status),
            "unit.loadout.get": _success(loadout),
            "unit.engagement_options.get": _success(engagement_options),
            "unit.set": _success(unit_set),
            "unit.assign_mission": _success(unit_assignment),
            "unit.loadout.set": _success(loadout),
            "unit.launch": _success(launch),
            "unit.rtb": _success(rtb),
            "unit.refuel": _success(refuel),
            "unit.attack_contact": _success(attack),
            "contact.list": _success(contacts),
            "mission.list": _success(missions),
            "mission.get": _success(mission),
            "reference_point.list": _success(reference_points),
            "reference_point.add": _success(reference_point),
            "reference_point.update": _success(reference_point),
            "doctrine.get": _success(doctrine),
            "unit.add": _success(unit_add),
            "unit.unassign_mission": _success(unit_unassignment),
            "mission.create": _success(mission_create),
            "mission.update": _success(mission_update),
            "mission.target.add": _success(target_add),
            "mission.target.remove": _success(target_remove),
            "doctrine.set": _success(doctrine_set),
            "emcon.set": _success(emcon_set),
            "lua.call": _success(score),
        }
    )
    server = create_mcp_server(application)

    status_response = await server.call_tool(
        "cmo_bridge_status",
        {"accept_lineage_id": "33333333-3333-4333-8333-333333333333"},
    )
    scenario_response = await server.call_tool("cmo_scenario_get", {})
    scenario_context_response = await server.call_tool("cmo_scenario_context_get", {})
    side_response = await server.call_tool(
        "cmo_side_list",
        {"page_size": 1, "cursor": "1"},
    )
    side_losses_response = await server.call_tool(
        "cmo_side_losses_get",
        {"side_guid": "SIDE-1"},
    )
    unit_list_response = await server.call_tool(
        "cmo_unit_list",
        {
            "side_name": "PLAAF",
            "unit_type": "Aircraft",
            "name_contains": "J-36",
            "page_size": 1,
            "cursor": "1",
        },
    )
    unit_get_response = await server.call_tool(
        "cmo_unit_get",
        {"unit_guid": "UNIT-1"},
    )
    unit_combat_status_response = await server.call_tool(
        "cmo_unit_combat_status_get",
        {"unit_guid": "UNIT-1"},
    )
    unit_loadout_get_response = await server.call_tool(
        "cmo_unit_loadout_get",
        {"unit_guid": "UNIT-1"},
    )
    unit_engagement_options_response = await server.call_tool(
        "cmo_unit_engagement_options_get",
        {
            "side_guid": "SIDE-1",
            "attacker_unit_guid": "UNIT-1",
            "contact_guid": "CONTACT-1",
            "weapon_dbid": 2001,
            "quantity": 2,
        },
    )
    unit_set_response = await server.call_tool(
        "cmo_unit_set",
        {
            "unit_guid": "UNIT-1",
            "name": "J-36 Lead",
            "speed": 500.0,
            "altitude": 11_000.0,
            "heading": 95.0,
            "course": [
                {
                    "latitude": 24.0,
                    "longitude": 122.0,
                    "altitude": 12_000.0,
                }
            ],
        },
    )
    unit_assign_mission_response = await server.call_tool(
        "cmo_unit_assign_mission",
        {
            "unit_guid": "UNIT-1",
            "mission_guid": "MISSION-1",
            "escort": True,
        },
    )
    unit_loadout_set_response = await server.call_tool(
        "cmo_unit_loadout_set",
        {
            "unit_guid": "UNIT-1",
            "loadout_dbid": 12345,
            "time_to_ready_minutes": 30.0,
            "ignore_magazines": True,
            "exclude_optional_weapons": True,
        },
    )
    unit_launch_response = await server.call_tool(
        "cmo_unit_launch",
        {"unit_guid": "UNIT-1"},
    )
    unit_rtb_response = await server.call_tool(
        "cmo_unit_rtb",
        {"unit_guid": "UNIT-1"},
    )
    unit_refuel_response = await server.call_tool(
        "cmo_unit_refuel",
        {
            "unit_guid": "UNIT-1",
            "tanker_mission_guids": ["MISSION-TANKER-1", "MISSION-TANKER-2"],
        },
    )
    unit_attack_contact_response = await server.call_tool(
        "cmo_unit_attack_contact",
        {
            "side_guid": "SIDE-1",
            "attacker_unit_guid": "UNIT-1",
            "contact_guid": "CONTACT-1",
            "mode": "manual_weapon",
            "mount_dbid": 3001,
            "weapon_dbid": 2001,
            "quantity": 2,
            "allow_out_of_nominal_range": True,
        },
    )
    contact_response = await server.call_tool(
        "cmo_contact_list",
        {
            "side_guid": "SIDE-1",
            "contact_type": "Air",
            "page_size": 1,
        },
    )
    mission_list_response = await server.call_tool(
        "cmo_mission_list",
        {
            "side_name": "PLAAF",
            "mission_class": "patrol",
            "page_size": 1,
        },
    )
    mission_get_response = await server.call_tool(
        "cmo_mission_get",
        {"side_guid": "SIDE-1", "mission_name": "CAP"},
    )
    reference_point_list_response = await server.call_tool(
        "cmo_reference_point_list",
        {"side_guid": "SIDE-1", "page_size": 25},
    )
    reference_point_add_response = await server.call_tool(
        "cmo_reference_point_add",
        {
            "side_guid": "SIDE-1",
            "name": "Northwest",
            "latitude": 24.0,
            "longitude": 122.0,
        },
    )
    reference_point_update_response = await server.call_tool(
        "cmo_reference_point_update",
        {
            "side_guid": "SIDE-1",
            "reference_point_guid": "RP-1",
            "latitude": 24.0,
            "longitude": 122.0,
        },
    )
    doctrine_get_response = await server.call_tool(
        "cmo_doctrine_get",
        {
            "scope": "mission",
            "side_guid": "SIDE-1",
            "mission_guid": "MISSION-1",
            "actual": True,
        },
    )
    unit_add_response = await server.call_tool(
        "cmo_unit_add",
        {
            "side_guid": "SIDE-1",
            "unit_type": "Aircraft",
            "dbid": 6611,
            "name": "J-36 #2",
            "base_guid": "BASE-1",
            "loadout_dbid": 12345,
        },
    )
    unit_unassign_mission_response = await server.call_tool(
        "cmo_unit_unassign_mission",
        {"unit_guid": "UNIT-1"},
    )
    mission_create_response = await server.call_tool(
        "cmo_mission_create",
        {
            "side_guid": "SIDE-1",
            "name": "North CAP",
            "details": {
                "mission_class": "patrol",
                "patrol_type": "aaw",
                "reference_point_guids": ["RP-1", "RP-2", "RP-3", "RP-4"],
            },
        },
    )
    mission_update_response = await server.call_tool(
        "cmo_mission_update",
        {
            "side_guid": "SIDE-1",
            "mission_guid": "MISSION-2",
            "active": True,
            "flight_size": 2,
            "use_flight_size": True,
            "minimum_aircraft_required": 2,
            "on_station": 1,
            "one_third_rule": False,
            "reference_point_guids": ["RP-1", "RP-2", "RP-3", "RP-4"],
            "prosecution_zone_reference_point_guids": ["RP-5", "RP-6", "RP-7"],
        },
    )
    mission_target_add_response = await server.call_tool(
        "cmo_mission_target_add",
        {
            "side_guid": "SIDE-1",
            "mission_guid": "MISSION-2",
            "target_guid": "CONTACT-1",
        },
    )
    mission_target_remove_response = await server.call_tool(
        "cmo_mission_target_remove",
        {
            "side_guid": "SIDE-1",
            "mission_guid": "MISSION-2",
            "target_guid": "CONTACT-1",
        },
    )
    doctrine_set_response = await server.call_tool(
        "cmo_doctrine_set",
        {
            "scope": "mission",
            "side_guid": "SIDE-1",
            "mission_guid": "MISSION-2",
            "weapon_control_air": "inherit",
        },
    )
    emcon_set_response = await server.call_tool(
        "cmo_emcon_set",
        {
            "scope": "mission",
            "target_guid": "MISSION-2",
            "inherit": True,
        },
    )
    score_response = await server.call_tool(
        "cmo_score_get",
        {"side": "PLAAF"},
    )

    assert _structured_result(status_response) == status
    assert _structured_result(scenario_response) == scenario
    assert _structured_result(scenario_context_response) == _scenario_context_result()
    assert _structured_result(side_response) == sides
    assert _structured_result(side_losses_response) == side_losses
    assert _structured_result(unit_list_response) == units
    assert _structured_result(unit_get_response) == {**unit, "course": None}
    assert _structured_result(unit_combat_status_response) == combat_status
    assert _structured_result(unit_loadout_get_response) == loadout
    assert _structured_result(unit_engagement_options_response) == engagement_options
    _assert_queued_result(unit_set_response, "unit.set")
    _assert_queued_result(unit_assign_mission_response, "unit.assign_mission")
    _assert_queued_result(unit_loadout_set_response, "unit.loadout.set")
    _assert_queued_result(unit_launch_response, "unit.launch")
    _assert_queued_result(unit_rtb_response, "unit.rtb")
    _assert_queued_result(unit_refuel_response, "unit.refuel")
    _assert_queued_result(unit_attack_contact_response, "unit.attack_contact")
    assert _structured_result(contact_response) == contacts
    assert _structured_result(mission_list_response) == missions
    assert _structured_result(mission_get_response) == mission
    assert _structured_result(reference_point_list_response) == reference_points
    _assert_queued_result(reference_point_add_response, "reference_point.add")
    _assert_queued_result(reference_point_update_response, "reference_point.update")
    assert _structured_result(doctrine_get_response) == doctrine
    _assert_queued_result(unit_add_response, "unit.add")
    _assert_queued_result(unit_unassign_mission_response, "unit.unassign_mission")
    _assert_queued_result(mission_create_response, "mission.create")
    _assert_queued_result(mission_update_response, "mission.update")
    _assert_queued_result(mission_target_add_response, "mission.target.add")
    _assert_queued_result(mission_target_remove_response, "mission.target.remove")
    _assert_queued_result(doctrine_set_response, "doctrine.set")
    _assert_queued_result(emcon_set_response, "emcon.set")
    assert _structured_result(score_response) == score
    assert application.calls == [
        _Call(
            "bridge.status",
            {"accept_lineage_id": "33333333-3333-4333-8333-333333333333"},
            None,
        ),
        _Call("scenario.get", {}, None),
        _Call("side.list", {"page_size": 1, "cursor": "1"}, None),
        _Call(
            "side.losses.get",
            {"side_guid": "SIDE-1", "side_name": None},
            None,
        ),
        _Call(
            "unit.list",
            {
                "side_guid": None,
                "side_name": "PLAAF",
                "page_size": 1,
                "cursor": "1",
                "unit_type": "Aircraft",
                "name_contains": "J-36",
            },
            None,
        ),
        _Call(
            "unit.get",
            {
                "unit_guid": "UNIT-1",
                "side_guid": None,
                "side_name": None,
                "unit_name": None,
            },
            None,
        ),
        _Call(
            "unit.combat_status.get",
            {"unit_guid": "UNIT-1"},
            None,
        ),
        _Call(
            "unit.loadout.get",
            {"unit_guid": "UNIT-1"},
            None,
        ),
        _Call(
            "unit.engagement_options.get",
            {
                "side_guid": "SIDE-1",
                "attacker_unit_guid": "UNIT-1",
                "contact_guid": "CONTACT-1",
                "weapon_dbid": 2001,
                "mount_dbid": None,
                "quantity": 2,
            },
            None,
        ),
        _Call(
            "unit.set",
            {
                "unit_guid": "UNIT-1",
                "name": "J-36 Lead",
                "speed": 500.0,
                "altitude": 11_000.0,
                "depth": None,
                "heading": 95.0,
                "throttle": None,
                "force_speed": None,
                "desired_heading": None,
                "move_to": None,
                "manual_throttle": None,
                "manual_speed": None,
                "manual_altitude": None,
                "hold_position": None,
                "hold_fire": None,
                "sprint_drift": None,
                "avoid_cavitation": None,
                "obey_emcon": None,
                "course": [
                    {
                        "latitude": 24.0,
                        "longitude": 122.0,
                        "altitude": 12_000.0,
                    }
                ],
            },
            None,
        ),
        _Call(
            "unit.assign_mission",
            {
                "unit_guid": "UNIT-1",
                "mission_guid": "MISSION-1",
                "escort": True,
            },
            None,
        ),
        _Call(
            "unit.loadout.set",
            {
                "unit_guid": "UNIT-1",
                "loadout_dbid": 12345,
                "time_to_ready_minutes": 30.0,
                "ignore_magazines": True,
                "exclude_optional_weapons": True,
            },
            None,
        ),
        _Call(
            "unit.launch",
            {"unit_guid": "UNIT-1"},
            None,
        ),
        _Call(
            "unit.rtb",
            {"unit_guid": "UNIT-1"},
            None,
        ),
        _Call(
            "unit.refuel",
            {
                "unit_guid": "UNIT-1",
                "tanker_guid": None,
                "tanker_mission_guids": ["MISSION-TANKER-1", "MISSION-TANKER-2"],
            },
            None,
        ),
        _Call(
            "unit.attack_contact",
            {
                "side_guid": "SIDE-1",
                "attacker_unit_guid": "UNIT-1",
                "contact_guid": "CONTACT-1",
                "mode": "manual_weapon",
                "mount_dbid": 3001,
                "weapon_dbid": 2001,
                "quantity": 2,
                "allow_out_of_nominal_range": True,
            },
            None,
        ),
        _Call(
            "contact.list",
            {
                "side_guid": "SIDE-1",
                "side_name": None,
                "page_size": 1,
                "cursor": None,
                "contact_type": "Air",
            },
            None,
        ),
        _Call(
            "mission.list",
            {
                "side_guid": None,
                "side_name": "PLAAF",
                "page_size": 1,
                "cursor": None,
                "mission_class": "patrol",
                "category": None,
            },
            None,
        ),
        _Call(
            "mission.get",
            {
                "side_guid": "SIDE-1",
                "side_name": None,
                "mission_guid": None,
                "mission_name": "CAP",
            },
            None,
        ),
        _Call(
            "reference_point.list",
            {
                "side_guid": "SIDE-1",
                "side_name": None,
                "page_size": 25,
                "cursor": None,
            },
            None,
        ),
        _Call(
            "reference_point.add",
            {
                "side_guid": "SIDE-1",
                "name": "Northwest",
                "latitude": 24.0,
                "longitude": 122.0,
                "relative_to_type": None,
                "relative_to_guid": None,
                "relative_bearing_deg": None,
                "relative_distance_nm": None,
                "bearing_type": None,
            },
            None,
        ),
        _Call(
            "reference_point.update",
            {
                "side_guid": "SIDE-1",
                "reference_point_guid": "RP-1",
                "name": None,
                "latitude": 24.0,
                "longitude": 122.0,
                "relative_to_type": None,
                "relative_to_guid": None,
                "relative_bearing_deg": None,
                "relative_distance_nm": None,
                "bearing_type": None,
                "clear_relative": False,
            },
            None,
        ),
        _Call(
            "doctrine.get",
            {
                "scope": "mission",
                "side_guid": "SIDE-1",
                "unit_guid": None,
                "mission_guid": "MISSION-1",
                "actual": True,
            },
            None,
        ),
        _Call(
            "unit.add",
            {
                "side_guid": "SIDE-1",
                "unit_type": "Aircraft",
                "dbid": 6611,
                "name": "J-36 #2",
                "base_guid": "BASE-1",
                "latitude": None,
                "longitude": None,
                "altitude": None,
                "loadout_dbid": 12345,
            },
            None,
        ),
        _Call(
            "unit.unassign_mission",
            {"unit_guid": "UNIT-1"},
            None,
        ),
        _Call(
            "mission.create",
            {
                "side_guid": "SIDE-1",
                "name": "North CAP",
                "category": "mission",
                "parent_task_pool_guid": None,
                "details": {
                    "mission_class": "patrol",
                    "patrol_type": "aaw",
                    "reference_point_guids": ["RP-1", "RP-2", "RP-3", "RP-4"],
                },
            },
            None,
        ),
        _Call(
            "mission.update",
            {
                "side_guid": "SIDE-1",
                "mission_guid": "MISSION-2",
                "active": True,
                "flight_size": 2,
                "use_flight_size": True,
                "minimum_aircraft_required": 2,
                "on_station": 1,
                "one_third_rule": False,
                "reference_point_guids": ["RP-1", "RP-2", "RP-3", "RP-4"],
                "prosecution_zone_reference_point_guids": ["RP-5", "RP-6", "RP-7"],
            },
            None,
        ),
        _Call(
            "mission.target.add",
            {
                "side_guid": "SIDE-1",
                "mission_guid": "MISSION-2",
                "target_guid": "CONTACT-1",
            },
            None,
        ),
        _Call(
            "mission.target.remove",
            {
                "side_guid": "SIDE-1",
                "mission_guid": "MISSION-2",
                "target_guid": "CONTACT-1",
            },
            None,
        ),
        _Call(
            "doctrine.set",
            {
                "scope": "mission",
                "side_guid": "SIDE-1",
                "unit_guid": None,
                "mission_guid": "MISSION-2",
                "weapon_control_air": "inherit",
            },
            None,
        ),
        _Call(
            "emcon.set",
            {
                "scope": "mission",
                "target_guid": "MISSION-2",
                "inherit": True,
                "radar": None,
                "sonar": None,
                "oecm": None,
            },
            None,
        ),
        _Call(
            "lua.call",
            {
                "function": "ScenEdit_GetScore",
                "arguments": {"side": "PLAAF"},
            },
            None,
        ),
    ]


@pytest.mark.asyncio
async def test_failed_outcome_is_exposed_as_a_structured_tool_error() -> None:
    error: dict[str, JsonValue] = {
        "code": "CMO_NOT_RUNNING",
        "message": "CMO is not running",
        "details": {"hint": "launch CMO and load a scenario"},
    }
    application = _FakeApplication({"scenario.get": _failure(error)})
    server = create_mcp_server(application)

    with pytest.raises(ToolError) as caught:
        await server.call_tool("cmo_scenario_get", {})

    prefix = "Error executing tool cmo_scenario_get: "
    message = str(caught.value)
    assert message.startswith(prefix)
    assert _ERROR_ADAPTER.validate_json(message.removeprefix(prefix)) == error
    assert application.calls == [_Call("scenario.get", {}, None)]
