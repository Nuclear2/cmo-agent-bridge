from __future__ import annotations

import json
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import cast
from uuid import UUID

import pytest
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import JsonValue

from cmo_agent_bridge.application.models import InvocationOutcome
from cmo_agent_bridge.application.queue_models import (
    QueuedOperationReceipt,
    QueuedOperationState,
)
from cmo_agent_bridge.scenario_authoring_mcp import register_scenario_authoring_tools


_TOOL_NAMES = {
    "cmo_scenario_weather_get",
    "cmo_scenario_weather_set",
    "cmo_scenario_title_set",
    "cmo_scenario_timeline_set",
    "cmo_side_add",
    "cmo_side_options_set",
    "cmo_side_posture_set",
    "cmo_score_set",
    "cmo_editor_object_get",
    "cmo_editor_object_delete_preview",
    "cmo_editor_object_delete_confirm",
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


@dataclass(frozen=True, slots=True)
class _Call:
    operation: str
    arguments: dict[str, JsonValue]
    confirmation_token: str | None


class _FakeApplication:
    def __init__(self, outcomes: Sequence[InvocationOutcome]) -> None:
        self._outcomes = deque(outcomes)
        self.calls: list[_Call] = []
        self.submissions: list[_Call] = []
        self._submitted_count = 0

    async def execute(
        self,
        operation: str,
        arguments: Mapping[str, JsonValue],
        *,
        confirmation_token: str | None = None,
    ) -> InvocationOutcome:
        self.calls.append(_Call(operation, dict(arguments), confirmation_token))
        if not self._outcomes:
            raise AssertionError(f"no queued outcome for {operation}")
        return self._outcomes.popleft()

    async def submit(
        self,
        operation: str,
        arguments: Mapping[str, JsonValue],
    ) -> QueuedOperationReceipt:
        call = _Call(operation, dict(arguments), None)
        self.calls.append(call)
        self.submissions.append(call)
        if self._outcomes:
            self._outcomes.popleft()
        self._submitted_count += 1
        return QueuedOperationReceipt(
            request_id=UUID(int=self._submitted_count),
            operation=operation,
            sequence=self._submitted_count,
            state=QueuedOperationState.QUEUED,
            submitted_at_ms=0,
        )


def _success(result: JsonValue) -> InvocationOutcome:
    return InvocationOutcome(
        protocol="cmo-agent-bridge/1",
        request_id=None,
        ok=True,
        result=result,
        error=None,
    )


def _server(application: _FakeApplication) -> FastMCP[None]:
    server: FastMCP[None] = FastMCP("Scenario authoring test", log_level="ERROR")
    register_scenario_authoring_tools(server, application)
    return server


def _weather_result() -> dict[str, JsonValue]:
    return {
        "temperature_c": 18.5,
        "rainfall": 4.0,
        "undercloud_fraction": 0.25,
        "sea_state": 3,
    }


def _scenario_result() -> dict[str, JsonValue]:
    return {
        "guid": "SCENARIO-1",
        "title": "Northern Shield",
        "file_name": "northern-shield.scen",
        "file_name_path": "C:\\CMO\\Scenarios",
        "current_time": "2026/7/16 12:00:00",
        "current_time_seconds": 1_784_203_200.0,
        "start_time": "2026/7/16 10:00:00",
        "start_time_seconds": 1_784_196_000.0,
        "duration": "1.00:00:00",
        "duration_seconds": 86_400.0,
        "complexity": 2,
        "difficulty": 3,
        "setting": "Pacific",
        "database": "DB3K_517.db3",
        "save_version": "Command: Modern Operations Build 1868",
        "started": False,
        "player_side_guid": "SIDE-BLUE",
        "time_compression": 0.0,
        "campaign_score": 0,
    }


def _side_result() -> dict[str, JsonValue]:
    return {
        "guid": "SIDE-1",
        "name": "Blue",
        "awareness": "Normal",
        "proficiency": "Veteran",
        "computer_controlled_only": False,
        "unit_count": 0,
        "contact_count": 0,
        "mission_count": 0,
    }


def _authoring_result(operation: str = "authoring") -> dict[str, JsonValue]:
    return {"operation": operation, "accepted": True, "data": {}}


def _preview_result(
    operation: str,
    target_guid: str,
    target_type: str,
    token: str,
) -> dict[str, JsonValue]:
    return {
        "operation": operation,
        "target_guid": target_guid,
        "target_name": "Target",
        "target_type": target_type,
        "impact": "Permanently deletes the selected object.",
        "reserved_activation_candidate": "11111111-1111-4111-8111-111111111111",
        "confirmation_token": token,
        "expires_at_utc": "2026-07-16T12:05:00Z",
    }


def _lua_call(function: str, arguments: dict[str, JsonValue]) -> _Call:
    return _Call(
        "lua.call",
        {"function": function, "arguments": arguments},
        None,
    )


@pytest.mark.asyncio
async def test_registers_the_complete_scenario_authoring_surface() -> None:
    server = _server(_FakeApplication([]))

    tools = await server.list_tools()

    assert {tool.name for tool in tools} == _TOOL_NAMES


@pytest.mark.asyncio
async def test_side_options_schema_exposes_official_enums_and_descriptions() -> None:
    server = _server(_FakeApplication([]))
    tools = {tool.name: tool for tool in await server.list_tools()}
    schema = cast(dict[str, object], tools["cmo_side_options_set"].inputSchema)
    properties = cast(dict[str, object], schema["properties"])

    expected = {
        "awareness": {
            "Blind",
            "Normal",
            "AutoSideID",
            "AutoSideAndUnitID",
            "Omniscient",
            -1,
            0,
            1,
            2,
            3,
        },
        "proficiency": {
            "Novice",
            "Cadet",
            "Regular",
            "Veteran",
            "Ace",
            0,
            1,
            2,
            3,
            4,
        },
    }

    def enum_values(schema: dict[str, object]) -> set[object]:
        values = set(cast(list[object], schema.get("enum", [])))
        for branch in cast(list[object], schema.get("anyOf", [])):
            values.update(enum_values(cast(dict[str, object], branch)))
        return values

    for field_name, expected_values in expected.items():
        field_schema = cast(dict[str, object], properties[field_name])
        branches = cast(list[object], field_schema["anyOf"])
        value_branch = next(
            cast(dict[str, object], branch)
            for branch in branches
            if cast(dict[str, object], branch).get("type") != "null"
        )
        assert enum_values(field_schema) == expected_values
        assert "CMO side" in str(value_branch["description"])


@pytest.mark.asyncio
async def test_event_component_schema_exposes_official_types_and_parameter_contract() -> None:
    server = _server(_FakeApplication([]))
    tools = {tool.name: tool for tool in await server.list_tools()}
    schema = cast(dict[str, object], tools["cmo_event_component_set"].inputSchema)
    properties = cast(dict[str, object], schema["properties"])
    event_list_schema = cast(dict[str, object], tools["cmo_event_list"].inputSchema)
    event_list_properties = cast(dict[str, object], event_list_schema["properties"])
    assert cast(dict[str, object], event_list_properties["level"])["enum"] == [0, 1, 2, 3, 4]
    component_schema = cast(dict[str, object], properties["component_type"])
    branches = cast(list[object], component_schema["anyOf"])
    enum_sets = [
        set(cast(list[object], cast(dict[str, object], branch)["enum"]))
        for branch in branches
        if "enum" in cast(dict[str, object], branch)
    ]

    assert {
        "Points",
        "RandomTime",
        "RegularTime",
        "ScenEnded",
        "ScenLoaded",
        "Time",
        "UnitDamaged",
        "UnitDestroyed",
        "UnitDetected",
        "UnitEmissions",
        "UnitEntersArea",
        "UnitRemainsInArea",
        "UnitBaseStatus",
        "UnitCargoMoved",
    } in enum_sets
    assert {"LuaScript", "ScenHasStarted", "SidePosture"} in enum_sets
    assert {
        "ChangeMissionStatus",
        "EndScenario",
        "LuaScript",
        "Message",
        "Points",
        "TeleportInArea",
    } in enum_sets
    assert (
        "official type-specific fields"
        in str(cast(dict[str, object], properties["parameters"])["description"]).lower()
    )
    description = str(tools["cmo_event_component_set"].description)
    assert "Message=SideID+Text" in description
    assert "UnitCargoMoved=CargoFilter plus at least one" in description
    assert "lists the selected component" in description
    assert "exactly match the listed component type" in description
    parameter_schema = cast(dict[str, object], properties["parameters"])
    parameter_branches = cast(list[object], parameter_schema["anyOf"])
    parameter_refs = {
        cast(dict[str, object], branch).get("$ref")
        for branch in parameter_branches
        if cast(dict[str, object], branch).get("type") != "null"
    }
    assert len(parameter_refs) == 23

    definitions = cast(dict[str, object], schema["$defs"])
    target_filter = cast(dict[str, object], definitions["EventTargetFilter"])
    cargo_filter = cast(dict[str, object], definitions["EventCargoFilter"])
    assert target_filter["additionalProperties"] is False
    assert cargo_filter["additionalProperties"] is False
    assert set(cast(dict[str, object], target_filter["properties"])) == {
        "TargetSide",
        "TargetType",
        "TargetSubType",
        "SpecificUnitClass",
        "SpecificUnitID",
    }
    cargo_target_type = cast(
        dict[str, object],
        cast(dict[str, object], cargo_filter["properties"])["TargetType"],
    )
    cargo_enums = [
        cast(dict[str, object], branch).get("enum")
        for branch in cast(list[object], cargo_target_type["anyOf"])
    ]
    assert [0, 1000, 2000, 3000, 4000, 5000] in cargo_enums

    regular_time = cast(dict[str, object], definitions["EventRegularTimeTriggerParameters"])
    interval = cast(
        dict[str, object], cast(dict[str, object], regular_time["properties"])["Interval"]
    )
    integer_interval = next(
        cast(dict[str, object], branch)
        for branch in cast(list[object], interval["anyOf"])
        if cast(dict[str, object], branch).get("type") == "integer"
    )
    assert integer_interval["minimum"] == 0
    assert "maximum" not in integer_interval


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["add", "update"])
@pytest.mark.parametrize("interval", [0, "0"])
async def test_regular_time_zero_preset_submits_unchanged(mode: str, interval: int | str) -> None:
    application = _FakeApplication([])
    server = _server(application)

    await server.call_tool(
        "cmo_event_component_set",
        {
            "kind": "trigger",
            "mode": mode,
            "component_id_or_name": "Every second",
            "component_type": "RegularTime",
            "parameters": {"Interval": interval},
        },
    )

    assert application.submissions == [
        _lua_call(
            "ScenEdit_SetTrigger",
            {
                "mode": mode,
                "component_id_or_name": "Every second",
                "component_type": "RegularTime",
                "new_description": None,
                "parameters_json": json.dumps({"Interval": interval}, separators=(",", ":")),
            },
        )
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "component_type"),
    [
        ("trigger", "Message"),
        ("condition", "UnitDestroyed"),
        ("action", "ScenHasStarted"),
        ("action", "UnknownAction"),
    ],
)
async def test_event_component_types_are_rejected_before_submission(
    kind: str,
    component_type: str,
) -> None:
    application = _FakeApplication([])
    server = _server(application)

    with pytest.raises(ToolError):
        await server.call_tool(
            "cmo_event_component_set",
            {
                "kind": kind,
                "mode": "add",
                "component_id_or_name": "Invalid component",
                "component_type": component_type,
            },
        )

    assert application.calls == []


@pytest.mark.asyncio
async def test_event_component_update_parameters_require_type_hint() -> None:
    application = _FakeApplication([])
    server = _server(application)

    with pytest.raises(ToolError, match="component update parameters require component_type"):
        await server.call_tool(
            "cmo_event_component_set",
            {
                "kind": "action",
                "mode": "update",
                "component_id_or_name": "ACTION-1",
                "parameters": {"Text": "Updated"},
            },
        )

    assert application.calls == []


@pytest.mark.asyncio
async def test_event_component_update_serializes_canonical_parameters() -> None:
    application = _FakeApplication([_success(_authoring_result())])
    server = _server(application)

    await server.call_tool(
        "cmo_event_component_set",
        {
            "kind": "trigger",
            "mode": "update",
            "component_id_or_name": "TRIGGER-1",
            "component_type": "UnitDestroyed",
            "parameters": {"TargetFilter": {"SpecificUnit": "UNIT-1"}},
        },
    )

    assert application.calls == [
        _lua_call(
            "ScenEdit_SetTrigger",
            {
                "mode": "update",
                "component_id_or_name": "TRIGGER-1",
                "component_type": "UnitDestroyed",
                "new_description": None,
                "parameters_json": '{"TargetFilter":{"SpecificUnitID":"UNIT-1"}}',
            },
        )
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {
            "kind": "action",
            "mode": "add",
            "component_id_or_name": "Empty message",
            "component_type": "Message",
        },
        {
            "kind": "trigger",
            "mode": "add",
            "component_id_or_name": "Cargo without limit",
            "component_type": "UnitCargoMoved",
            "parameters": {"CargoFilter": {"TargetType": "Personnel"}},
        },
        {
            "kind": "action",
            "mode": "update",
            "component_id_or_name": "ACTION-1",
        },
    ],
)
async def test_event_component_safe_minimum_is_enforced_before_submission(
    payload: dict[str, JsonValue],
) -> None:
    application = _FakeApplication([])
    server = _server(application)

    with pytest.raises(ToolError):
        await server.call_tool("cmo_event_component_set", payload)

    assert application.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("limit_field", ["TargetLimitReceived", "TargetLimitSent"])
async def test_event_component_cargo_add_accepts_either_limit(
    limit_field: str,
) -> None:
    application = _FakeApplication([])
    server = _server(application)

    await server.call_tool(
        "cmo_event_component_set",
        {
            "kind": "trigger",
            "mode": "add",
            "component_id_or_name": f"Cargo {limit_field}",
            "component_type": "UnitCargoMoved",
            "parameters": {
                "CargoFilter": {"TargetType": "Personnel"},
                limit_field: 0,
            },
        },
    )

    parameters_json = json.dumps(
        {
            "CargoFilter": {"TargetType": "Personnel"},
            limit_field: 0,
        },
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    assert application.calls == [
        _lua_call(
            "ScenEdit_SetTrigger",
            {
                "mode": "add",
                "component_id_or_name": f"Cargo {limit_field}",
                "component_type": "UnitCargoMoved",
                "new_description": None,
                "parameters_json": parameters_json,
            },
        )
    ]


@pytest.mark.asyncio
async def test_all_authoring_tools_map_arguments_to_the_application_port() -> None:
    weather = _weather_result()
    scenario = _scenario_result()
    side = _side_result()
    authoring = _authoring_result()
    application = _FakeApplication(
        [
            _success(weather),
            _success(weather),
            _success(scenario),
            _success(scenario),
            _success(side),
            _success(side),
            _success({"side_a_guid": "SIDE-1", "side_b_guid": "SIDE-2", "posture": "H"}),
            _success({"side": "Blue", "score": 250}),
            *[_success(authoring) for _ in range(7)],
            _success(_preview_result("unit.delete", "UNIT-1", "unit", "UNIT-TOKEN")),
            _success(
                {
                    "deleted_guid": "UNIT-1",
                    "deleted_name": "Aircraft 1",
                    "object_kind": "unit",
                }
            ),
            _success(_preview_result("mission.delete", "MISSION-1", "mission", "MISSION-TOKEN")),
            _success(
                {
                    "deleted_guid": "MISSION-1",
                    "deleted_name": "CAP",
                    "object_kind": "mission",
                }
            ),
        ]
    )
    server = _server(application)

    await server.call_tool("cmo_scenario_weather_get", {})
    await server.call_tool(
        "cmo_scenario_weather_set",
        {
            "temperature_c": 18.5,
            "rainfall": 4.0,
            "undercloud_fraction": 0.25,
            "sea_state": 3,
        },
    )
    await server.call_tool("cmo_scenario_title_set", {"title": "Northern Shield"})
    await server.call_tool(
        "cmo_scenario_timeline_set",
        {
            "current_time": "2026-07-16T12:00:00",
            "start_time": "2026-07-16T10:00:00",
            "duration": "1:00:00",
        },
    )
    await server.call_tool("cmo_side_add", {"name": "Blue"})
    await server.call_tool(
        "cmo_side_options_set",
        {
            "side_guid": "SIDE-1",
            "awareness": "Normal",
            "proficiency": 4,
            "auto_track_civilians": True,
            "collective_responsibility": False,
            "computer_controlled_only": False,
        },
    )
    await server.call_tool(
        "cmo_side_posture_set",
        {"side_a_guid": "SIDE-1", "side_b_guid": "SIDE-2", "posture": "H"},
    )
    await server.call_tool(
        "cmo_score_set",
        {"side": "Blue", "score": 250, "reason": "Primary objective achieved"},
    )
    await server.call_tool("cmo_event_list", {"level": 4})
    await server.call_tool(
        "cmo_event_get",
        {"event_id_or_name": "EVENT-1", "level": 2},
    )
    await server.call_tool(
        "cmo_event_set",
        {
            "mode": "update",
            "event_id_or_name": "EVENT-1",
            "new_description": "Enemy detected",
            "active": True,
            "shown": True,
            "repeatable": False,
            "probability": 75,
        },
    )
    await server.call_tool(
        "cmo_event_component_set",
        {
            "kind": "action",
            "mode": "add",
            "component_id_or_name": "Run Lua",
            "component_type": "LuaScript",
            "new_description": "Update state",
            "parameters": {
                "ScriptText": "local x = 1\nreturn x",
            },
        },
    )
    await server.call_tool(
        "cmo_event_component_link",
        {
            "kind": "action",
            "mode": "replace",
            "event_id_or_name": "EVENT-1",
            "component_id_or_name": "ACTION-1",
            "replacement_id_or_name": "ACTION-2",
        },
    )
    await server.call_tool(
        "cmo_special_action_create",
        {
            "side_guid": "SIDE-1",
            "name": "Request support",
            "script_text": "print('request')\nreturn true",
            "description": "Request external support",
        },
    )
    await server.call_tool(
        "cmo_special_action_update",
        {
            "side_guid": "SIDE-1",
            "action_id_or_name": "ACTION-1",
            "mode": "update",
            "new_name": "Request immediate support",
            "description": "Updated",
            "active": True,
            "repeatable": True,
            "script_text": "print('updated')\rreturn true",
        },
    )
    await server.call_tool("cmo_unit_delete_preview", {"unit_guid": "UNIT-1"})
    await server.call_tool(
        "cmo_unit_delete_confirm",
        {"unit_guid": "UNIT-1", "confirmation_token": "UNIT-TOKEN"},
    )
    await server.call_tool(
        "cmo_mission_delete_preview",
        {"side_guid": "SIDE-1", "mission_guid": "MISSION-1"},
    )
    await server.call_tool(
        "cmo_mission_delete_confirm",
        {
            "side_guid": "SIDE-1",
            "mission_guid": "MISSION-1",
            "confirmation_token": "MISSION-TOKEN",
        },
    )

    component_json = json.dumps(
        {"ScriptText": "local x = 1\r\nreturn x"},
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    assert application.calls == [
        _lua_call("ScenEdit_GetWeather", {}),
        _lua_call(
            "ScenEdit_SetWeather",
            {
                "temperature_c": 18.5,
                "rainfall": 4.0,
                "undercloud_fraction": 0.25,
                "sea_state": 3,
            },
        ),
        _lua_call("SetScenarioTitle", {"title": "Northern Shield"}),
        _lua_call(
            "ScenEdit_SetTime",
            {
                "current_time": "2026-07-16T12:00:00",
                "start_time": "2026-07-16T10:00:00",
                "duration": "1:00:00",
            },
        ),
        _lua_call("ScenEdit_AddSide", {"name": "Blue"}),
        _lua_call(
            "ScenEdit_SetSideOptions",
            {
                "side_guid": "SIDE-1",
                "awareness": "Normal",
                "proficiency": 4,
                "auto_track_civilians": True,
                "collective_responsibility": False,
                "computer_controlled_only": False,
            },
        ),
        _lua_call(
            "ScenEdit_SetSidePosture",
            {"side_a_guid": "SIDE-1", "side_b_guid": "SIDE-2", "posture": "H"},
        ),
        _lua_call(
            "ScenEdit_SetScore",
            {"side": "Blue", "score": 250, "reason": "Primary objective achieved"},
        ),
        _lua_call("ScenEdit_GetEvents", {"level": 4}),
        _lua_call(
            "ScenEdit_GetEvent",
            {"event_id_or_name": "EVENT-1", "level": 2},
        ),
        _lua_call(
            "ScenEdit_SetEvent",
            {
                "mode": "update",
                "event_id_or_name": "EVENT-1",
                "new_description": "Enemy detected",
                "active": True,
                "shown": True,
                "repeatable": False,
                "probability": 75,
            },
        ),
        _lua_call(
            "ScenEdit_SetAction",
            {
                "mode": "add",
                "component_id_or_name": "Run Lua",
                "component_type": "LuaScript",
                "new_description": "Update state",
                "parameters_json": component_json,
            },
        ),
        _lua_call(
            "ScenEdit_SetEventAction",
            {
                "mode": "replace",
                "event_id_or_name": "EVENT-1",
                "component_id_or_name": "ACTION-1",
                "replacement_id_or_name": "ACTION-2",
            },
        ),
        _lua_call(
            "ScenEdit_AddSpecialAction",
            {
                "side_guid": "SIDE-1",
                "name": "Request support",
                "description": "Request external support",
                "active": False,
                "repeatable": False,
                "script_text": "print('request')\r\nreturn true",
            },
        ),
        _lua_call(
            "ScenEdit_SetSpecialAction",
            {
                "side_guid": "SIDE-1",
                "action_id_or_name": "ACTION-1",
                "mode": "update",
                "new_name": "Request immediate support",
                "description": "Updated",
                "active": True,
                "repeatable": True,
                "script_text": "print('updated')\r\nreturn true",
            },
        ),
        _Call("unit.delete", {"unit_guid": "UNIT-1"}, None),
        _Call("unit.delete", {"unit_guid": "UNIT-1"}, "UNIT-TOKEN"),
        _Call(
            "mission.delete",
            {"side_guid": "SIDE-1", "mission_guid": "MISSION-1"},
            None,
        ),
        _Call(
            "mission.delete",
            {"side_guid": "SIDE-1", "mission_guid": "MISSION-1"},
            "MISSION-TOKEN",
        ),
    ]
    assert [call.arguments["function"] for call in application.submissions] == [
        "ScenEdit_SetWeather",
        "SetScenarioTitle",
        "ScenEdit_SetTime",
        "ScenEdit_AddSide",
        "ScenEdit_SetSideOptions",
        "ScenEdit_SetSidePosture",
        "ScenEdit_SetScore",
        "ScenEdit_SetEvent",
        "ScenEdit_SetAction",
        "ScenEdit_SetEventAction",
        "ScenEdit_AddSpecialAction",
        "ScenEdit_SetSpecialAction",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "component_function", "link_function"),
    [
        ("trigger", "ScenEdit_SetTrigger", "ScenEdit_SetEventTrigger"),
        ("condition", "ScenEdit_SetCondition", "ScenEdit_SetEventCondition"),
        ("action", "ScenEdit_SetAction", "ScenEdit_SetEventAction"),
    ],
)
async def test_event_kind_selects_the_official_component_and_link_functions(
    kind: str,
    component_function: str,
    link_function: str,
) -> None:
    application = _FakeApplication([_success(_authoring_result()), _success(_authoring_result())])
    server = _server(application)

    await server.call_tool(
        "cmo_event_component_set",
        {
            "kind": kind,
            "mode": "list",
            "component_id_or_name": "COMPONENT-1",
        },
    )
    await server.call_tool(
        "cmo_event_component_link",
        {
            "kind": kind,
            "mode": "add",
            "event_id_or_name": "EVENT-1",
            "component_id_or_name": "COMPONENT-1",
        },
    )

    assert application.calls == [
        _lua_call(
            component_function,
            {
                "mode": "list",
                "component_id_or_name": "COMPONENT-1",
                "component_type": None,
                "new_description": None,
                "parameters_json": "{}",
            },
        ),
        _lua_call(
            link_function,
            {
                "mode": "add",
                "event_id_or_name": "EVENT-1",
                "component_id_or_name": "COMPONENT-1",
                "replacement_id_or_name": None,
            },
        ),
    ]


@pytest.mark.asyncio
async def test_event_creation_is_inactive_hidden_and_nonrepeatable_by_default() -> None:
    application = _FakeApplication([_success(_authoring_result())])
    server = _server(application)

    await server.call_tool(
        "cmo_event_set",
        {"mode": "add", "event_id_or_name": "Reinforcements arrive"},
    )

    assert application.calls == [
        _lua_call(
            "ScenEdit_SetEvent",
            {
                "mode": "add",
                "event_id_or_name": "Reinforcements arrive",
                "new_description": None,
                "active": False,
                "shown": False,
                "repeatable": False,
                "probability": 100,
            },
        )
    ]


@pytest.mark.asyncio
async def test_component_parameters_cannot_override_trusted_envelope_fields() -> None:
    application = _FakeApplication([])
    server = _server(application)

    with pytest.raises(ToolError, match="Extra inputs are not permitted"):
        await server.call_tool(
            "cmo_event_component_set",
            {
                "kind": "action",
                "mode": "add",
                "component_id_or_name": "Safe action",
                "component_type": "LuaScript",
                "parameters": {
                    "Mode": "remove",
                    "ScriptText": "return true",
                },
            },
        )

    assert application.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "payload"),
    [
        ("cmo_scenario_timeline_set", {}),
        ("cmo_side_options_set", {"side_guid": "SIDE-1"}),
        (
            "cmo_side_options_set",
            {"side_guid": "SIDE-1", "awareness": "Godlike"},
        ),
        (
            "cmo_side_options_set",
            {"side_guid": "SIDE-1", "proficiency": 5},
        ),
        (
            "cmo_event_set",
            {"mode": "update", "event_id_or_name": "EVENT-1"},
        ),
        (
            "cmo_event_set",
            {
                "mode": "update",
                "event_id_or_name": "EVENT-1",
                "active": "false",
            },
        ),
        (
            "cmo_event_set",
            {
                "mode": "update",
                "event_id_or_name": "EVENT-1",
                "probability": True,
            },
        ),
        (
            "cmo_scenario_weather_set",
            {
                "temperature_c": "20",
                "rainfall": 0,
                "undercloud_fraction": 0.2,
                "sea_state": 2,
            },
        ),
        (
            "cmo_scenario_weather_set",
            {
                "temperature_c": 20,
                "rainfall": float("inf"),
                "undercloud_fraction": 0.2,
                "sea_state": 2,
            },
        ),
        (
            "cmo_event_component_link",
            {
                "kind": "trigger",
                "mode": "replace",
                "event_id_or_name": "EVENT-1",
                "component_id_or_name": "TRIGGER-1",
            },
        ),
        (
            "cmo_special_action_update",
            {
                "side_guid": "SIDE-1",
                "action_id_or_name": "ACTION-1",
            },
        ),
    ],
)
async def test_cross_field_invariants_are_enforced_at_the_mcp_boundary(
    tool_name: str,
    payload: dict[str, JsonValue],
) -> None:
    application = _FakeApplication([])
    server = _server(application)

    with pytest.raises(ToolError):
        await server.call_tool(tool_name, payload)

    assert application.calls == []
