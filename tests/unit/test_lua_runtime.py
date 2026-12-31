from __future__ import annotations

import hashlib
import json
import struct
from dataclasses import dataclass
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from lupa import LuaRuntime
from pydantic import JsonValue, ValidationError

from cmo_agent_bridge.operations.registry import OPERATION_REGISTRY, ResolvedInvocation
from cmo_agent_bridge.protocol.canonical import canonical_body_bytes
from cmo_agent_bridge.protocol.models import (
    AllowedDelivery,
    RequestBody,
    ResponseExpectation,
)
from cmo_agent_bridge.protocol.response import parse_inst_response
from cmo_agent_bridge.runtime_bundle import create_runtime_snapshot, render_dispatcher


LINEAGE_ID = UUID("11111111-1111-4111-8111-111111111111")


@dataclass(frozen=True, slots=True)
class _LuaRun:
    result: JsonValue
    settlement: str | None
    export_side: str
    export_units: tuple[str, ...]
    score_sides: tuple[str, ...]
    set_unit_calls: tuple[dict[str, JsonValue], ...]
    assign_mission_calls: tuple[tuple[str, str, bool], ...]
    api_calls: dict[str, tuple[object, ...]]
    mission_target_guids: dict[str, tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class _CmoFixture:
    sides: Any
    units_by_guid: dict[str, Any]
    units_by_name: dict[str, Any]
    contacts: Any
    missions: Any
    missions_by_guid: dict[str, Any]
    missions_by_name: dict[str, Any]
    reference_points: Any
    reference_points_by_guid: dict[str, Any]


class _FakeCmoEnumWrapper:
    def __init__(
        self,
        name: str,
        code: int | None,
        *,
        display: str | None = None,
    ) -> None:
        self._name = name
        self.value__ = code
        self.value = None
        self._display = display if display is not None else f"{name}: {code}"

    def ToString(self) -> str:
        return self._name

    def __str__(self) -> str:
        return self._display


def _lua_table(lua: LuaRuntime, value: dict[str, object]) -> Any:
    return lua.table_from(value)


def _scenario(lua: LuaRuntime, *, player_side: object = "SIDE-BLUE") -> Any:
    return _lua_table(
        lua,
        {
            "guid": str(LINEAGE_ID),
            "Title": "最小桥接测试",
            "FileName": "bridge-test.scen",
            "FileNamePath": "C:\\CMO\\Scenarios",
            "CurrentTime": "2026-07-15T12:00:00Z",
            "StartTime": "2026-07-15T10:00:00Z",
            "StartTimeNum": 1_768_471_200,
            "Duration": "02:00:00",
            "DurationNum": 7_200,
            "Complexity": 2,
            "Difficulty": 3,
            "ScenSetting": "Test",
            "DBUsed": "DB3000",
            "SaveVersion": "1",
            "HasStarted": True,
            "PlayerSide": player_side,
            "TimeCompression": 1,
            "CampaignScore": 5,
        },
    )


def _cmo_fixture(lua: LuaRuntime) -> _CmoFixture:
    rp1 = _lua_table(
        lua,
        {"guid": "RP-1", "name": "CAP North", "latitude": 10.0, "longitude": 20.0},
    )
    rp2 = _lua_table(
        lua,
        {"guid": "RP-2", "name": "CAP South", "latitude": 11.0, "longitude": 21.0},
    )
    rp3 = _lua_table(
        lua,
        {"guid": "RP-3", "name": "CAP East", "latitude": 12.0, "longitude": 22.0},
    )
    rp4 = _lua_table(
        lua,
        {"guid": "RP-4", "name": "CAP West", "latitude": 13.0, "longitude": 23.0},
    )
    patrol_details = _lua_table(
        lua,
        {
            "subtype": "aaw",
            "PatrolZone": lua.table_from({0: rp2, 1: "CAP North"}),
            "ProsecutionZone": lua.table_from({0: "CAP West", 1: rp3}),
            "FlightSize": 2,
            "UseFlightSize": True,
            "MinAircraftReq": "Flight_x2",
            "OnStation": 1,
            "OneThirdRule": False,
            "LoopType": _lua_table(lua, {"value__": 2}),
        },
    )
    patrol = _lua_table(
        lua,
        {
            "guid": "MISSION-BLUE-1",
            "name": "Blue CAP",
            "side": "Blue",
            "type": 2,
            "typeS": "Patrol",
            "isactive": True,
            "starttime": "2026-07-15T10:15:00Z",
            "unitlist": lua.table_from(["UNIT-BLUE-1"]),
            "targetlist": lua.table_from(["CONTACT-BLUE-1"]),
            "patrolmission": patrol_details,
        },
    )
    strike = _lua_table(
        lua,
        {
            "guid": "MISSION-BLUE-0",
            "name": "Blue Strike",
            "side": "Blue",
            "type": 1,
            "typeS": "Strike",
            "isactive": False,
            "unitlist": lua.table_from([]),
            "targetlist": lua.table_from(["CONTACT-BLUE-0"]),
            "strikemission": _lua_table(
                lua,
                {
                    "subtype": "land",
                    "StrikeFlightSize": 4,
                    "StrikeUseFlightSize": True,
                    "StrikeMinAircraftReq": 2,
                    "StrikeOneTimeOnly": False,
                    "StrikePreplan": True,
                },
            ),
        },
    )
    cargo_mission = _lua_table(
        lua,
        {
            "guid": "MISSION-BLUE-2",
            "name": "Blue Cargo",
            "side": "Blue",
            "type": 8,
            "typeS": "Cargo",
            "isactive": False,
            "unitlist": lua.table_from([]),
            "targetlist": lua.table_from([]),
            "assignedCargo": lua.table_from(
                [
                    _lua_table(
                        lua,
                        {
                            "type": _lua_table(lua, {"value__": 2}),
                            "dbid": 801,
                            "GUID": "CARGO-BLUE-1",
                            "quantity": 1,
                        },
                    )
                ]
            ),
            "cargomission": _lua_table(
                lua,
                {
                    "subtype": "transfer",
                    "DestinationUnitID": "UNIT-BLUE-0",
                    "MoveAllCargo": False,
                    "AllowGroundUnitSelfDeliveryFromCargo": False,
                    "OneThirdRule": False,
                    "UseGroupSize": True,
                    "GroupSize": 1,
                },
            ),
        },
    )

    aircraft = _lua_table(
        lua,
        {
            "guid": "UNIT-BLUE-1",
            "dbid": 101,
            "name": "Alpha One",
            "side": "Blue",
            "type": "Aircraft",
            "subtype": "Fighter",
            "category": "Fighter",
            "classname": "Test Fighter",
            "latitude": 10.5,
            "longitude": 20.5,
            "altitude": 3000,
            "speed": 250,
            "heading": 90,
            "throttle": "Cruise",
            "forceSpeed": False,
            "desiredHeading": 95,
            "moveto": False,
            "manualThrottle": "OFF",
            "manualSpeed": "OFF",
            "manualAltitude": "OFF",
            "holdPosition": False,
            "holdFire": False,
            "sprintDrift": False,
            "avoidCavitation": False,
            "obeyEMCON": True,
            "proficiency": "Regular",
            "fuelstate": "Full",
            "weaponstate": "Ready",
            "unitstate": "OnPatrol",
            "condition": "Airborne",
            "condition_v": "Airborne",
            "readytime_v": 0,
            "airbornetime_v": 1_200,
            "IsDestroyed": False,
            "isSinking": False,
            "isOperating": True,
            "mission": patrol,
            "loadoutdbid": 501,
            "damage": _lua_table(
                lua,
                {
                    "DP": 100,
                    "STARTDP": 100,
                    "DP_PERCENT": 100,
                    "DP_PERCENT_NOW": 0,
                    "FIRES": "None",
                    "FLOOD": "None",
                },
            ),
            "fuels": lua.table_from(
                {
                    2001: _lua_table(
                        lua,
                        {"name": "AviationFuel", "current": 5_200, "max": 6_500},
                    )
                }
            ),
            "target": _lua_table(lua, {"guid": "CONTACT-BLUE-1"}),
            "firingAt": lua.table_from([]),
            "firedOn": lua.table_from({0: "UNIT-RED-1"}),
            "targetedBy": lua.table_from({0: "UNIT-RED-2"}),
            "loadout": _lua_table(
                lua,
                {
                    "dbid": 501,
                    "name": "CAP Loadout",
                    "weapons": lua.table_from(
                        [
                            _lua_table(
                                lua,
                                {
                                    "wpn_guid": "WEAPON-LOAD-1",
                                    "wpn_dbid": 301,
                                    "wpn_name": "Test AAM",
                                    "wpn_type": 2001,
                                    "wpn_current": 4,
                                    "wpn_maxcap": 4,
                                    "wpn_default": 4,
                                },
                            )
                        ]
                    ),
                },
            ),
            "sensors": lua.table_from(
                [
                    _lua_table(
                        lua,
                        {
                            "sensor_guid": "SENSOR-BLUE-1",
                            "sensor_dbid": 401,
                            "sensor_name": "Test AESA",
                            "sensor_maxrange": 180,
                            "sensor_isactive": False,
                            "sensor_status": "Operational",
                            "sensor_role": 2003,
                            "sensor_type": 2001,
                        },
                    )
                ]
            ),
            "mounts": lua.table_from(
                [
                    _lua_table(
                        lua,
                        {
                            "mount_GUID": "MOUNT-BLUE-1",
                            "mount_dbid": 601,
                            "mount_name": "Test Launcher",
                            "mount_status": "Operational",
                            "mount_statusR": "",
                            "mount_damage": "None",
                            "mount_weapons": lua.table_from(
                                [
                                    _lua_table(
                                        lua,
                                        {
                                            "wpn_guid": "MOUNT-WEAPON-1",
                                            "wpn_dbid": 301,
                                            "wpn_name": "Test AAM",
                                            "wpn_type": 2001,
                                            "wpn_current": 2,
                                            "wpn_maxcap": 4,
                                            "wpn_default": 4,
                                        },
                                    )
                                ]
                            ),
                        },
                    )
                ]
            ),
            "magazines": lua.table_from(
                [
                    _lua_table(
                        lua,
                        {
                            "mag_guid": "MAG-BLUE-1",
                            "mag_dbid": 701,
                            "mag_name": "Test Magazine",
                            "mag_capacity": 20,
                            "mag_weapons": lua.table_from(
                                [
                                    _lua_table(
                                        lua,
                                        {
                                            "wpn_guid": "MAG-WEAPON-1",
                                            "wpn_dbid": 301,
                                            "wpn_name": "Test AAM",
                                            "wpn_type": 2001,
                                            "wpn_current": 8,
                                            "wpn_maxcap": 20,
                                            "wpn_default": 12,
                                        },
                                    )
                                ]
                            ),
                        },
                    )
                ]
            ),
            "cargo": lua.table_from(
                [
                    _lua_table(
                        lua,
                        {
                            "GUID": "CARGO-BLUE-1",
                            "type": _lua_table(lua, {"value__": 2}),
                            "storageType": "Internal",
                            "dbid": 801,
                            "name": "Test Cargo",
                            "status": "Operational",
                            "quantity": 1,
                            "area": 4.5,
                            "crew": 3,
                            "mass": 2.5,
                        },
                    )
                ]
            ),
        },
    )
    ship = _lua_table(
        lua,
        {
            "guid": "UNIT-BLUE-0",
            "dbid": 202,
            "name": "Bravo Destroyer",
            "side": "Blue",
            "type": "Ship",
            "category": "SurfaceCombatant",
            "classname": "Test Destroyer",
            "latitude": 11,
            "longitude": 21,
            "altitude": 0,
            "speed": 18,
            "heading": 180,
            "throttle": "Cruise",
            "forceSpeed": False,
            "desiredHeading": 180,
            "moveto": False,
            "manualThrottle": "OFF",
            "manualSpeed": "OFF",
            "manualAltitude": "OFF",
            "holdPosition": False,
            "holdFire": False,
            "sprintDrift": False,
            "avoidCavitation": True,
            "obeyEMCON": True,
            "proficiency": "Veteran",
            "fuelstate": "None",
            "weaponstate": "Ready",
            "unitstate": "Unassigned",
            "isOperating": True,
        },
    )
    submarine = _lua_table(
        lua,
        {
            "guid": "UNIT-BLUE-2",
            "dbid": 303,
            "name": "Charlie Submarine",
            "side": "Blue",
            "type": "Submarine",
            "category": "AttackSubmarine",
            "classname": "Test Submarine",
            "latitude": 9,
            "longitude": 19,
            "altitude": -80,
            "depth": -80,
            "speed": 12,
            "heading": 45,
            "throttle": "Cruise",
            "forceSpeed": False,
            "desiredHeading": 45,
            "moveto": False,
            "manualThrottle": "OFF",
            "manualSpeed": "OFF",
            "manualAltitude": "OFF",
            "holdPosition": False,
            "holdFire": False,
            "sprintDrift": True,
            "avoidCavitation": True,
            "obeyEMCON": True,
            "proficiency": "Veteran",
            "fuelstate": "Full",
            "weaponstate": "Ready",
            "unitstate": "Unassigned",
            "isOperating": True,
        },
    )

    owner_side = _lua_table(lua, {"guid": "SIDE-BLUE", "name": "Blue"})
    air_contact = _lua_table(
        lua,
        {
            "guid": "CONTACT-BLUE-1",
            "name": "Bogey One",
            "fromside": owner_side,
            "typed": 0,
            "type": "Air",
            "type_description": "Aircraft",
            "classificationlevel": "KnownClass",
            "posture": "U",
            "latitude": 12.5,
            "longitude": 22.5,
            "altitude": 5000,
            "speed": 320,
            "heading": 270,
            "actualunitid": "UNIT-RED-1",
            "actualunitdbid": 9001,
            "age": 90,
            "areaofuncertainty": lua.table_from(
                [
                    _lua_table(lua, {"latitude": 12.4, "longitude": 22.4}),
                    _lua_table(lua, {"latitude": 12.6, "longitude": 22.6}),
                ]
            ),
            "detectionBy": _lua_table(
                lua,
                {
                    "Visual": 30,
                    "Infrared": 20,
                    "Radar": 1,
                    "ESM": 4,
                    "SonarActive": None,
                    "SonarPassive": None,
                },
            ),
            "emissions": lua.table_from(
                [
                    _lua_table(
                        lua,
                        {
                            "name": "Test Radar",
                            "age": 2,
                            "solid": "Yes",
                            "sensor_dbid": 1484,
                            "sensor_name": "Test Radar",
                            "sensor_type": 2001,
                            "sensor_role": 2028,
                            "sensor_maxrange": 100,
                        },
                    )
                ]
            ),
            "lastDetections": lua.table_from(
                [
                    _lua_table(
                        lua,
                        {
                            "detector_guid": "UNIT-BLUE-1",
                            "detect_sensor_guid": "SENSOR-BLUE-1",
                            "age": 1,
                            "range": 75.5,
                            "special_mode": "None",
                        },
                    )
                ]
            ),
            "potentialmatches": lua.table_from(
                [
                    _lua_table(
                        lua,
                        {
                            "DBID": 9001,
                            "NAME": "Test Fighter",
                            "CATEGORY": "Fighter",
                            "TYPE": "Aircraft",
                            "SUBTYPE": 2001,
                            "MISSILE_DEFENCE": 2,
                        },
                    )
                ]
            ),
            "BDA": _lua_table(
                lua,
                {"FIRES": "None", "FLOOD": "None", "STRUCTURAL": "Light"},
            ),
            "missile_defence": 2,
            "detectedBySide": owner_side,
            "observer": _lua_table(lua, {"guid": "SIDE-ALLY", "name": "Ally"}),
            "observer_posture": "F",
            "markedAsDecoy": False,
            "FilterOut": False,
            "targetedBy": lua.table_from({0: "UNIT-BLUE-1"}),
            "firedOn": lua.table_from({0: "UNIT-BLUE-0"}),
            "firingAt": lua.table_from({0: "CONTACT-BLUE-0"}),
        },
    )
    surface_contact = _lua_table(
        lua,
        {
            "guid": "CONTACT-BLUE-0",
            "name": "Unknown Surface",
            "fromside": owner_side,
            "typed": 2,
            "type": "Surface",
            "type_description": "Unknown surface contact",
            "classificationlevel": "KnownDomain",
            "posture": "N",
            "actualunitid": "",
            "actualunitdbid": 0,
        },
    )

    unit_refs = lua.table_from(
        [
            _lua_table(lua, {"guid": "UNIT-BLUE-1", "name": "Alpha One"}),
            _lua_table(lua, {"guid": "UNIT-BLUE-0", "name": "Bravo Destroyer"}),
            _lua_table(lua, {"guid": "UNIT-BLUE-2", "name": "Charlie Submarine"}),
        ]
    )
    contact_refs = lua.table_from(
        [
            _lua_table(lua, {"guid": "CONTACT-BLUE-1", "name": "Bogey One"}),
            _lua_table(lua, {"guid": "CONTACT-BLUE-0", "name": "Unknown Surface"}),
        ]
    )
    reference_points = lua.table_from([rp1, rp2, rp3, rp4])
    missions = lua.table_from([patrol, strike, cargo_mission])
    contacts = lua.table_from([air_contact, surface_contact])
    blue = _lua_table(
        lua,
        {
            "guid": "SIDE-BLUE",
            "name": "Blue",
            "awareness": "Omniscient",
            "proficiency": "Regular",
            "iscomputeronly": False,
            "units": unit_refs,
            "contacts": contact_refs,
            "missions": missions,
            "rps": reference_points,
            "losses": lua.table_from(
                [
                    _lua_table(
                        lua,
                        {
                            "type": "Custom",
                            "dbid": 0,
                            "name": "Personnel casualties",
                            "count": "25",
                        },
                    ),
                    _lua_table(
                        lua,
                        {
                            "type": "Aircraft",
                            "dbid": "101",
                            "name": "Test Fighter",
                            "number": 2,
                        },
                    ),
                ]
            ),
            "expenditures": lua.table_from(
                [
                    _lua_table(
                        lua,
                        {
                            "type": "Weapon",
                            "dbid": 301,
                            "name": "Test AAM",
                            "count": "6",
                        },
                    )
                ]
            ),
        },
    )
    red = _lua_table(
        lua,
        {
            "guid": "SIDE-RED",
            "name": "Red",
            "awareness": "Normal",
            "proficiency": "Veteran",
            "iscomputeronly": True,
            "units": lua.table_from([]),
            "contacts": lua.table_from([]),
            "missions": lua.table_from([]),
            "losses": lua.table_from([]),
        },
    )
    return _CmoFixture(
        sides=lua.table_from([red, blue]),
        units_by_guid={
            "UNIT-BLUE-0": ship,
            "UNIT-BLUE-1": aircraft,
            "UNIT-BLUE-2": submarine,
        },
        units_by_name={
            "Alpha One": aircraft,
            "Bravo Destroyer": ship,
            "Charlie Submarine": submarine,
        },
        contacts=contacts,
        missions=missions,
        missions_by_guid={
            "MISSION-BLUE-0": strike,
            "MISSION-BLUE-1": patrol,
            "MISSION-BLUE-2": cargo_mission,
        },
        missions_by_name={
            "Blue CAP": patrol,
            "Blue Strike": strike,
            "Blue Cargo": cargo_mission,
        },
        reference_points=reference_points,
        reference_points_by_guid={
            "RP-1": rp1,
            "RP-2": rp2,
            "RP-3": rp3,
            "RP-4": rp4,
        },
    )


def _replace_with_large_unit_fixture(
    lua: LuaRuntime,
    fixture: _CmoFixture,
    *,
    count: int,
    name_chars: int | None = None,
) -> None:
    references: list[Any] = []
    units_by_guid: dict[str, Any] = {}
    units_by_name: dict[str, Any] = {}
    for index in range(count):
        guid = f"UNIT-BLUE-{index:04d}"
        is_filter_target = index % 120 == 0
        name = f"Target {index:04d}" if is_filter_target else f"Unit {index:04d}"
        if name_chars is not None:
            name = (name + " " + ("X" * name_chars))[:name_chars]
        unit_type = "Aircraft" if index % 2 == 0 else "Ship"
        unit = _lua_table(
            lua,
            {
                "guid": guid,
                "dbid": 10_000 + index,
                "name": name,
                "side": "Blue",
                "type": unit_type,
                "isOperating": True,
            },
        )
        units_by_guid[guid] = unit
        units_by_name[name] = unit
        references.append(_lua_table(lua, {"guid": guid, "name": name}))

    blue = fixture.sides[2]
    assert blue["guid"] == "SIDE-BLUE"
    blue["units"] = lua.table_from(list(reversed(references)))
    fixture.units_by_guid.clear()
    fixture.units_by_guid.update(units_by_guid)
    fixture.units_by_name.clear()
    fixture.units_by_name.update(units_by_name)


def _invocation(
    operation: str,
    public_arguments: dict[str, object],
    activation_id: UUID,
) -> ResolvedInvocation:
    if operation == "bridge.status":
        trusted = {"activation_candidate": activation_id}
    elif operation in {"unit.delete", "mission.delete", "editor_object.delete"}:
        trusted = {"confirmation_proof": "f" * 64}
    else:
        trusted = None
    return OPERATION_REGISTRY.resolve_invocation(
        operation,
        public_arguments,
        trusted,
    )


def _run_lua(
    operation: str,
    public_arguments: dict[str, object],
    *,
    player_side: object = "SIDE-BLUE",
    wire_argument_overrides: dict[str, object] | None = None,
    expect_ok: bool = True,
    repeat_dispatches: int = 1,
    clear_delivery_cache_between_dispatches: bool = False,
    remove_g_table_before_dispatch: bool = False,
    export_failures_before_success: int = 0,
    zero_export_results_before_success: int = 0,
    stale_export_anchor_after_first_success: bool = False,
    large_unit_count: int | None = None,
    large_unit_name_chars: int | None = None,
    target_guid_aliases: dict[str, str] | None = None,
    target_api_return_mode: str = "normal",
    flight_size_readback_mode: str = "normal",
    engagement_horizontal_range_nm: float = 50.0,
    engagement_slant_range_nm: float | None = 50.1,
    weapon_air_min_range_nm: float | None = 2.0,
    weapon_air_max_range_nm: float | None = 100.0,
    weapon_query_returns_none: bool = False,
    weapon_allocation_returns_nil: bool = False,
    engagement_contact_type_code: int | None = 0,
    engagement_contact_type_text: str = "Air",
    additional_weapon_mount_quantity: int | None = None,
    mission_create_finalize_failure: bool = False,
    mission_delete_mode: str = "normal",
    mission_readback_overrides: dict[str, object] | None = None,
    mission_cargo_update_mode: str = "normal",
    task_pool_mission_guid: str | None = None,
    extra_mission_class: str | None = None,
    special_action_execute_effect: str = "none",
    side_losses_mode: str = "normal",
    spatial_failure_mode: str = "none",
    spatial_elevation_m: float | None = None,
    spatial_cover_value: float | None = None,
    spatial_cover_text: str | None = None,
    fixture_script: str = "",
    build_text: str = "Command: Modern Operations Build 1868.4",
) -> _LuaRun:
    assert not (export_failures_before_success and zero_export_results_before_success)
    assert target_api_return_mode in {
        "normal",
        "canonical_not_in_before",
        "invalid_extra",
    }
    assert flight_size_readback_mode in {
        "normal",
        "returned_only",
        "named_enum",
        "value_then_code",
        "name_then_description",
        "build_1868_core",
        "missing",
        "conflict",
    }
    assert mission_delete_mode in {"normal", "failure", "residual", "verify_error"}
    assert mission_cargo_update_mode in {"normal", "no_op_nil", "no_op_truthy"}
    assert special_action_execute_effect in {"none", "delete", "rename"}
    assert side_losses_mode in {
        "normal",
        "property_error",
        "enumeration_error",
        "invalid_count",
        "oversize",
    }
    assert spatial_failure_mode in {
        "none",
        "elevation_error",
        "elevation_nil",
        "location_error",
        "location_nil",
    }
    snapshot = create_runtime_snapshot()
    activation_id = uuid4()
    invocation = _invocation(operation, public_arguments, activation_id)
    status_bootstrap = operation == "bridge.status"
    wire_arguments = cast(
        dict[str, JsonValue],
        invocation.wire_arguments.model_dump(mode="json"),
    )
    if wire_argument_overrides is not None:
        wire_arguments.update(cast(dict[str, JsonValue], wire_argument_overrides))
    body = RequestBody(
        protocol=snapshot.protocol,
        release_id=snapshot.release_id,
        runtime_version=snapshot.runtime_version,
        runtime_tag=snapshot.runtime_tag,
        runtime_asset_sha256=snapshot.runtime_asset_sha256,
        expected_lineage_id=None if status_bootstrap else LINEAGE_ID,
        expected_activation_id=None if status_bootstrap else activation_id,
        operation_manifest_sha256=snapshot.operation_manifest_sha256,
        operation=operation,
        arguments=wire_arguments,
    )
    body_bytes = canonical_body_bytes(body)
    request_id = uuid4()
    delivery_id = uuid4()
    request_hash = hashlib.sha256(body_bytes).hexdigest()

    lua = LuaRuntime(unpack_returned_tuples=True)
    globals_ = cast(Any, lua.globals())
    if not status_bootstrap:
        globals_.CMO_AGENT_BRIDGE_END_BINDING = lua.table_from(
            dict(
                lineage_id=str(LINEAGE_ID),
                activation_id=str(activation_id),
                runtime_tag=snapshot.runtime_tag,
            )
        )
    scenario = _scenario(lua, player_side=player_side)
    fixture = _cmo_fixture(lua)
    blue_side = fixture.sides[2]
    if side_losses_mode == "property_error":
        proxy_factory = cast(
            Any,
            lua.eval(
                "function(source) return setmetatable({}, {"
                "__index=function(_, key) "
                "if key == 'losses' or key == 'Losses' then error('loss property failed') end "
                "return source[key] end}) end"
            ),
        )
        fixture.sides[2] = proxy_factory(blue_side)
    elif side_losses_mode == "enumeration_error":
        blue_side["losses"] = lua.eval(
            "setmetatable({}, {__pairs=function() error('loss iteration failed') end})"
        )
    elif side_losses_mode == "invalid_count":
        blue_side["losses"][1]["count"] = "not-a-number"
    elif side_losses_mode == "oversize":
        blue_side["losses"][1]["name"] = "X" * (49 * 1024)
    engagement_contact = fixture.contacts[1]
    engagement_contact["typed"] = engagement_contact_type_code
    engagement_contact["type"] = engagement_contact_type_text
    if additional_weapon_mount_quantity is not None:
        aircraft = fixture.units_by_guid["UNIT-BLUE-1"]
        mounts = aircraft["mounts"]
        mounts[len(mounts) + 1] = _lua_table(
            lua,
            {
                "mount_GUID": "MOUNT-BLUE-2",
                "mount_dbid": 601,
                "mount_name": "Test Launcher 2",
                "mount_status": "Operational",
                "mount_statusR": "",
                "mount_damage": "None",
                "mount_weapons": lua.table_from(
                    [
                        _lua_table(
                            lua,
                            {
                                "wpn_guid": "MOUNT-WEAPON-2",
                                "wpn_dbid": 301,
                                "wpn_name": "Test AAM",
                                "wpn_type": 2001,
                                "wpn_current": additional_weapon_mount_quantity,
                                "wpn_maxcap": additional_weapon_mount_quantity,
                                "wpn_default": additional_weapon_mount_quantity,
                            },
                        )
                    ]
                ),
            },
        )
    if flight_size_readback_mode == "build_1868_core":
        patrol = fixture.missions_by_guid["MISSION-BLUE-1"]
        patrol["__mission"] = _lua_table(
            lua,
            {
                "FlightSize": _lua_table(lua, {"value": 2}),
                "GroupSize": _lua_table(lua, {"value": 1}),
            },
        )
        patrol["patrolmission"]["FlightSize"] = "Command_Core.Mission+_FlightSize"
        patrol["patrolmission"]["GroupSize"] = "Command_Core.Mission+_GroupSize"

        strike = fixture.missions_by_guid["MISSION-BLUE-0"]
        strike["__mission"] = _lua_table(
            lua,
            {
                "FlightSize": _lua_table(lua, {"value": 4}),
                "GroupSize": _lua_table(lua, {"value": 1}),
            },
        )
        strike["strikemission"]["StrikeFlightSize"] = "Command_Core.Mission+_FlightSize"
        strike["strikemission"]["StrikeGroupSize"] = "Command_Core.Mission+_GroupSize"
    if task_pool_mission_guid is not None:
        task_pool = fixture.missions_by_guid[task_pool_mission_guid]
        task_pool["category"] = "TaskPool"
        task_pool["packagelist"] = lua.table_from([])
    if extra_mission_class is not None:
        mission_type, type_name, details_field = {
            "support": (3, "Support", "supportmission"),
            "ferry": (4, "Ferry", "ferrymission"),
            "mining": (5, "Mining", "minemission"),
            "mine_clearing": (6, "MineClearing", "mineclearmission"),
        }[extra_mission_class]
        extra_mission = _lua_table(
            lua,
            {
                "guid": "MISSION-EXTRA",
                "name": f"Extra {type_name}",
                "side": "Blue",
                "type": mission_type,
                "typeS": type_name,
                "isactive": False,
                "unitlist": lua.table_from([]),
                "targetlist": lua.table_from([]),
                details_field: _lua_table(lua, {}),
            },
        )
        fixture.missions_by_guid["MISSION-EXTRA"] = extra_mission
        fixture.missions_by_name[f"Extra {type_name}"] = extra_mission
    target_guid_aliases = target_guid_aliases or {}
    if target_guid_aliases:
        for mission in fixture.missions_by_guid.values():
            targets = [
                target_guid_aliases.get(str(target), str(target))
                for target in mission["targetlist"].values()
            ]
            mission["targetlist"] = lua.table_from(targets)
        for contact in fixture.contacts.values():
            canonical_guid = target_guid_aliases.get(str(contact["guid"]))
            if canonical_guid is not None:
                contact["actualunitid"] = canonical_guid
    if large_unit_count is not None:
        _replace_with_large_unit_fixture(
            lua,
            fixture,
            count=large_unit_count,
            name_chars=large_unit_name_chars,
        )
    captured: dict[str, object] = {
        "score_sides": [],
        "set_unit_calls": [],
        "assign_mission_calls": [],
        "api_calls": {
            "get_unit": [],
            "add_unit": [],
            "delete_unit": [],
            "get_reference_points": [],
            "add_reference_point": [],
            "set_reference_point": [],
            "delete_reference_point": [],
            "add_mission": [],
            "get_mission": [],
            "get_missions": [],
            "mission_field": [],
            "set_mission": [],
            "delete_mission": [],
            "assign_target": [],
            "remove_target": [],
            "get_doctrine": [],
            "set_doctrine": [],
            "set_emcon": [],
            "get_loadout": [],
            "set_loadout": [],
            "refuel_unit": [],
            "attack_contact": [],
            "get_contact": [],
            "query_db": [],
            "tool_range": [],
            "world_get_elevation": [],
            "world_get_location": [],
            "set_time_compression": [],
            "get_side_posture": [],
            "weapon_allocation": [],
            "add_weapon_to_magazine": [],
            "add_reloads_to_unit": [],
            "transfer_cargo": [],
            "unload_cargo": [],
            "get_doctrine_wra": [],
            "set_doctrine_wra": [],
            "get_special_action": [],
            "execute_special_action": [],
            "create_mission_flight_plan": [],
            "get_weather": [],
            "set_weather": [],
            "set_scenario_title": [],
            "set_time": [],
            "add_side": [],
            "set_side_options": [],
            "set_side_posture": [],
            "set_score": [],
            "get_events": [],
            "get_event": [],
            "set_event": [],
            "set_trigger": [],
            "set_condition": [],
            "set_action": [],
            "set_event_trigger": [],
            "set_event_condition": [],
            "set_event_action": [],
            "add_special_action": [],
            "set_special_action": [],
            "get_sides": [],
            "export_inst": [],
        },
    }

    def capture_call(name: str, value: object) -> None:
        calls = cast(dict[str, list[object]], captured["api_calls"])
        calls[name].append(value)

    def record_mission_read(guid: str, key: str) -> None:
        capture_call("mission_field", (guid, key))

    def table_dict(value: Any) -> dict[str, object]:
        return {str(key): item for key, item in value.items()}

    def ordered_table_values(value: Any) -> list[object]:
        indexed = sorted(
            ((int(key), item) for key, item in value.items()),
            key=lambda entry: entry[0],
        )
        return [item for _, item in indexed]

    def is_blue_side(value: object) -> bool:
        return value in {"SIDE-BLUE", "Blue"}

    def get_unit(selector: Any) -> Any | None:
        capture_call("get_unit", table_dict(selector))
        guid = cast(str | None, selector["guid"])
        if guid is not None:
            return fixture.units_by_guid.get(guid)
        side = selector["side"]
        unit_name = cast(str | None, selector["unitname"])
        if not is_blue_side(side) or unit_name is None:
            return None
        return fixture.units_by_name.get(unit_name)

    def get_contacts(side: object) -> Any | None:
        return fixture.contacts if is_blue_side(side) else None

    def get_contact(descriptor: Any) -> Any | None:
        call = table_dict(descriptor)
        capture_call("get_contact", call)
        if not is_blue_side(call.get("side")):
            return None
        guid = str(call.get("guid"))
        for contact in ordered_table_values(fixture.contacts):
            contact_wrapper = cast(Any, contact)
            if str(contact_wrapper["guid"]) == guid:
                return contact_wrapper
        return None

    def get_missions(side: object) -> Any | None:
        capture_call("get_missions", str(side))
        return fixture.missions if is_blue_side(side) else None

    def get_mission(side: object, selector: object) -> Any | None:
        capture_call("get_mission", (str(side), str(selector)))
        if not is_blue_side(side):
            return None
        value = str(selector)
        if mission_delete_mode == "verify_error" and value not in fixture.missions_by_guid:
            raise RuntimeError("simulated post-delete lookup failure")
        return fixture.missions_by_guid.get(value) or fixture.missions_by_name.get(value)

    score_state = {"Blue": 42, "SIDE-BLUE": 42}

    def get_score(side: object) -> int:
        score_sides = cast(list[str], captured["score_sides"])
        selector = str(side)
        score_sides.append(selector)
        return score_state.get(selector, 0)

    weather_state = _lua_table(
        lua,
        {
            "temp": -12.5,
            "rainfall": 3.25,
            "undercloud": 0.6,
            "seastate": 4,
        },
    )

    def get_weather() -> Any:
        capture_call("get_weather", ())
        return weather_state

    def set_weather(
        temperature: object,
        rainfall: object,
        undercloud: object,
        sea_state: object,
    ) -> bool:
        call = (
            float(cast(float, temperature)),
            float(cast(float, rainfall)),
            float(cast(float, undercloud)),
            int(cast(int, sea_state)),
        )
        capture_call("set_weather", call)
        (
            weather_state["temp"],
            weather_state["rainfall"],
            weather_state["undercloud"],
            weather_state["seastate"],
        ) = call
        return True

    def set_scenario_title(title: object) -> bool:
        value = str(title)
        capture_call("set_scenario_title", value)
        scenario["Title"] = value
        return True

    def set_time(descriptor: Any) -> Any:
        call = table_dict(descriptor)
        capture_call("set_time", call)
        if call.get("Date") is not None:
            date = str(call["Date"]).replace(".", "-")
            scenario["CurrentTime"] = f"{date}T{call['Time']}"
        if call.get("StartDate") is not None:
            date = str(call["StartDate"]).replace(".", "-")
            scenario["StartTime"] = f"{date}T{call['StartTime']}"
        if call.get("Duration") is not None:
            scenario["Duration"] = str(call["Duration"])
        return scenario

    def side_by_selector(selector: object) -> Any | None:
        value = str(selector)
        for side in ordered_table_values(fixture.sides):
            wrapper = cast(Any, side)
            if value in {str(wrapper["guid"]), str(wrapper["name"])}:
                return wrapper
        return None

    def add_side(descriptor: Any) -> Any:
        call = table_dict(descriptor)
        capture_call("add_side", call)
        name = str(call["side"])
        side = _lua_table(
            lua,
            {
                "guid": f"SIDE-ADDED-{len(fixture.sides) + 1}",
                "name": name,
                "awareness": "Normal",
                "proficiency": "Regular",
                "iscomputeronly": False,
                "units": lua.table_from([]),
                "contacts": lua.table_from([]),
                "missions": lua.table_from([]),
            },
        )
        fixture.sides[len(fixture.sides) + 1] = side
        return side

    def set_side_options(descriptor: Any) -> Any | None:
        call = table_dict(descriptor)
        capture_call("set_side_options", call)
        side = side_by_selector(call.get("side", ""))
        if side is None:
            return None
        field_mapping = {
            "awareness": "awareness",
            "proficiency": "proficiency",
            "computerControlledOnly": "iscomputeronly",
            "AutoTrackCivillians": "AutoTrackCivillians",
            "collectiveResponsibility": "collectiveResponsibility",
        }
        for descriptor_field, wrapper_field in field_mapping.items():
            if call.get(descriptor_field) is not None:
                side[wrapper_field] = call[descriptor_field]
        return side

    posture_state = {("SIDE-BLUE", "SIDE-RED"): "H"}

    def set_side_posture(
        side_a: object,
        side_b: object,
        posture: object,
    ) -> bool:
        call = (str(side_a), str(side_b), str(posture))
        capture_call("set_side_posture", call)
        posture_state[(call[0], call[1])] = call[2]
        return True

    def set_score(side: object, score: object, reason: object) -> int:
        call = (str(side), int(cast(int, score)), str(reason))
        capture_call("set_score", call)
        score_state[call[0]] = call[1]
        return call[1]

    def set_unit(descriptor: Any) -> Any | None:
        call: dict[str, JsonValue] = {}
        for key, value in descriptor.items():
            key_text = str(key)
            if key_text == "course":
                waypoints: list[dict[str, JsonValue]] = []
                for index in range(1, len(value) + 1):
                    waypoint = value[index]
                    waypoints.append(
                        {
                            str(field): cast(JsonValue, field_value)
                            for field, field_value in waypoint.items()
                        }
                    )
                call[key_text] = cast(JsonValue, waypoints)
            elif key_text == "sensors":
                call[key_text] = cast(
                    JsonValue,
                    {
                        str(field): cast(JsonValue, field_value)
                        for field, field_value in value.items()
                    },
                )
            else:
                call[key_text] = cast(JsonValue, value)
        set_unit_calls = cast(list[dict[str, JsonValue]], captured["set_unit_calls"])
        set_unit_calls.append(call)

        guid = cast(str | None, descriptor["guid"])
        if guid is None:
            return None
        unit = fixture.units_by_guid.get(guid)
        if unit is None:
            return None
        new_name = descriptor["newname"]
        if new_name is not None:
            unit["name"] = new_name
        for field in ("speed", "altitude", "depth", "heading", "course", "throttle"):
            value = descriptor[field]
            if value is not None:
                unit[field] = value
        wrapper_mapping = {
            "forceSpeed": "forceSpeed",
            "desiredHeading": "desiredHeading",
            "moveto": "moveto",
            "manualthrottle": "manualThrottle",
            "manualspeed": "manualSpeed",
            "manualaltitude": "manualAltitude",
            "holdPosition": "holdPosition",
            "holdFire": "holdFire",
            "sprintDrift": "sprintDrift",
            "avoidcavitation": "avoidCavitation",
            "obeyEMCON": "obeyEMCON",
        }
        for descriptor_field, wrapper_field in wrapper_mapping.items():
            value = descriptor[descriptor_field]
            if value is not None:
                unit[wrapper_field] = value
        sensor_update = descriptor["sensors"]
        if sensor_update is not None:
            sensor_guid = str(sensor_update["sensor_guid"])
            for sensor in ordered_table_values(unit["sensors"]):
                sensor_wrapper = cast(Any, sensor)
                if str(sensor_wrapper["sensor_guid"]) == sensor_guid:
                    sensor_wrapper["sensor_isactive"] = bool(sensor_update["sensor_isactive"])
                    break
        if descriptor["unassign"] is not None:
            unit["mission"] = None
            unit["isEscort"] = False
        return unit

    def assign_unit_to_mission(
        unit_selector: object,
        mission_selector: object,
        escort: object = False,
    ) -> bool:
        call = (str(unit_selector), str(mission_selector), bool(escort))
        assign_calls = cast(
            list[tuple[str, str, bool]],
            captured["assign_mission_calls"],
        )
        assign_calls.append(call)
        unit = fixture.units_by_guid.get(call[0])
        mission = fixture.missions_by_guid.get(call[1])
        if unit is None or mission is None:
            return False
        unit["mission"] = mission
        unit["isEscort"] = call[2]
        return True

    def add_unit(descriptor: Any) -> Any | None:
        call = table_dict(descriptor)
        capture_call("add_unit", call)
        if not is_blue_side(call.get("side")):
            return None
        guid = f"UNIT-ADDED-{len(fixture.units_by_guid) + 1}"
        base_guid = cast(str | None, call.get("base"))
        if base_guid is not None:
            base = fixture.units_by_guid.get(base_guid)
            if base is None:
                return None
            latitude = float(base["latitude"])
            longitude = float(base["longitude"])
        else:
            latitude = float(cast(float, call["latitude"])) + 0.25
            longitude = float(cast(float, call["longitude"])) - 0.25
        unit = _lua_table(
            lua,
            {
                "guid": guid,
                "dbid": int(cast(int, call["dbid"])),
                "name": str(call["unitname"]),
                "side": "Blue",
                "type": str(call["type"]),
                "category": "Added",
                "classname": "Added Class",
                "latitude": latitude,
                "longitude": longitude,
                "altitude": float(cast(float, call.get("altitude", 0))),
                "speed": 0,
                "heading": 0,
                "isOperating": False,
                "loadoutdbid": call.get("loadoutid"),
            },
        )
        fixture.units_by_guid[guid] = unit
        fixture.units_by_name[str(call["unitname"])] = unit
        return unit

    def get_loadout(descriptor: Any) -> Any | None:
        call = table_dict(descriptor)
        capture_call("get_loadout", call)
        unit = fixture.units_by_guid.get(str(call.get("unitname")))
        return None if unit is None else unit["loadout"]

    def set_loadout(descriptor: Any) -> bool:
        call = table_dict(descriptor)
        capture_call("set_loadout", call)
        unit = fixture.units_by_guid.get(str(call.get("unitname")))
        if unit is None:
            return False
        requested = int(cast(int, call["LoadoutID"]))
        unit["loadoutdbid"] = requested
        loadout = unit["loadout"]
        loadout["dbid"] = requested
        loadout["name"] = f"Loadout {requested}"
        return True

    def refuel_unit(descriptor: Any) -> str:
        call = table_dict(descriptor)
        missions = descriptor["missions"]
        if missions is not None:
            call["missions"] = tuple(str(item) for item in ordered_table_values(missions))
        capture_call("refuel_unit", call)
        return "" if str(call.get("guid")) in fixture.units_by_guid else "unit not found"

    def attack_contact(
        attacker_guid: object,
        contact_guid: object,
        options: Any,
    ) -> bool:
        option_call = table_dict(options)
        capture_call(
            "attack_contact",
            (str(attacker_guid), str(contact_guid), option_call),
        )
        attacker = fixture.units_by_guid.get(str(attacker_guid))
        contact = get_contact(_lua_table(lua, {"side": "SIDE-BLUE", "guid": contact_guid}))
        if attacker is None or contact is None:
            return False
        attacker["target"] = contact
        contact["targetedBy"] = lua.table_from({0: str(attacker_guid)})
        return True

    def query_db(object_type: object, dbid: object) -> Any | None:
        call = (str(object_type), int(cast(int, dbid)))
        capture_call("query_db", call)
        if call != ("weapon", 301) or weapon_query_returns_none:
            return None
        air_range: dict[str, object] = {}
        if weapon_air_min_range_nm is not None:
            air_range["min"] = weapon_air_min_range_nm
        if weapon_air_max_range_nm is not None:
            air_range["max"] = weapon_air_max_range_nm
        return _lua_table(
            lua,
            {
                "dbid": 301,
                "name": "Test AAM",
                "type": "GuidedWeapon",
                "ranges": _lua_table(
                    lua,
                    {"air": _lua_table(lua, air_range)},
                ),
                "validTargetList": lua.table_from(["Aircraft", "GuidedWeapon"]),
            },
        )

    def tool_range(
        from_here: Any,
        to_here: Any,
        use_slant: object = False,
    ) -> float | None:
        capture_call("tool_range", bool(use_slant))
        assert from_here["latitude"] is not None
        assert from_here["longitude"] is not None
        assert to_here["latitude"] is not None
        assert to_here["longitude"] is not None
        return engagement_slant_range_nm if bool(use_slant) else engagement_horizontal_range_nm

    def world_get_elevation(point: Any) -> float | None:
        call = table_dict(point)
        capture_call("world_get_elevation", call)
        if spatial_failure_mode == "elevation_error":
            raise RuntimeError("synthetic elevation failure")
        if spatial_failure_mode == "elevation_nil":
            return None
        if spatial_elevation_m is not None:
            return spatial_elevation_m
        return 120.0 if float(cast(float, point["latitude"])) >= 26 else -45.0

    def world_get_location(point: Any) -> Any | None:
        call = table_dict(point)
        capture_call("world_get_location", call)
        if spatial_failure_mode == "location_error":
            raise RuntimeError("synthetic location failure")
        if spatial_failure_mode == "location_nil":
            return None
        is_land = float(cast(float, point["latitude"])) >= 26
        return _lua_table(
            lua,
            {
                "slope": 12.5 if is_land else 0.0,
                "cover": _lua_table(
                    lua,
                    {
                        "text": spatial_cover_text
                        if spatial_cover_text is not None
                        else ("Barren" if is_land else "Water"),
                        "value": spatial_cover_value
                        if spatial_cover_value is not None
                        else (7 if is_land else 0),
                    },
                ),
            },
        )

    def delete_unit(descriptor: Any) -> bool:
        guid = str(descriptor["guid"])
        capture_call("delete_unit", guid)
        return fixture.units_by_guid.pop(guid, None) is not None

    def get_reference_points(descriptor: Any) -> Any:
        call = table_dict(descriptor)
        area = descriptor["area"]
        selectors = [] if area is None else [str(item) for item in ordered_table_values(area)]
        capture_call(
            "get_reference_points",
            {"side": call.get("side"), "area": tuple(selectors)},
        )
        found: dict[int, Any] = {}
        for index, selector in enumerate(selectors):
            reference_point = fixture.reference_points_by_guid.get(selector)
            if reference_point is not None:
                found[index] = reference_point
        return lua.table_from(found)

    def add_reference_point(descriptor: Any) -> Any | None:
        call = table_dict(descriptor)
        capture_call("add_reference_point", call)
        if not is_blue_side(call.get("side")):
            return None
        guid = f"RP-{len(fixture.reference_points_by_guid) + 1}"
        latitude = call.get("latitude")
        longitude = call.get("longitude")
        relative_fields: dict[str, object] = {}
        if latitude is None or longitude is None:
            latitude = 30.0
            longitude = 120.0
            for field in ("relativeto", "relativeto_contact", "relativeto_rp"):
                if call.get(field) is not None:
                    relative_fields[field] = call[field]
            relative_fields["bearing"] = call["bearing"]
            relative_fields["distance"] = call["distance"]
            relative_fields["bearingtype"] = call["bearingtype"]
        reference_point = _lua_table(
            lua,
            {
                "guid": guid,
                "name": str(call["name"]),
                "latitude": float(cast(float, latitude)) + 0.125,
                "longitude": float(cast(float, longitude)) - 0.125,
                **relative_fields,
            },
        )
        fixture.reference_points_by_guid[guid] = reference_point
        fixture.reference_points[len(fixture.reference_points) + 1] = reference_point
        return reference_point

    def set_reference_point(descriptor: Any) -> Any | None:
        call = table_dict(descriptor)
        capture_call("set_reference_point", call)
        reference_point = fixture.reference_points_by_guid.get(str(call.get("guid")))
        if reference_point is None:
            return None
        if call.get("newname") is not None:
            reference_point["name"] = call["newname"]
        if call.get("latitude") is not None:
            reference_point["latitude"] = float(cast(float, call["latitude"]))
        if call.get("longitude") is not None:
            reference_point["longitude"] = float(cast(float, call["longitude"]))
        if call.get("clear") is True:
            for field in (
                "relativeto",
                "relativeto_contact",
                "relativeto_rp",
                "bearing",
                "distance",
                "bearingtype",
            ):
                reference_point[field] = None
        for field in (
            "relativeto",
            "relativeto_contact",
            "relativeto_rp",
            "bearing",
            "distance",
            "bearingtype",
        ):
            if call.get(field) is not None:
                reference_point[field] = call[field]
        return reference_point

    def delete_reference_point(descriptor: Any) -> bool:
        guid = str(descriptor["guid"])
        capture_call("delete_reference_point", guid)
        return fixture.reference_points_by_guid.pop(guid, None) is not None

    def zone_wrapper(zone: Any) -> Any:
        wrapped: dict[int, object] = {}
        for index, raw_guid in enumerate(ordered_table_values(zone)):
            guid = str(raw_guid)
            reference_point = fixture.reference_points_by_guid.get(guid)
            if reference_point is None:
                wrapped[index] = guid
            elif index % 2 == 0:
                wrapped[index] = reference_point
            else:
                wrapped[index] = str(reference_point["name"])
        return lua.table_from(wrapped)

    def add_mission(
        side: object,
        name: object,
        mission_class: object,
        options: Any,
    ) -> Any | None:
        option_call = table_dict(options)
        if options["zone"] is not None:
            option_call["zone"] = tuple(str(item) for item in ordered_table_values(options["zone"]))
        capture_call(
            "add_mission",
            (str(side), str(name), str(mission_class), option_call),
        )
        if not is_blue_side(side):
            return None
        class_name = str(mission_class).lower()
        class_number = {
            "strike": 1,
            "patrol": 2,
            "support": 3,
            "ferry": 4,
            "mining": 5,
            "mineclearing": 6,
            "cargo": 8,
        }[class_name]
        guid = f"MISSION-ADDED-{len(fixture.missions_by_guid) + 1}"
        mission_data: dict[str, object] = {
            "guid": guid,
            "name": str(name),
            "side": "Blue",
            "type": class_number,
            "typeS": class_name.title(),
            "isactive": False,
            "unitlist": lua.table_from([]),
            "targetlist": lua.table_from([]),
        }
        if option_call.get("category") == "taskpool":
            mission_data["category"] = "TaskPool"
            mission_data["packagelist"] = lua.table_from([])
        elif option_call.get("category") == "package":
            mission_data["category"] = "Package"
            mission_data["parentTaskPool"] = option_call["pool"]
        if class_name == "patrol":
            mission_data["patrolmission"] = _lua_table(
                lua,
                {
                    "subtype": f"{option_call['type']}: 2",
                    "PatrolZone": zone_wrapper(options["zone"]),
                },
            )
        elif class_name == "support":
            mission_data["supportmission"] = _lua_table(
                lua,
                {"Zone": zone_wrapper(options["zone"])},
            )
        elif class_name == "strike":
            mission_data["strikemission"] = _lua_table(
                lua,
                {"subtype": f"{option_call['type']}: 1"},
            )
        elif class_name == "ferry":
            mission_data["ferrymission"] = _lua_table(
                lua,
                {"DestinationUnitID": option_call["destination"]},
            )
        elif class_name == "mining":
            mission_data["minemission"] = _lua_table(
                lua,
                {"Zone": zone_wrapper(options["zone"])},
            )
        elif class_name == "mineclearing":
            zone = options["zone"]
            mission_data["mineclearmission"] = _lua_table(
                lua,
                {"Zone": None if zone is None else zone_wrapper(zone)},
            )
        else:
            zone = options["zone"]
            mission_data["assignedCargo"] = lua.table_from([])
            mission_data["cargomission"] = _lua_table(
                lua,
                {
                    "subtype": None,
                    "Zone": None if zone is None else zone_wrapper(zone),
                },
            )
        mission = _lua_table(lua, mission_data)
        fixture.missions_by_guid[guid] = mission
        fixture.missions_by_name[str(name)] = mission
        fixture.missions[len(fixture.missions) + 1] = mission
        return mission

    def set_mission(side: object, mission_guid: object, descriptor: Any) -> Any | None:
        call = table_dict(descriptor)
        for zone_field in ("PatrolZone", "ProsecutionZone", "Zone"):
            if descriptor[zone_field] is not None:
                call[zone_field] = tuple(
                    str(item) for item in ordered_table_values(descriptor[zone_field])
                )
        if descriptor["tankerMissionList"] is not None:
            call["tankerMissionList"] = tuple(
                str(item) for item in ordered_table_values(descriptor["tankerMissionList"])
            )
        capture_call("set_mission", (str(side), str(mission_guid), call))
        mission = get_mission(side, mission_guid)
        if mission is None:
            return None
        if mission_create_finalize_failure and str(mission_guid).startswith("MISSION-ADDED-"):
            return None
        for field in ("isactive", "starttime", "endtime"):
            if descriptor[field] is not None:
                mission[field] = descriptor[field]
        mission_type = int(mission["type"])
        details_name = {
            1: "strikemission",
            2: "patrolmission",
            3: "supportmission",
            4: "ferrymission",
            5: "minemission",
            6: "mineclearmission",
            8: "cargomission",
        }[mission_type]
        details = mission[details_name]
        for field in (
            "FlightSize",
            "StrikeFlightSize",
            "UseFlightSize",
            "StrikeUseFlightSize",
            "MinAircraftReq",
            "StrikeMinAircraftReq",
            "OnStation",
            "OneTimeOnly",
            "StrikeOneTimeOnly",
            "StrikePreplan",
            "OneThirdRule",
            "LoopType",
            "ActiveEMCON",
            "CheckOPA",
            "CheckWWR",
            "GroupSize",
            "StrikeGroupSize",
            "UseGroupSize",
            "StrikeUseGroupSize",
            "TransitThrottleAircraft",
            "TransitThrottleShip",
            "TransitThrottleSubmarine",
            "StationThrottleAircraft",
            "StationThrottleShip",
            "StationThrottleSubmarine",
            "AttackThrottleAircraft",
            "AttackThrottleShip",
            "AttackThrottleSubmarine",
            "TransitAltitudeAircraft",
            "StationAltitudeAircraft",
            "AttackAltitudeAircraft",
            "TransitDepthSubmarine",
            "StationDepthSubmarine",
            "AttackDepthSubmarine",
            "StrikeMinimumTrigger",
            "StrikeMax",
            "StrikeAutoPlanner",
            "StrikeMinDistAircraft",
            "StrikeMaxDistAircraft",
            "StrikeMinDistShip",
            "StrikeMaxDistShip",
            "FocusOnStrike",
            "Armingdelay",
            "MinesLaidInSet",
            "MinesLaidInterval",
            "MinesLaidSetInterval",
            "MinesLaidMethod",
            "subtype",
            "DestinationUnitID",
            "MoveAllCargo",
            "AllowGroundUnitSelfDeliveryFromCargo",
            "use_refuel_unrep",
            "tankerUsage",
            "launchMissionWithoutTankersInPlace",
            "TankerFollowsReceivers",
            "KeepOnMissionWithoutTankersInPlace",
            "tankerMinNumber_total",
            "tankerMinNumber_airborne",
            "tankerMinNumber_station",
            "maxReceiversInQueuePerTanker_airborne",
            "fuelQtyToStartLookingForTanker_airborne",
            "tankerMaxDistance_airborne",
            "TankerOneTime",
            "TankerMaxReceivers",
        ):
            if descriptor[field] is not None:
                details[field] = descriptor[field]
        if descriptor["tankerMissionList"] is not None:
            details["tankerMissionList"] = lua.table_from(
                ordered_table_values(descriptor["tankerMissionList"])
            )
        for zone_field in ("PatrolZone", "ProsecutionZone", "Zone"):
            if descriptor[zone_field] is not None:
                details[zone_field] = zone_wrapper(descriptor[zone_field])
        for field, value in (mission_readback_overrides or {}).items():
            details[field] = value
        flight_field = "StrikeFlightSize" if mission_type == 1 else "FlightSize"
        group_field = "StrikeGroupSize" if mission_type == 1 else "GroupSize"
        if flight_size_readback_mode == "build_1868_core":
            core = mission["__mission"]
            if descriptor[flight_field] is not None:
                core["FlightSize"]["value"] = descriptor[flight_field]
                details[flight_field] = "Command_Core.Mission+_FlightSize"
            if descriptor[group_field] is not None:
                core["GroupSize"]["value"] = descriptor[group_field]
                details[group_field] = "Command_Core.Mission+_GroupSize"
        if descriptor[flight_field] is not None:
            if flight_size_readback_mode == "returned_only":
                returned_data = table_dict(mission)
                returned_data[details_name] = _lua_table(lua, table_dict(details))
                returned = _lua_table(lua, returned_data)
                details[flight_field] = None
                return returned
            if flight_size_readback_mode == "conflict":
                requested = int(cast(int, descriptor[flight_field]))
                details[flight_field] = 4 if requested != 4 else 2
                return mission
            if flight_size_readback_mode == "named_enum":
                size_name = {
                    0: "None",
                    1: "SingleAircraft",
                    2: "TwoAircraft",
                    3: "ThreeAircraft",
                    4: "FourAircraft",
                    6: "SixAircraft",
                }[int(cast(int, descriptor[flight_field]))]
                details[flight_field] = _lua_table(lua, {"Description": size_name})
            elif flight_size_readback_mode == "value_then_code":
                details[flight_field] = _lua_table(
                    lua,
                    {"Value": "TwoAircraft", "Code": 2},
                )
            elif flight_size_readback_mode == "name_then_description":
                details[flight_field] = _lua_table(
                    lua,
                    {"Name": "Size", "Description": "TwoAircraft"},
                )
            elif flight_size_readback_mode == "missing":
                details[flight_field] = None
        return mission

    def create_mission_flight_plan(
        side: object,
        mission_guid: object,
        options: Any,
    ) -> Any | None:
        option_call = table_dict(options)
        capture_call(
            "create_mission_flight_plan",
            (str(side), str(mission_guid), option_call),
        )
        mission = get_mission(side, mission_guid)
        if mission is None:
            return None
        existing = (
            [] if mission["flightlist"] is None else ordered_table_values(mission["flightlist"])
        )
        flight_number = len(existing) + 1
        flight = _lua_table(
            lua,
            {
                "GUID": f"FLIGHT-{flight_number}",
                "Name": f"Flight {flight_number}",
                "course": lua.table_from(
                    [
                        _lua_table(
                            lua,
                            {
                                "GUID": f"WAYPOINT-{flight_number}-1",
                                "Name": "Ingress",
                                "Description": "Generated ingress",
                                "TypeOf": "TurningPoint",
                                "latitude": 20.5,
                                "longitude": 120.5,
                                "Zulu": "2026-07-16T12:00:00Z",
                                "DesiredSpeed": 450,
                                "DesiredAltitude": 9000,
                                "DesiredAltitudeTF": False,
                                "PresetThrottle": "Cruise",
                            },
                        )
                    ]
                ),
            },
        )
        mission["flightlist"] = lua.table_from([*existing, flight])
        if option_call.get("TAKEOFFTIME") is not None:
            mission["TakeOffTime"] = option_call["TAKEOFFTIME"]
        if option_call.get("TIMEONTARGET") is not None:
            mission["TimeOnTargetStation"] = option_call["TIMEONTARGET"]
        return flight

    def delete_mission(side: object, mission_guid: object) -> bool:
        capture_call("delete_mission", (str(side), str(mission_guid)))
        if mission_delete_mode == "failure":
            return False
        if mission_delete_mode == "residual":
            return True
        return fixture.missions_by_guid.pop(str(mission_guid), None) is not None

    def target_values(value: object) -> list[str]:
        if hasattr(value, "items"):
            return [str(item) for item in ordered_table_values(value)]
        return [str(value)]

    def canonical_target_values(values: list[str]) -> list[str]:
        if target_api_return_mode == "canonical_not_in_before":
            return ["UNIT-RED-NOT-PRESENT"]
        return [target_guid_aliases.get(target, target) for target in values]

    def target_api_result(canonical_values: list[str]) -> Any:
        returned: list[object] = list(canonical_values)
        if target_api_return_mode == "invalid_extra":
            returned.append(_lua_table(lua, {"Name": "Not a target GUID"}))
        return lua.table_from(returned)

    def assign_target(value: object, mission_guid: object) -> Any | None:
        values = target_values(value)
        capture_call("assign_target", (tuple(values), str(mission_guid)))
        mission = fixture.missions_by_guid.get(str(mission_guid))
        if mission is None:
            return None
        existing = [str(item) for item in ordered_table_values(mission["targetlist"])]
        canonical_values = canonical_target_values(values)
        for target in canonical_values:
            if target not in existing:
                existing.append(target)
        mission["targetlist"] = lua.table_from(existing)
        return target_api_result(canonical_values)

    def remove_target(value: object, mission_guid: object) -> Any | None:
        values = target_values(value)
        capture_call("remove_target", (tuple(values), str(mission_guid)))
        mission = fixture.missions_by_guid.get(str(mission_guid))
        if mission is None:
            return None
        canonical_values = canonical_target_values(values)
        existing = [str(item) for item in ordered_table_values(mission["targetlist"])]
        mission["targetlist"] = lua.table_from(
            [target for target in existing if target not in canonical_values]
        )
        return target_api_result(canonical_values)

    def assigned_cargo_values(mission: Any) -> list[Any]:
        return list(ordered_table_values(mission["assignedCargo"]))

    def replace_assigned_cargo(mission: Any, values: list[Any]) -> Any:
        mission["assignedCargo"] = lua.table_from(values)
        return mission["assignedCargo"]

    def add_assigned_cargo(
        mission: Any,
        object_type: object,
        dbid: object,
        cargo_guid: object,
        *_unused: object,
    ) -> Any:
        if mission_cargo_update_mode == "no_op_nil":
            return None
        if mission_cargo_update_mode == "no_op_truthy":
            return True
        values = assigned_cargo_values(mission)
        values.append(
            _lua_table(
                lua,
                {
                    "type": int(cast(int, object_type)),
                    "dbid": int(cast(int, dbid)),
                    "GUID": str(cargo_guid),
                    "quantity": 1,
                },
            )
        )
        return replace_assigned_cargo(mission, values)

    def remove_assigned_cargo(
        mission: Any,
        object_type: object,
        dbid: object,
        cargo_guid: object,
        *_unused: object,
    ) -> Any:
        if mission_cargo_update_mode == "no_op_nil":
            return None
        if mission_cargo_update_mode == "no_op_truthy":
            return True
        values = [
            item
            for item in assigned_cargo_values(mission)
            if not (
                int(item["type"]) == int(cast(int, object_type))
                and int(item["dbid"]) == int(cast(int, dbid))
                and str(item["GUID"]) == str(cargo_guid)
            )
        ]
        return replace_assigned_cargo(mission, values)

    def add_assigned_cargo_mount(
        mission: Any,
        dbid: object,
        quantity: object,
        *_unused: object,
    ) -> Any:
        if mission_cargo_update_mode == "no_op_nil":
            return None
        if mission_cargo_update_mode == "no_op_truthy":
            return True
        values = assigned_cargo_values(mission)
        values.append(
            _lua_table(
                lua,
                {
                    "type": 1,
                    "dbid": int(cast(int, dbid)),
                    "GUID": "",
                    "quantity": int(cast(int, quantity)),
                },
            )
        )
        return replace_assigned_cargo(mission, values)

    def remove_assigned_cargo_mount(
        mission: Any,
        dbid: object,
        quantity: object,
        *_unused: object,
    ) -> Any:
        if mission_cargo_update_mode == "no_op_nil":
            return None
        if mission_cargo_update_mode == "no_op_truthy":
            return True
        remaining = int(cast(int, quantity))
        values: list[Any] = []
        for item in assigned_cargo_values(mission):
            wrapper = item
            if int(wrapper["dbid"]) == int(cast(int, dbid)) and remaining > 0:
                current = int(wrapper["quantity"])
                removed = min(current, remaining)
                current -= removed
                remaining -= removed
                if current > 0:
                    wrapper["quantity"] = current
                    values.append(wrapper)
            else:
                values.append(wrapper)
        return replace_assigned_cargo(mission, values)

    cargo_fixture = fixture.missions_by_guid["MISSION-BLUE-2"]
    cargo_fixture["addAssignedCargo"] = add_assigned_cargo
    cargo_fixture["removeAssignedCargo"] = remove_assigned_cargo
    cargo_fixture["addAssignedCargoMount"] = add_assigned_cargo_mount
    cargo_fixture["removeAssignedCargoMount"] = remove_assigned_cargo_mount

    doctrine_states = {
        target: _lua_table(
            lua,
            {
                "weapon_control_status_air": 0,
                "weapon_control_status_surface": 1,
                "weapon_control_status_subsurface": 2,
                "weapon_control_status_land": "Free: 0",
                "use_nuclear_weapons": False,
                "use_refuel_unrep": "Never: 1",
                "engage_opportunity_targets": True,
                "automatic_evasion": True,
                "ignore_plotted_course": False,
                "ignore_emcon_while_under_attack": True,
                "maintain_standoff": False,
                "use_sams_in_anti_surface_mode": True,
                "engaging_ambiguous_targets": 1,
                "fuel_state_planned": "Joker",
                "fuel_state_rtb": 2,
                "weapon_state_planned": "Winchester",
                "weapon_state_rtb": 1,
                "withdraw_on_attack": 2,
                "withdraw_on_damage": 1,
                "withdraw_on_defence": 3,
                "withdraw_on_fuel": 2,
                "bvr_logic": 1,
                "dipping_sonar": 0,
                "use_aip": 2,
                "recharge_on_attack": 30,
                "recharge_on_patrol": 50,
                "emcon": _lua_table(
                    lua,
                    {"radar": 0, "sonar": 1, "oecm": 0},
                ),
            },
        )
        for target in ("SIDE-BLUE", "UNIT-BLUE-1", "MISSION-BLUE-1")
    }

    def doctrine_target(selector: Any) -> str:
        return str(selector["mission"] or selector["guid"] or selector["side"])

    def get_doctrine(selector: Any) -> Any | None:
        target = doctrine_target(selector)
        side = selector["side"]
        capture_call(
            "get_doctrine",
            {
                "target": target,
                "side": None if side is None else str(side),
                "actual": bool(selector["actual"]),
            },
        )
        if selector["mission"] is not None and side is None:
            raise RuntimeError("To select a mission you need to define a side.")
        return doctrine_states.get(target)

    def set_doctrine(selector: Any, updates: Any) -> Any | None:
        target = doctrine_target(selector)
        call = table_dict(updates)
        capture_call("set_doctrine", (target, call))
        doctrine = doctrine_states.get(target)
        if doctrine is None:
            return None
        wcs = {"Free": 0, "Tight": 1, "Hold": 2}
        for field, value in call.items():
            if value == "inherit":
                doctrine[field] = None
            elif field.startswith("weapon_control_status_"):
                doctrine[field] = wcs[str(value)]
            else:
                doctrine[field] = value
        return doctrine

    def set_emcon(scope: object, target: object, grammar: object) -> bool:
        capture_call("set_emcon", (str(scope), str(target), str(grammar)))
        doctrine = doctrine_states.get(str(target))
        if doctrine is None:
            return False
        clauses = str(grammar).split(";")
        inherit = clauses[0] == "Inherit"
        clauses = clauses[1:] if inherit else clauses
        emcon = doctrine["emcon"]
        for clause in clauses:
            transmitter, status = clause.split("=", maxsplit=1)
            emcon[transmitter.lower()] = 1 if status == "Active" else 0
        return True

    def set_time_compression(code: object) -> None:
        numeric = int(cast(int, code))
        capture_call("set_time_compression", numeric)
        scenario["TimeCompression"] = {0: 1, 1: 2, 2: 5, 3: 15, 4: 30, 5: 150}[numeric]

    def get_side_posture(side_a: object, side_b: object) -> str:
        call = (str(side_a), str(side_b))
        capture_call("get_side_posture", call)
        return posture_state.get(call, "N")

    def weapon_allocation(
        attacker_guid: object,
        contact_guid: object,
        side_guid: object,
    ) -> Any:
        capture_call(
            "weapon_allocation",
            (
                None if attacker_guid is None else str(attacker_guid),
                str(contact_guid),
                str(side_guid),
            ),
        )
        if weapon_allocation_returns_nil:
            return None
        return lua.table_from(
            [
                _lua_table(
                    lua,
                    {
                        "shooter": "UNIT-BLUE-1",
                        "qtyAssigned": 2,
                        "weapon": 301,
                        "weaponName": "Test AAM",
                        "target": str(contact_guid),
                        "qtyFired": 1,
                    },
                )
            ]
        )

    def adjust_weapon_record(
        weapons: Any,
        weapon_dbid: int,
        descriptor: dict[str, object],
    ) -> int:
        for item in ordered_table_values(weapons):
            weapon = cast(Any, item)
            if int(weapon["wpn_dbid"]) != weapon_dbid:
                continue
            current = int(weapon["wpn_current"])
            if descriptor.get("fillout") is True:
                current = int(
                    cast(
                        int | str | float,
                        descriptor.get("maxcap") or weapon["wpn_maxcap"],
                    )
                )
            elif descriptor.get("remove") is True:
                current = max(0, current - int(cast(int, descriptor["number"])))
            else:
                current += int(cast(int, descriptor["number"]))
            weapon["wpn_current"] = current
            return current
        return 0

    def add_weapon_to_magazine(descriptor: Any) -> int:
        call = table_dict(descriptor)
        capture_call("add_weapon_to_magazine", call)
        unit = fixture.units_by_guid.get(str(call.get("guid")))
        if unit is None:
            return 0
        for item in ordered_table_values(unit["magazines"]):
            magazine = cast(Any, item)
            if str(magazine["mag_guid"]) == str(call.get("mag_guid")):
                return adjust_weapon_record(
                    magazine["mag_weapons"],
                    int(cast(int, call["wpn_dbid"])),
                    call,
                )
        return 0

    def add_reloads_to_unit(descriptor: Any) -> int:
        call = table_dict(descriptor)
        capture_call("add_reloads_to_unit", call)
        unit = fixture.units_by_guid.get(str(call.get("guid")))
        if unit is None:
            return 0
        for item in ordered_table_values(unit["mounts"]):
            mount = cast(Any, item)
            if str(mount["mount_GUID"]) == str(call.get("mount_guid")):
                return adjust_weapon_record(
                    mount["mount_weapons"],
                    int(cast(int, call["wpn_dbid"])),
                    call,
                )
        return 0

    def transfer_cargo(
        from_unit: object,
        to_unit: object,
        cargo_list: Any,
    ) -> bool:
        normalized: list[object] = []
        for item in ordered_table_values(cargo_list):
            if hasattr(item, "items"):
                normalized.append(tuple(ordered_table_values(item)))
            else:
                normalized.append(str(item))
        capture_call(
            "transfer_cargo",
            (str(from_unit), str(to_unit), tuple(normalized)),
        )
        return True

    def unload_cargo(unit_guid: object) -> bool:
        capture_call("unload_cargo", str(unit_guid))
        return True

    wra_state = _lua_table(
        lua,
        {
            "level": "Unit",
            "target_type": _lua_table(lua, {"value__": 2001}),
            "WRA_301": _lua_table(
                lua,
                {
                    "weapon_dbid": 301,
                    "weapon_name": "Test AAM",
                    "qty_salvo": 2,
                    "shooter_salvo": 1,
                    "firing_range": "75ofmax",
                    "self_defence": "Max",
                },
            ),
        },
    )

    def get_doctrine_wra(selector: Any) -> Any:
        capture_call("get_doctrine_wra", table_dict(selector))
        if selector["target_type"] == "NoMatch":
            return None
        return wra_state

    def set_doctrine_wra(selector: Any, settings: Any) -> Any:
        call = table_dict(selector)
        values = tuple(ordered_table_values(settings))
        capture_call("set_doctrine_wra", (call, values))
        entry = wra_state["WRA_301"]
        (
            entry["qty_salvo"],
            entry["shooter_salvo"],
            entry["firing_range"],
            entry["self_defence"],
        ) = values
        return wra_state

    event_components: dict[str, dict[str, Any]] = {
        "trigger": {
            "TRIGGER-BASE": _lua_table(
                lua,
                {
                    "guid": "TRIGGER-BASE",
                    "description": "Existing Trigger",
                    "type": "Time",
                },
            )
        },
        "condition": {
            "CONDITION-BASE": _lua_table(
                lua,
                {
                    "guid": "CONDITION-BASE",
                    "description": "Existing Condition",
                    "type": "LuaScript",
                    "ScriptText": "return true\r\n",
                },
            )
        },
        "action": {
            "ACTION-COMPONENT-BASE": _lua_table(
                lua,
                {
                    "guid": "ACTION-COMPONENT-BASE",
                    "description": "Existing Action",
                    "type": "Message",
                },
            ),
            "ACTION-COMPONENT-MANAGED": _lua_table(
                lua,
                {
                    "guid": "ACTION-COMPONENT-MANAGED",
                    "description": "CMOAgentBridge protected action",
                    "type": "Message",
                },
            ),
        },
    }
    events: dict[str, Any] = {
        "EVENT-BASE": _lua_table(
            lua,
            {
                "guid": "EVENT-BASE",
                "description": "Existing Event",
                "isActive": False,
                "isShown": False,
                "IsRepeatable": False,
                "Probability": 100,
                "triggers": lua.table_from([]),
                "conditions": lua.table_from([]),
                "actions": lua.table_from([]),
            },
        )
    }

    def find_wrapper(items: dict[str, Any], selector: object) -> Any | None:
        value = str(selector)
        direct = items.get(value)
        if direct is not None:
            return direct
        for wrapper in items.values():
            if value in {
                str(wrapper["guid"]),
                str(wrapper["name"]),
                str(wrapper["description"]),
            }:
                return wrapper
        return None

    def get_events(level: object) -> Any:
        numeric_level = int(cast(int, level))
        capture_call("get_events", numeric_level)
        return lua.table_from(list(events.values()))

    def get_event(selector: object, level: object) -> Any | None:
        call = (str(selector), int(cast(int, level)))
        capture_call("get_event", call)
        return find_wrapper(events, call[0])

    def set_event(selector: object, descriptor: Any) -> Any | None:
        call = table_dict(descriptor)
        selector_text = str(selector)
        capture_call("set_event", (selector_text, call))
        mode = str(call["mode"])
        if mode == "add":
            event = _lua_table(
                lua,
                {
                    "guid": f"EVENT-ADDED-{len(events) + 1}",
                    "name": selector_text,
                    "description": selector_text,
                    "isActive": bool(call.get("isActive", False)),
                    "isShown": bool(call.get("isShown", False)),
                    "IsRepeatable": bool(call.get("IsRepeatable", False)),
                    "Probability": int(cast(int, call.get("Probability", 100))),
                    "triggers": lua.table_from([]),
                    "conditions": lua.table_from([]),
                    "actions": lua.table_from([]),
                },
            )
            events[str(event["guid"])] = event
            return event
        event = find_wrapper(events, selector_text)
        if event is None:
            return None
        if mode == "remove":
            events.pop(str(event["guid"]), None)
            return event
        if call.get("newname") is not None:
            event["name"] = call["newname"]
            event["description"] = call["newname"]
        for field in ("isActive", "isShown", "IsRepeatable", "Probability"):
            if call.get(field) is not None:
                event[field] = call[field]
        return event

    def set_event_component(kind: str, descriptor: Any) -> Any | None:
        call = table_dict(descriptor)
        capture_call(f"set_{kind}", call)
        store = event_components[kind]
        selector = str(call["description"])
        mode = str(call["mode"])
        if mode == "add":
            prefix = {
                "trigger": "TRIGGER",
                "condition": "CONDITION",
                "action": "ACTION-COMPONENT",
            }[kind]
            component_data: dict[str, object] = {
                "guid": f"{prefix}-ADDED-{len(store) + 1}",
                "name": selector,
                "description": selector,
                "type": str(call["type"]),
            }
            for key, value in call.items():
                if key not in {"mode", "description", "type", "newname"}:
                    component_data[key] = value
            component = _lua_table(lua, component_data)
            store[str(component["guid"])] = component
            return component
        component = find_wrapper(store, selector)
        if component is None:
            return None
        if mode == "remove":
            store.pop(str(component["guid"]), None)
            return component
        if mode == "update":
            if call.get("newname") is not None:
                component["name"] = call["newname"]
                component["description"] = call["newname"]
            for key, value in call.items():
                if key not in {"mode", "description", "newname"}:
                    component[key] = value
        return component

    def set_trigger(descriptor: Any) -> Any | None:
        return set_event_component("trigger", descriptor)

    def set_condition(descriptor: Any) -> Any | None:
        return set_event_component("condition", descriptor)

    def set_action(descriptor: Any) -> Any | None:
        return set_event_component("action", descriptor)

    def set_event_component_link(
        kind: str,
        event_selector: object,
        descriptor: Any,
    ) -> Any | None:
        call = table_dict(descriptor)
        event_selector_text = str(event_selector)
        capture_call(f"set_event_{kind}", (event_selector_text, call))
        event = find_wrapper(events, event_selector_text)
        component = find_wrapper(event_components[kind], call["description"])
        if event is None or component is None:
            return None
        event_field = f"{kind}s"
        linked = ordered_table_values(event[event_field])
        mode = str(call["mode"])
        if mode == "add":
            if component not in linked:
                linked.append(component)
        elif mode == "remove":
            linked = [item for item in linked if item is not component]
        elif mode == "replace":
            replacement = find_wrapper(
                event_components[kind],
                call.get("ReplacedBy", ""),
            )
            if replacement is None:
                return None
            linked = [replacement if item is component else item for item in linked]
        event[event_field] = lua.table_from(linked)
        return event

    def set_event_trigger(event_selector: object, descriptor: Any) -> Any | None:
        return set_event_component_link("trigger", event_selector, descriptor)

    def set_event_condition(event_selector: object, descriptor: Any) -> Any | None:
        return set_event_component_link("condition", event_selector, descriptor)

    def set_event_action(event_selector: object, descriptor: Any) -> Any | None:
        return set_event_component_link("action", event_selector, descriptor)

    special_actions = {
        "ACTION-BLUE-1": _lua_table(
            lua,
            {
                "guid": "ACTION-BLUE-1",
                "name": "Emergency Reinforcement",
                "description": "Deploy reserve aircraft",
                "isActive": True,
                "IsRepeatable": False,
                "ScriptText": "ScenEdit_AddUnit(...)",
                "side": "SIDE-BLUE",
            },
        )
    }

    def find_special_action(selector: object) -> Any | None:
        return find_wrapper(special_actions, selector)

    def get_special_action(descriptor: Any) -> Any | None:
        call = table_dict(descriptor)
        capture_call("get_special_action", call)
        if call.get("side") is not None and not is_blue_side(call.get("side")):
            return None
        if call.get("mode") == "list":
            return lua.table_from(list(special_actions.values()))
        return find_special_action(call.get("ActionNameOrID", ""))

    def add_special_action(descriptor: Any) -> Any:
        call = table_dict(descriptor)
        capture_call("add_special_action", call)
        action = _lua_table(
            lua,
            {
                "guid": f"ACTION-BLUE-{len(special_actions) + 1}",
                "name": str(call["ActionNameOrID"]),
                "description": str(call.get("description", "")),
                "isActive": bool(call.get("IsActive", False)),
                "IsRepeatable": bool(call.get("IsRepeatable", False)),
                "ScriptText": str(call.get("ScriptText", "")),
                "side": str(call["side"]),
            },
        )
        special_actions[str(action["guid"])] = action
        return action

    def set_special_action(descriptor: Any) -> Any | None:
        call = table_dict(descriptor)
        capture_call("set_special_action", call)
        action = find_special_action(call["ActionNameOrID"])
        if action is None:
            return None
        if call.get("mode") == "remove":
            special_actions.pop(str(action["guid"]), None)
            return action
        field_mapping = {
            "newname": "name",
            "description": "description",
            "isActive": "isActive",
            "IsRepeatable": "IsRepeatable",
            "ScriptText": "ScriptText",
        }
        for descriptor_field, wrapper_field in field_mapping.items():
            if call.get(descriptor_field) is not None:
                action[wrapper_field] = call[descriptor_field]
        return action

    def execute_special_action(action_guid: object) -> str | None:
        guid = str(action_guid)
        capture_call("execute_special_action", guid)
        action = special_actions.get(guid)
        if action is None:
            return None
        if special_action_execute_effect == "delete":
            special_actions.pop(guid)
        elif special_action_execute_effect == "rename":
            action["name"] = "Renamed after execution"
        return "Ok"

    def get_sides() -> Any:
        capture_call("get_sides", None)
        return fixture.sides

    globals_.VP_GetScenario = lambda: scenario
    globals_.VP_SetTimeCompression = set_time_compression
    globals_.VP_GetSides = get_sides
    globals_.GetBuildNumber = lambda: build_text
    globals_.ScenEdit_CurrentTime = lambda: 1_768_478_400
    globals_.ScenEdit_GetUnit = get_unit
    globals_.ScenEdit_GetContacts = get_contacts
    globals_.ScenEdit_GetContact = get_contact
    globals_.ScenEdit_GetSidePosture = get_side_posture
    globals_.ScenEdit_QueryDB = query_db
    globals_.Tool_Range = tool_range
    globals_.World_GetElevation = world_get_elevation
    globals_.World_GetLocation = world_get_location
    globals_.ScenEdit_WeaponAllocation = weapon_allocation
    globals_.ScenEdit_GetMissions = get_missions
    globals_.ScenEdit_GetMission = get_mission
    globals_.ScenEdit_GetScore = get_score
    globals_.ScenEdit_GetWeather = get_weather
    globals_.ScenEdit_SetWeather = set_weather
    globals_.SetScenarioTitle = set_scenario_title
    globals_.ScenEdit_SetTime = set_time
    globals_.ScenEdit_AddSide = add_side
    globals_.ScenEdit_SetSideOptions = set_side_options
    globals_.ScenEdit_SetSidePosture = set_side_posture
    globals_.ScenEdit_SetScore = set_score
    globals_.ScenEdit_SetUnit = set_unit
    globals_.ScenEdit_AddUnit = add_unit
    globals_.ScenEdit_GetLoadout = get_loadout
    globals_.ScenEdit_SetLoadout = set_loadout
    globals_.ScenEdit_AddWeaponToUnitMagazine = add_weapon_to_magazine
    globals_.ScenEdit_AddReloadsToUnit = add_reloads_to_unit
    globals_.ScenEdit_TransferCargo = transfer_cargo
    globals_.ScenEdit_UnloadCargo = unload_cargo
    globals_.ScenEdit_RefuelUnit = refuel_unit
    globals_.ScenEdit_AttackContact = attack_contact
    globals_.ScenEdit_DeleteUnit = delete_unit
    globals_.ScenEdit_AssignUnitToMission = assign_unit_to_mission
    globals_.ScenEdit_GetReferencePoints = get_reference_points
    globals_.ScenEdit_AddReferencePoint = add_reference_point
    globals_.ScenEdit_SetReferencePoint = set_reference_point
    globals_.ScenEdit_DeleteReferencePoint = delete_reference_point
    globals_.ScenEdit_AddMission = add_mission
    globals_.ScenEdit_SetMission = set_mission
    globals_.ScenEdit_CreateMissionFlightPlan = create_mission_flight_plan
    globals_.ScenEdit_DeleteMission = delete_mission
    globals_.ScenEdit_AssignUnitAsTarget = assign_target
    globals_.ScenEdit_RemoveUnitAsTarget = remove_target
    globals_.ScenEdit_GetDoctrine = get_doctrine
    globals_.ScenEdit_SetDoctrine = set_doctrine
    globals_.ScenEdit_GetDoctrineWRA = get_doctrine_wra
    globals_.ScenEdit_SetDoctrineWRA = set_doctrine_wra
    globals_.ScenEdit_SetEMCON = set_emcon
    globals_.ScenEdit_GetEvents = get_events
    globals_.ScenEdit_GetEvent = get_event
    globals_.ScenEdit_SetEvent = set_event
    globals_.ScenEdit_SetTrigger = set_trigger
    globals_.ScenEdit_SetCondition = set_condition
    globals_.ScenEdit_SetAction = set_action
    globals_.ScenEdit_SetEventTrigger = set_event_trigger
    globals_.ScenEdit_SetEventCondition = set_event_condition
    globals_.ScenEdit_SetEventAction = set_event_action
    globals_.ScenEdit_GetSpecialAction = get_special_action
    globals_.ScenEdit_AddSpecialAction = add_special_action
    globals_.ScenEdit_SetSpecialAction = set_special_action
    globals_.ScenEdit_ExecuteSpecialAction = execute_special_action
    export_attempts = 0

    def export_inst(side: object, units: Any, file_data: Any) -> int:
        nonlocal export_attempts
        export_attempts += 1
        capture_call(
            "export_inst",
            (str(file_data["filename"]), str(file_data["comment"])),
        )
        if export_attempts <= export_failures_before_success:
            raise RuntimeError("simulated ExportInst failure")
        if export_attempts <= zero_export_results_before_success:
            return 0
        if stale_export_anchor_after_first_success and export_attempts == 2:
            blue = fixture.sides[2]
            blue["units"] = lua.table_from(
                [_lua_table(lua, {"guid": "UNIT-BLUE-0", "name": "Bravo Destroyer"})]
            )
            return 0
        captured["side"] = side
        captured["units"] = tuple(cast(str, units[index]) for index in range(1, len(units) + 1))
        captured["comment"] = file_data["comment"]
        return 1

    globals_.ScenEdit_ExportInst = export_inst
    if fixture_script:
        globals_.record_mission_read = record_mission_read
        lua.execute(fixture_script)
    globals_.CMO_AGENT_BRIDGE_DELIVERY = lua.table_from(
        {
            "request_id": str(request_id),
            "delivery_id": str(delivery_id),
            "delivery_kind": "request",
            "request_hash": request_hash,
            "runtime_version": snapshot.runtime_version,
            "runtime_tag": snapshot.runtime_tag,
            "runtime_asset_sha256": snapshot.runtime_asset_sha256,
            "release_id": snapshot.release_id,
            "body_json": body_bytes.decode("utf-8"),
        }
    )

    dispatcher = render_dispatcher(snapshot).decode("utf-8")
    if remove_g_table_before_dispatch:
        globals_._G = None
    failed_export_attempts = export_failures_before_success + zero_export_results_before_success
    for index in range(repeat_dispatches):
        if index > 0 and clear_delivery_cache_between_dispatches:
            globals_.CMO_AGENT_BRIDGE_RESPONSE_CACHE = None
        expected_dispatch = index >= failed_export_attempts
        assert lua.execute(dispatcher) is expected_dispatch
    comments = cast(str, captured["comment"])
    raw_inst = json.dumps(
        {"Comments": comments, "Units": ["ignored export anchor"]},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    expectation = ResponseExpectation(
        request_id=request_id,
        allowed_deliveries=(AllowedDelivery(delivery_id, "request"),),
        request_hash=request_hash,
        expected_lineage_id=None if status_bootstrap else LINEAGE_ID,
        expected_activation_id=None if status_bootstrap else activation_id,
        status_bootstrap=status_bootstrap,
        activation_candidate=activation_id if status_bootstrap else None,
        runtime_snapshot=snapshot,
        invocation=invocation,
    )
    accepted = parse_inst_response(raw_inst, expectation)
    assert accepted.ok is expect_ok
    if accepted.ok:
        assert accepted.result is not None
        payload = accepted.result
    else:
        assert accepted.error is not None
        payload = cast(JsonValue, accepted.error.model_dump(mode="json"))
    return _LuaRun(
        result=payload,
        settlement=accepted.settlement.state if accepted.settlement is not None else None,
        export_side=cast(str, captured["side"]),
        export_units=cast(tuple[str, ...], captured["units"]),
        score_sides=tuple(cast(list[str], captured["score_sides"])),
        set_unit_calls=tuple(cast(list[dict[str, JsonValue]], captured["set_unit_calls"])),
        assign_mission_calls=tuple(
            cast(list[tuple[str, str, bool]], captured["assign_mission_calls"])
        ),
        api_calls={
            name: tuple(values)
            for name, values in cast(
                dict[str, list[object]],
                captured["api_calls"],
            ).items()
        },
        mission_target_guids={
            guid: tuple(str(target) for target in ordered_table_values(mission["targetlist"]))
            for guid, mission in fixture.missions_by_guid.items()
        },
    )


def test_lua_status_round_trip_uses_official_string_build_shape() -> None:
    run = _run_lua("bridge.status", {})
    result = cast(dict[str, JsonValue], run.result)

    assert result["build"] == 1868
    assert result["lineage_id"] == str(LINEAGE_ID)
    assert run.export_side == "SIDE-BLUE"
    assert run.export_units == ("UNIT-BLUE-1",)


def test_status_prefers_build_to_product_version() -> None:
    raw = "Command: Modern Operations v1.10 - Build 1900.27"
    result = cast(dict[str, Any], _run_lua("bridge.status", {}, build_text=raw).result)
    assert result["build"] == 1900
    assert result["build_text"] == raw


@pytest.mark.parametrize(
    ("operation", "arguments", "write"),
    [
        ("unit.set", {"unit_guid": "UNIT-BLUE-1", "name": "Never written"}, True),
        (
            "lua.call",
            {
                "function": "ScenEdit_SetWeather",
                "arguments": {
                    "temperature_c": 12.0,
                    "rainfall": 1.5,
                    "undercloud_fraction": 0.2,
                    "sea_state": 3,
                },
            },
            True,
        ),
        ("lua.call", {"function": "ScenEdit_GetWeather", "arguments": {}}, False),
        ("scenario.get", {}, False),
    ],
)
@pytest.mark.parametrize("other_file", [True, False])
def test_reload_rejects_stale_requests_before_the_write_barrier(
    operation: str,
    arguments: dict[str, object],
    write: bool,
    other_file: bool,
) -> None:
    script = "CMO_AGENT_BRIDGE_END_BINDING=nil"
    if other_file:
        script += """
        local sc=VP_GetScenario()
        sc.guid='11111111-1234-4111-8111-111111111111'
        """
    run = _run_lua(operation, arguments, fixture_script=script, expect_ok=False)
    result = cast(dict[str, Any], run.result)
    assert result["code"] == ("SCENARIO_CHANGED" if other_file else "ACTIVATION_MISMATCH")
    evidence = result.get("mutation_not_started")
    assert (evidence is not None) == write
    if evidence:
        assert evidence["operation"] == operation
        assert evidence["execute_started"] is False
    assert not run.set_unit_calls and not run.api_calls["set_weather"]


def _workflow_plan() -> dict[str, object]:
    return {
        "side_guid": "SIDE-BLUE",
        "allow_reassignment": True,
        "missions": [
            {
                "id": "P",
                "type": "patrol",
                "subtype": "aaw",
                "area": [[0, 0], [1, 2], [3, 4]],
                "assigned_units": ["UNIT-BLUE-1"],
                "after": ["S"],
                "flight_size": 4,
                "use_flight_size": True,
                "minimum_aircraft_required": 2,
                "on_station": 8,
                "active": True,
                "flight_plan": {"mode": "tot", "at": "2026/01/02 00:00:00"},
            },
            {"id": "S", "type": "support", "area": [[0, 1], [1, 2]]},
        ],
    }


def test_plan_uses_forward_aliases_verifies_flights_and_redelivery_is_safe() -> None:
    run = _run_lua("plan.apply", _workflow_plan(), repeat_dispatches=2)
    result = cast(dict[str, Any], run.result)
    patrol, support = result["missions"]
    assert result["verified"] and result["status"] == "applied" and result["stopped_at"] is None
    assert patrol["after_mission_guids"] == [support["mission_guid"]]
    assert patrol["created_flight_guids"] == ["FLIGHT-1"]
    assert patrol["active"] and not support["active"]
    assert patrol["stage"] == support["stage"] == "verified"
    assert run.assign_mission_calls == (("UNIT-BLUE-1", patrol["mission_guid"], False),)
    assert len(run.api_calls["add_reference_point"]) == 5
    assert len(run.api_calls["add_mission"]) == 2
    assert len(run.api_calls["create_mission_flight_plan"]) == 1


@pytest.mark.parametrize(
    ("override", "reason"),
    [
        ({"side_guid": "SIDE-RED"}, "current player"),
        ({"scenario_guid": "not-here"}, "another scenario"),
        ({"allow_reassignment": False}, "Already assigned"),
    ],
)
def test_plan_live_preflight_fails_before_any_write(
    override: dict[str, object], reason: str
) -> None:
    run = _run_lua("plan.apply", {**_workflow_plan(), **override}, expect_ok=False)
    error = cast(dict[str, Any], run.result)
    assert reason in error["details"]["reason"]
    assert not error["mutation_not_started"]["execute_started"]
    assert not run.api_calls.get("add_reference_point") and not run.api_calls.get("add_mission")


def test_full_batch_is_executed_once_on_a_large_player_side() -> None:
    vertices = [(0, 1), (1, 2), (2, 2), (3, 1), (2, 0), (1, 0)]
    missions = [
        {
            "id": f"Test-{i}",
            "type": "patrol",
            "subtype": "aaw",
            "assigned_units": [f"UNIT-BLUE-{n * 2:04d}" for n in range(i * 6, i * 6 + 6)],
            "area": [[i * 5 + x, 20 + y] for x, y in vertices],
            "after": [f"Test-{i - 1}"] if i else [],
        }
        for i in range(8)
    ]
    run = _run_lua(
        "plan.apply",
        {"side_guid": "SIDE-BLUE", "missions": missions},
        large_unit_count=425,
        repeat_dispatches=2,
    )
    result = cast(dict[str, Any], run.result)
    assert result["verified"] and result["status"] == "applied"
    assert len(run.api_calls["add_mission"]) == 8
    assert len(run.assign_mission_calls) == len(set(run.assign_mission_calls)) == 48
    assert len(run.api_calls["add_reference_point"]) == 48
    rows = result["missions"]
    assert [m["after_mission_guids"] for m in rows] == [[]] + [
        [m["mission_guid"]] for m in rows[:-1]
    ]


def test_plan_preserves_player_contacts_and_ferry_destination_in_mixed_batch() -> None:
    run = _run_lua(
        "plan.apply",
        {
            "side_guid": "SIDE-BLUE",
            "missions": [
                {
                    "id": "S",
                    "type": "strike",
                    "subtype": "land",
                    "target_guids": ["CONTACT-BLUE-0", "CONTACT-BLUE-1"],
                },
                {"id": "F", "type": "ferry", "destination_guid": "UNIT-BLUE-0"},
                {"id": "R", "type": "support", "reference_point_guids": ["RP-4", "RP-2"]},
            ],
        },
    )
    value = cast(dict[str, Any], run.result)
    assert value["verified"] and value["status"] == "applied"
    strike, ferry, relay = value["missions"]
    assert all(not m["active"] and m["stage"] == "verified" for m in (strike, ferry, relay))
    assert relay["reference_point_guids"] == ["RP-4", "RP-2"]
    assert not run.api_calls.get("add_reference_point")
    assert run.api_calls["add_mission"] == (
        ("SIDE-BLUE", "S", "Strike", {"type": "land"}),
        ("SIDE-BLUE", "F", "Ferry", {"destination": "UNIT-BLUE-0"}),
        ("SIDE-BLUE", "R", "Support", {"zone": ("RP-4", "RP-2")}),
    )
    assert run.api_calls["assign_target"] == (
        (("CONTACT-BLUE-0", "CONTACT-BLUE-1"), strike["mission_guid"]),
    )


@pytest.mark.parametrize(
    ("later", "reason"),
    [
        ({"type": "ferry", "destination_guid": "UNIT-RED-1"}, "Missing own destination"),
        (
            {"type": "strike", "subtype": "land", "target_guids": ["CONTACT-EXPIRED"]},
            "Not a current player contact",
        ),
    ],
)
def test_later_invalid_plan_target_prevents_earlier_edits(
    later: dict[str, object], reason: str
) -> None:
    run = _run_lua(
        "plan.apply",
        {
            "side_guid": "SIDE-BLUE",
            "missions": [
                {"id": "R", "type": "support", "area": [[1, 2], [2, 3]]},
                {"id": "Later", **later},
            ],
        },
        expect_ok=False,
    )
    error = cast(dict[str, Any], run.result)
    assert reason in error["details"]["reason"]
    assert not error["mutation_not_started"]["execute_started"]
    assert not run.api_calls.get("add_reference_point") and not run.api_calls.get("add_mission")


def test_plan_does_not_activate_or_replay_a_partly_built_batch() -> None:
    run = _run_lua(
        "plan.apply",
        _workflow_plan(),
        fixture_script="ScenEdit_CreateMissionFlightPlan=function(...) return nil end",
        repeat_dispatches=2,
    )
    value = cast(dict[str, Any], run.result)
    assert not value["verified"] and value["status"] == "partial"
    assert value["stopped_at"] == "P:flight_plan"
    assert value["missions"][0]["flight_status"] == "no_new_flights"
    assert all(m["active"] is False and m["mission_guid"] for m in value["missions"])
    assert len(run.api_calls["add_mission"]) == 2
    assert len(run.assign_mission_calls) == 1


def test_observation_limits_deep_reads_to_selected_player_units() -> None:
    run = _run_lua(
        "observation.get",
        {"mission_guids": ["MISSION-BLUE-1"], "unit_guids": ["UNIT-RED-1", "UNIT-BLUE-1"]},
    )
    result = cast(dict[str, Any], run.result)
    assert result["side_guid"] == "SIDE-BLUE"
    assert result["score"] == 42 and len(result["contacts"]) == 2
    assert result["missions"][0]["assigned_unit_guids"] == ["UNIT-BLUE-1"]
    assert len(run.api_calls["get_unit"]) == 1
    assert [u["guid"] for u in result["units"]] == ["UNIT-BLUE-1"]
    assert result["units"][0]["operating"] is True
    assert result["missing_unit_guids"] == ["UNIT-RED-1"] and result["unavailable"] == ["units"]
    assert result["time_seconds"] == 1768478400


@pytest.mark.parametrize(
    ("kind", "point_count"), [("support", 2), ("support", 4), ("patrol", 4), ("mine_clearing", 4)]
)
def test_observation_support_track_is_not_a_coverage_polygon(kind: str, point_count: int) -> None:
    guid = "MISSION-BLUE-1" if kind == "patrol" else "MISSION-EXTRA"
    run = _run_lua(
        "observation.get",
        {"mission_guids": [guid], "include_unit_status": True},
        extra_mission_class=None if kind == "patrol" else kind,
        fixture_script=f'local id, count = "{guid}", {point_count}\n'
        + """
        local blue = VP_GetSides()[2]
        blue.rps = {
            {guid="A",name="A",latitude=10,longitude=20},
            {guid="B",name="B",latitude=11,longitude=20},
            {guid="C",name="C",latitude=11,longitude=21},
            {guid="D",name="D",latitude=10,longitude=21}
        }
        local mission = ScenEdit_GetMission("SIDE-BLUE",id)
        local points = {"D","A","B","C"}
        while #points > count do table.remove(points) end
        local details = mission.supportmission or mission.patrolmission or mission.mineclearmission
        details.Zone, details.PatrolZone, details.LoopType = points, points, 0
        mission.unitlist = {"UNIT-BLUE-1"}
        local get = ScenEdit_GetUnit
        ScenEdit_GetUnit = function(selector)
            local u = get(selector)
            u.mission = mission
            function u:inArea(area)
                return #area == 4
            end
            return u
        end
        """,
    )
    data = cast(dict[str, Any], run.result)
    mission, unit = data["missions"][0], data["units"][0]
    points = [[10, 21], [10, 20], [11, 20], [11, 21]][:point_count]
    assert mission["mission_class"] == kind
    if kind == "support":
        assert mission["area"] is None and mission["track"] == points
        assert unit["in_area"] is None
    else:
        assert mission["area"] == points and "track" not in mission
        assert unit["in_area"] is True


def test_multi_mission_observation_reuses_one_list_without_changing_the_rows() -> None:
    ids = ["MISSION-BLUE-0", "MISSION-BLUE-1", "MISSION-BLUE-2"]
    run = _run_lua("observation.get", {"mission_guids": ids})
    result = cast(dict[str, Any], run.result)
    assert len(run.api_calls["get_missions"]) == 1 and not run.api_calls["get_mission"]
    assert [row["guid"] for row in result["missions"]] == ids
    for row in result["missions"]:
        single = _run_lua("observation.get", {"mission_guids": [row["guid"]]})
        assert not single.api_calls["get_missions"] and len(single.api_calls["get_mission"]) == 1
        assert row == cast(dict[str, Any], single.result)["missions"][0]
    assert result["missions"][0]["flight_size"] == 4
    assert result["missions"][1]["minimum_aircraft_required"] == 2
    assert result["missions"][1]["on_station"] == 1
    assert len(run.api_calls["get_unit"]) == 1


def test_incomplete_support_track_does_not_link_across_a_missing_point() -> None:
    run = _run_lua(
        "observation.get",
        {"mission_guids": ["MISSION-EXTRA"]},
        extra_mission_class="support",
        fixture_script="""
        local m = ScenEdit_GetMission("SIDE-BLUE", "MISSION-EXTRA")
        m.supportmission.Zone = {"RP-1", "MISSING", "RP-2"}
        """,
    )
    data = cast(dict[str, Any], run.result)
    assert data["missions"][0].get("track") is None
    assert data["missions"][0]["area"] is None


def test_multi_mission_observation_falls_back_only_for_thin_or_missing_wrappers() -> None:
    run = _run_lua(
        "observation.get",
        {"mission_guids": ["MISSION-BLUE-1", "MISSION-BLUE-0", "MISSING"]},
        fixture_script="""
        local list = ScenEdit_GetMissions
        ScenEdit_GetMissions = function(side)
            local all = list(side)
            return {{guid=all[1].guid}, all[2]}
        end
        """,
    )
    result = cast(dict[str, Any], run.result)
    assert [row["guid"] for row in result["missions"]] == ["MISSION-BLUE-1", "MISSION-BLUE-0"]
    assert result["missions"][0]["assigned_unit_guids"] == ["UNIT-BLUE-1"]
    assert result["missing_mission_guids"] == ["MISSING"] and "missions" in result["unavailable"]
    assert len(run.api_calls["get_mission"]) == 2


def test_mission_snapshot_exceeds_detail_page_and_reuses_members_across_missions() -> None:
    run = _run_lua(
        "observation.get",
        {"mission_guids": ["MISSION-BLUE-1", "MISSION-BLUE-2"], "summary_only": True},
        large_unit_count=64,
        fixture_script="""
        local a = ScenEdit_GetMission("SIDE-BLUE","MISSION-BLUE-1")
        local b = ScenEdit_GetMission("SIDE-BLUE","MISSION-BLUE-2")
        a.unitlist, b.unitlist, a.Phase = {}, {}, 10
        for i=0,63 do
            local id = string.format("UNIT-BLUE-%04d",i)
            table.insert(a.unitlist,id)
            if i < 12 then table.insert(b.unitlist,id) end
        end
        """,
    )
    data = cast(dict[str, Any], run.result)
    assert len(run.api_calls["get_unit"]) == 64
    assert not data["units"] and not data["truncated"]
    assert data["unit_count"] == 64
    a, b = data["missions"]
    assert a["summary"]["observed"] == 64 and a["summary"]["phase"] == "completed"
    assert b["summary"]["observed"] == 12
    assert not a.get("assigned_unit_guids")


def test_mission_snapshot_groups_fuel_bands_damage_and_real_area_membership() -> None:
    run = _run_lua(
        "observation.get",
        {"mission_guids": ["MISSION-BLUE-1"], "summary_only": True},
        large_unit_count=5,
        fixture_script="""
        local blue = VP_GetSides()[2]
        blue.rps = {
            {guid="A",name="A",latitude=10,longitude=20},
            {guid="B",name="B",latitude=11,longitude=20},
            {guid="C",name="C",latitude=11,longitude=21}
        }
        local m = ScenEdit_GetMission("SIDE-BLUE","MISSION-BLUE-1")
        m.patrolmission.PatrolZone = {"A","B","C"}
        m.unitlist = {}
        for i=0,4 do table.insert(m.unitlist,string.format("UNIT-BLUE-%04d",i)) end
        local get = ScenEdit_GetUnit
        ScenEdit_GetUnit = function(selector)
            local u = get(selector)
            local n = tonumber(u.guid:sub(-1))
            u.type = n == 0 and "Group" or "Aircraft"
            u.group = n == 1 and {guid=m.unitlist[1]} or nil
            u.damage = {DP_PERCENT_NOW=n == 1 and 9 or 0}
            u.isOperating = n <= 2
            u.unitstate = n == 1 and "Engaged" or "RTB"
            u.condition = n == 3 and "Readying" or "Other"
            u.readytime_v = n == 3 and 12 or 0
            u.fuelstate, u.weaponstate = "None", n == 1 and "Winchester" or "None"
            u.fuels = {{current=n*25,max=100,type="Jet"}}
            if n == 1 then table.insert(u.fuels,{current=0,max=50,type="Jet"}) end
            if n == 2 then table.insert(u.fuels,{current=10,max=20,type="Other"}) end
            if n == 4 then u.fuels[1].current=25 end
            function u:inArea(area) return #area == 3 and n == 1 end
            return u
        end
        """,
    )
    data = cast(dict[str, Any], run.result)
    assert data["summary_groups"] == 1 and data["unit_count"] == 5
    stats = data["missions"][0]["summary"]
    assert stats["complete"] and stats["observed"] == 4 and stats["groups"] == 1
    assert stats["operating"] == 2 and stats["operating_in_area"] == 1
    assert stats["readying"] == stats["ready_timer_positive"] == 1
    assert stats["returning"] == stats["damaged"] == 1
    assert stats["fuel_percent"] == {
        "below_25": 1,
        "from_25_to_50": 1,
        "at_least_50": 1,
        "unknown": 1,
    }
    assert stats["weapon_states"] == {"None": 3, "Winchester": 1}
    assert stats["attention"] == [
        {"unit_guid": "UNIT-BLUE-0001", "reasons": ["damaged", "low_fuel", "weapon_state"]},
        {"unit_guid": "UNIT-BLUE-0002", "reasons": ["rtb"]},
    ]


def test_mission_snapshot_distinguishes_incomplete_roster_from_empty() -> None:
    run = _run_lua(
        "observation.get",
        {"summary_only": True},
        fixture_script="""
        local a = ScenEdit_GetMission("SIDE-BLUE","MISSION-BLUE-1")
        local b = ScenEdit_GetMission("SIDE-BLUE","MISSION-BLUE-2")
        local c = ScenEdit_GetMission("SIDE-BLUE","MISSION-BLUE-0")
        a.unitlist, b.unitlist, c.unitlist = {"UNIT-RED-1"}, {}, {{}}
        """,
    )
    data = cast(dict[str, Any], run.result)
    assert not run.api_calls["get_unit"] and len(run.api_calls["get_missions"]) == 1
    assert "assignments" in data["unavailable"]
    malformed, foreign, empty = [m["summary"] for m in data["missions"]]
    assert not foreign["complete"] and not malformed["complete"]
    assert empty["complete"] and empty["observed"] == 0
    assert not foreign["attention"]


def test_mission_snapshot_marks_oversize_roster_and_bounds_attention() -> None:
    run = _run_lua(
        "observation.get",
        {"mission_guids": ["MISSION-BLUE-1"], "summary_only": True},
        large_unit_count=513,
        fixture_script="""
        local m = ScenEdit_GetMission("SIDE-BLUE","MISSION-BLUE-1")
        m.unitlist = {}
        for i=0,512 do table.insert(m.unitlist,string.format("UNIT-BLUE-%04d",i)) end
        local get = ScenEdit_GetUnit
        ScenEdit_GetUnit = function(s)
            local u = get(s)
            u.damage = {DP_PERCENT_NOW=1}
            return u
        end
        """,
    )
    data = cast(dict[str, Any], run.result)
    stats = data["missions"][0]["summary"]
    assert len(run.api_calls["get_unit"]) == stats["observed"] == 512
    assert not stats["complete"] and stats["operating_in_area"] is None
    assert data["truncated"] == ["members"] and "assignments" in data["unavailable"]
    assert len(stats["attention"]) == 8 and stats["attention_omitted"] == 505


def test_observation_baseline_does_not_scan_unit_wrappers() -> None:
    run = _run_lua("observation.get", {}, large_unit_count=425)
    result = cast(dict[str, Any], run.result)
    assert result["missions"] and result["contacts"] and not result["units"]
    assert not run.api_calls.get("get_unit")

    selected = [f"UNIT-BLUE-{n:04d}" for n in range(32)]
    focused = _run_lua("observation.get", {"unit_guids": selected}, large_unit_count=425)
    sample = cast(dict[str, Any], focused.result)
    assert not sample["truncated"] and len(focused.api_calls["get_unit"]) == 32
    assert [u["guid"] for u in sample["units"]] == selected
    assert all("status" not in u for u in sample["units"])


def test_observation_status_reuses_own_wrappers_and_spare_page_budget() -> None:
    selected = [f"UNIT-BLUE-{n:04d}" for n in range(32)]
    run = _run_lua(
        "observation.get",
        {"unit_guids": selected, "include_unit_status": True},
        large_unit_count=425,
        fixture_script="""
        local get = ScenEdit_GetUnit
        ScenEdit_GetUnit = function(selector)
            local u = get(selector)
            local tank = {type=2001,name="AviationFuel",current=400,max=800}
            u.fuels = {tank,tank,tank}
            return u
        end
        """,
    )
    sample = cast(dict[str, Any], run.result)
    assert len(run.api_calls["get_unit"]) == 32
    assert not sample["truncated"] and not sample["unavailable"]
    assert [row["guid"] for row in sample["units"]] == selected
    assert all(len(row["status"]["readiness"]["fuels"]) == 3 for row in sample["units"])

    missing = _run_lua(
        "observation.get",
        {"unit_guids": ["UNIT-RED-1", "UNKNOWN"], "include_unit_status": True},
    )
    result = cast(dict[str, Any], missing.result)
    assert result["missing_unit_guids"] == ["UNIT-RED-1", "UNKNOWN"]
    assert result["units"] == [] and not missing.api_calls.get("get_unit")


@pytest.mark.parametrize("include_status", [False, True])
def test_explicit_unit_precedes_sorted_mission_members_even_on_short_pages(
    include_status: bool,
) -> None:
    # Focus -1 even though -0 sorts first. Overlap with the mission must not add a lookup.
    run = _run_lua(
        "observation.get",
        {
            "mission_guids": ["MISSION-BLUE-1", "MISSION-BLUE-0"],
            "unit_guids": ["UNIT-BLUE-1"],
            "unit_limit": 1,
            "include_unit_status": include_status,
        },
        fixture_script="""
        local list = ScenEdit_GetMissions
        ScenEdit_GetMissions = function(side)
            local all = list(side)
            for _, mission in ipairs(all) do
                if mission.guid == "MISSION-BLUE-0" then mission.unitlist = {"UNIT-BLUE-0"} end
            end
            return all
        end
        """,
    )
    sample = cast(dict[str, Any], run.result)
    assert sample["unit_count"] == 2 and sample["next_unit_offset"] == 1
    assert sample["truncated"] == ["units"]
    assert [u["guid"] for u in sample["units"]] == ["UNIT-BLUE-1"]
    assert len(run.api_calls["get_unit"]) == 1


def test_oversized_fuel_rows_do_not_silently_drop_units() -> None:
    fixture = """
    local get = ScenEdit_GetUnit
    ScenEdit_GetUnit = function(selector)
        local u = get(selector)
        u.fuels = {{type=1,name=string.rep("X",3000),current=1,max=2}}
        return u
    end
    """
    ids = [f"UNIT-BLUE-{n:04d}" for n in range(20)]
    delta = _run_lua(
        "observation.get",
        {"unit_guids": ids, "include_unit_status": True},
        large_unit_count=20,
        fixture_script=fixture,
    )
    sample = cast(dict[str, Any], delta.result)
    assert sample["truncated"] == ["units"]
    assert 0 < sample["next_unit_offset"] == len(sample["units"]) < len(ids)
    assert sample["missing_unit_guids"] == []
    batch = _run_lua(
        "unit.operational_status.batch",
        {"unit_guids": ids, "include_readiness": True},
        large_unit_count=20,
        fixture_script=fixture,
        expect_ok=False,
    )
    assert "request fewer units" in json.dumps(batch.result)


def test_situation_uses_one_player_and_bounded_lists() -> None:
    run = _run_lua("situation.get", {"page_size": 1})
    result = cast(dict[str, Any], run.result)
    assert result["player"]["guid"] == result["scenario"]["player_side_guid"] == "SIDE-BLUE"
    assert result["scenario"]["current_time_seconds"] == 1_768_478_400
    assert result["units"] and len(result["units"]) == 1
    assert result["unavailable"] == []
    assert "units" in result["truncated"]


def test_ensure_installs_and_verifies_one_inactive_event_before_enabling_it() -> None:
    run = _run_lua("end_capture.ensure", {})
    result = cast(dict[str, Any], run.result)
    assert result["status"] == "created" and result["verified"]
    assert len(run.api_calls["set_event"]) == 2
    assert len(run.api_calls["set_event_action"]) == 1
    assert len(run.api_calls["set_event_trigger"]) == 1


_NESTED_END = """
local e={guid="evt-A", description="Manual", isActive=true, IsRepeatable="False",
    Probability="100", conditions={}, triggers={{ScenEnded={ID="t-A", Description="Stop"}}},
    actions={{type="LuaScript", LuaScript={ID="a-A",Description="Capture",
        ScriptText=[[ return ScenEdit_RunScript("CMOAgentBridge/on_scenario_ended.lua"); ]]}}}}
local events={e}
function ScenEdit_GetEvents(mode) assert(mode==0); return events end
"""


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ("", "existing"),
        ("e.isActive=false", "conflict"),
        ("e.conditions={{}}", "conflict"),
        ("events[2]=e", "conflict"),
        ("e.Probability=99", "conflict"),
        (
            "e.actions[1].LuaScript.ScriptText='print(1)'; e.description='CAB End Capture'",
            "conflict",
        ),
        ("events=nil", "unavailable"),
    ],
)
def test_end_hook_recognizes_retail_nested_components_without_writes(
    change: str, expected: str
) -> None:
    run = _run_lua("end_capture.ensure", {}, fixture_script=_NESTED_END + change)
    result = cast(dict[str, Any], run.result)
    assert result["status"] == expected
    assert result["verified"] == (expected == "existing")
    assert not run.api_calls["set_event"]


@pytest.mark.parametrize(
    ("function", "selector"),
    [
        ("ScenEdit_SetTrigger", "t-A"),
        ("ScenEdit_SetAction", "a-A"),
        ("ScenEdit_SetAction", "Capture"),
    ],
)
def test_manual_end_hook_is_managed_by_nested_id_or_description(
    function: str, selector: str
) -> None:
    run = _run_lua(
        "lua.call",
        {
            "function": function,
            "arguments": {
                "mode": "remove",
                "component_id_or_name": selector,
                "parameters_json": "{}",
            },
        },
        fixture_script=_NESTED_END,
        expect_ok=False,
    )
    error = cast(dict[str, Any], run.result)
    assert "bridge-managed" in error["details"]["reason"]
    assert error["mutation_not_started"]["execute_started"] is False


_PLANNER = """
local a={guid="A",name="First",MissionStartTrigger_MissionCompleted={}}
local b={guid="B",name="Next",MissionStartTrigger_MissionCompleted={"A"}}
local all={A=a,B=b}
function ScenEdit_GetMission(side,id) return all[id] end
function ScenEdit_GetMissions(side) return {a,b} end
"""


def test_planner_records_typed_clock_dependencies_and_queue_order() -> None:
    script = (
        _PLANNER
        + """
    local unit={guid="U",side="Blue",AllowMultiMission=false}
    function ScenEdit_GetUnit(selector) return unit end
    """
    )
    changed = _run_lua(
        "mission.planner.set",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "B",
            "after_mission_guids": ["A"],
            "start_offset_seconds": -120,
            "start_time_enabled": False,
            "prerequisites_operator": "and",
            "prerequisites_enabled": True,
            "complete_after_seconds": 90,
            "phase": "on_hold",
        },
        fixture_script=script,
    )
    result = cast(dict[str, Any], changed.result)
    assert result["verified"] and result["mission"]["start_offset_seconds"] == -120
    assert result["mission"]["start_time_enabled"] is False
    for queue in (["B", "A"], []):
        queued = _run_lua(
            "unit.mission_queue.set",
            {"unit_guid": "U", "mission_guids": queue},
            fixture_script=script,
        )
        item = cast(dict[str, Any], queued.result)
        assert item["verified"] and item["unit"]["mission_guids"] == queue


@pytest.mark.parametrize(("parent", "message"), [("B", "Circular"), ("Z", "Mission not found")])
def test_planner_checks_dependencies_before_applying_any_change(parent: str, message: str) -> None:
    run = _run_lua(
        "mission.planner.set",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "A",
            "priority_weight": 4,
            "after_mission_guids": [parent],
        },
        fixture_script=_PLANNER,
        expect_ok=False,
    )
    error = cast(dict[str, Any], run.result)
    assert message in error["details"]["reason"]
    assert not error["mutation_not_started"]["execute_started"]


_FLIGHT = (
    _PLANNER
    + """
local f={guid="F",course={
    {guid="P", Description="1",TypeOf="TakeOff"},
    {guid="Q", description="2",TypeOf="HoldStart"},
    {guid="R", description="3",TypeOf="HoldEnd"}
}}
a.flightlist={f}
function f:insertWaypoint(i,point)
    assert(i==2)
    point.guid="NEW"
    table.insert(self.course,i,point)
end
function f:deleteWaypoint(i) assert(i==2); table.remove(self.course,i) end
function f:refreshWaypoints() return true end
"""
)


@pytest.mark.parametrize(("action", "count"), [("insert_before", 4), ("delete", 2), ("refresh", 3)])
def test_waypoint_edit_uses_the_numbered_position_on_a_contiguous_route(
    action: str, count: int
) -> None:
    args: dict[str, object] = dict(
        side_guid="SIDE-BLUE", mission_guid="A", flight_guid="F", action=action
    )
    if action != "refresh":
        args.update(index=2, waypoint_guid="Q")
    if action == "insert_before":
        args.update(latitude=2.2, longitude=1.3, name="Waypoint")
    run = _run_lua("mission.flight_waypoint.edit", args, fixture_script=_FLIGHT)
    result = cast(dict[str, Any], run.result)
    assert result["previous_count"] == 3 and result["current_count"] == count
    assert result["verified"] == (action != "refresh")
    assert result["status"] == ("accepted" if action == "refresh" else "verified")


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("error('stop here')", "stop here"),
        ("return 'cannot insert here'", "cannot insert here"),
        ("return false", "returned false"),
        ("return nil", "count unchanged"),
        ("self.course=nil", "readback unavailable"),
        ("table.insert(self.course, point)", "did not match"),
    ],
)
def test_waypoint_edit_reports_why_the_change_could_not_be_verified(
    body: str, expected: str
) -> None:
    run = _run_lua(
        "mission.flight_waypoint.edit",
        dict(
            side_guid="SIDE-BLUE",
            mission_guid="A",
            flight_guid="F",
            action="insert_before",
            index=2,
            waypoint_guid="Q",
            latitude=2.2,
            longitude=1.3,
        ),
        fixture_script=_FLIGHT + f"\nfunction f:insertWaypoint(i,point) {body} end",
    )
    result = cast(dict[str, Any], run.result)
    assert not result["verified"] and result["status"] == "unverified"
    assert expected in result["detail"] and "Relist" in result["detail"]


@pytest.mark.parametrize("action", ["insert_before", "delete"])
@pytest.mark.parametrize("markers", [1, 2])
def test_waypoint_edit_skips_unnumbered_rows_but_verifies_the_whole_route(
    action: str, markers: int
) -> None:
    script = (
        _FLIGHT
        + f"""
    for i=1,{markers} do
        table.insert(f.course, 2, {{guid="M"..i, description="-",TypeOf="WeaponTarget"}})
    end
    function f:insertWaypoint(i,point)
        assert(i==2)
        point.guid="NEW"
        table.insert(self.course,i+{markers},point)
    end
    function f:deleteWaypoint(i)
        assert(i==2)
        table.remove(self.course,i+{markers})
    end
    """
    )
    args: dict[str, object] = dict(
        side_guid="SIDE-BLUE",
        mission_guid="A",
        flight_guid="F",
        action=action,
        index=2 + markers,
        waypoint_guid="Q",
    )
    if action == "insert_before":
        args.update(latitude=2.2, longitude=1.3)
    run = _run_lua("mission.flight_waypoint.edit", args, fixture_script=script)
    assert cast(dict[str, Any], run.result)["verified"] is True


@pytest.mark.parametrize("number", ["'-'", "nil", "'3'", "'1'", "'custom'"])
def test_waypoint_edit_rejects_unnumbered_or_ambiguous_targets_before_execution(
    number: str,
) -> None:
    run = _run_lua(
        "mission.flight_waypoint.edit",
        dict(
            side_guid="SIDE-BLUE",
            mission_guid="A",
            flight_guid="F",
            action="delete",
            index=2,
            waypoint_guid="Q",
        ),
        fixture_script=_FLIGHT + f"\nf.course[2].description={number}",
        expect_ok=False,
    )
    error = cast(dict[str, Any], run.result)
    assert "number" in error["details"]["reason"]
    assert not error["mutation_not_started"]["execute_started"]


@pytest.mark.parametrize("action", ["insert_before", "delete"])
@pytest.mark.parametrize(
    ("earlier", "target", "expected"),
    [
        ('"TerminalPoint"', '"HoldStart"', 26),
        ("2", '"ManualPlottedCourseWaypoint"', 0),
        ('"TakeOff"', '"HoldStart"', 2),  # later type 2 must not hide position 2
        ('"TerminalPoint"', '"PatrolStation"', None),  # type 1 matches row one
        ('"TerminalPoint"', '"TerminalPoint"', None),
        ('"unknown"', '"HoldStart"', None),
    ],
)
def test_waypoint_edit_resolves_only_selectors_that_reach_the_requested_guid(
    action: str, earlier: str, target: str, expected: int | None
) -> None:
    script = (
        _FLIGHT
        + f"""
        f.course[1].TypeOf={earlier}
        f.course[2].TypeOf={target}
        f.course[3].TypeOf="TerminalPoint"
        function f:insertWaypoint(i,point)
            assert(i=={expected if expected is not None else -1})
            point.guid="NEW"
            table.insert(self.course,2,point)
        end
        function f:deleteWaypoint(i)
            assert(i=={expected if expected is not None else -1})
            table.remove(self.course,2)
        end
        """
    )
    args: dict[str, object] = {
        "side_guid": "SIDE-BLUE",
        "mission_guid": "A",
        "flight_guid": "F",
        "action": action,
        "index": 2,
        "waypoint_guid": "Q",
    }
    if action == "insert_before":
        args.update(latitude=1.25, longitude=2.4)
    run = _run_lua(
        "mission.flight_waypoint.edit", args, fixture_script=script, expect_ok=expected is not None
    )
    result = cast(dict[str, Any], run.result)
    if expected is None:
        assert not result["mutation_not_started"]["execute_started"]
    else:
        assert result["verified"] is True


def test_waypoint_index_cannot_delete_a_different_point_after_a_refresh() -> None:
    run = _run_lua(
        "mission.flight_waypoint.edit",
        dict(
            side_guid="SIDE-BLUE",
            mission_guid="A",
            flight_guid="F",
            action="delete",
            index=2,
            waypoint_guid="P",
        ),
        fixture_script=_FLIGHT,
        expect_ok=False,
    )
    error = cast(dict[str, Any], run.result)
    assert "identity changed" in error["details"]["reason"]
    assert not error["mutation_not_started"]["execute_started"]


_RETAIL_STATION = """
local u={guid="U",group={guid="G"}}
function ScenEdit_GetUnit(args) return u end
function ScenEdit_GetFormation(args)
    assert(args.guid=="G")
    return {lead="L", spacing_unit=0, spacing=0,
        {bearing=90,type="Rotating",distance=6,guid="U",sprint="False"}}
end
setmetatable(u,{__newindex=function(t,k,v)
    if k=="formation" then
        v.bearing=BEARING;v.distance=2.995894
    end
    rawset(t,k,v)
end})
"""


@pytest.mark.parametrize(
    ("requested", "actual", "verified"),
    [
        (105, 105.095771, True),
        (105, 106, False),
        (360, 0.02, True),
        (0, 359.98, True),
        (315, -44.80905, True),
    ],
)
def test_station_readback_compares_wrapped_bearings_and_geographic_roundoff(
    requested: int,
    actual: float,
    verified: bool,
) -> None:
    run = _run_lua(
        "formation.set",
        dict(
            unit_guid="U",
            bearing_type="fixed",
            bearing_deg=requested,
            distance_nm=3,
            sprint_drift=False,
        ),
        fixture_script=_RETAIL_STATION.replace("BEARING", str(actual)),
    )
    result = cast(dict[str, Any], run.result)
    assert result["verified"] is verified
    assert result["unit"]["formation"]["bearing_deg"] == pytest.approx(actual % 360)


def test_formation_rejects_lead_and_exposes_only_actual_stations() -> None:
    script = _RETAIL_STATION.replace("BEARING", "90").replace('lead="L"', 'lead="U"')
    state = _run_lua("formation.get", dict(unit_guid="G"), fixture_script=script)
    result = cast(dict[str, Any], state.result)
    assert result["lead_guid"] == "U" and len(result["members"]) == 1
    assert result["members"][0]["sprint_drift"] is False
    run = _run_lua(
        "formation.set",
        dict(unit_guid="U", bearing_type="fixed", bearing_deg=90, distance_nm=3),
        fixture_script=script,
        expect_ok=False,
    )
    assert "leader" in str(run.result)


@pytest.mark.parametrize(
    ("mode", "move", "verified"),
    [("assign_base", False, True), ("move_to_host", False, False), ("move_to_host", True, True)],
)
def test_assign_base_is_not_proof_of_physical_hosting(
    mode: str, move: bool, verified: bool
) -> None:
    script = """
    local units={U={guid="U",side="Blue"}, B={guid="B",side="Blue",hostedUnits={}}}
    function ScenEdit_GetUnit(args) return units[args.guid] end
    function ScenEdit_HostUnitToParent(args)
        assert(args.HostedUnitNameOrID=="U")
        units.U.base={guid=args.SelectedBaseNameOrID or args.SelectedHostNameOrID}
        if MOVE and args.SelectedHostNameOrID=="B" then units.B.hostedUnits={{guid="U"}} end
        return true
    end
    """
    run = _run_lua(
        "unit.host",
        dict(unit_guid="U", parent_guid="B", mode=mode),
        fixture_script=script.replace("MOVE", "true" if move else "false"),
    )
    assert cast(dict[str, Any], run.result)["verified"] is verified


def test_lua_scenario_get_round_trip_maps_scenario_wrapper() -> None:
    run = _run_lua("scenario.get", {})
    result = cast(dict[str, JsonValue], run.result)

    assert result["guid"] == str(LINEAGE_ID)
    assert result["title"] == "最小桥接测试"
    assert result["database"] == "DB3000"
    assert result["file_name_path"] == "C:\\CMO\\Scenarios"
    assert result["current_time_seconds"] == 1_768_478_400.0
    assert result["start_time_seconds"] == 1_768_471_200.0
    assert result["duration_seconds"] == 7_200.0
    assert result["setting"] == "Test"
    assert result["player_side_guid"] == "SIDE-BLUE"


@pytest.mark.parametrize("player_side", [None, ""])
def test_lua_scenario_get_missing_player_side_maps_null(player_side: object) -> None:
    run = _run_lua("scenario.get", {}, player_side=player_side)
    result = cast(dict[str, JsonValue], run.result)

    assert result["player_side_guid"] is None


@pytest.mark.parametrize(
    ("arguments", "expected_items", "next_cursor"),
    [
        ({"page_size": 100}, 2, None),
        ({"page_size": 1, "fields": ["guid", "name"]}, 1, "1"),
    ],
)
def test_lua_side_list_round_trip_supports_projection_and_paging(
    arguments: dict[str, object],
    expected_items: int,
    next_cursor: str | None,
) -> None:
    run = _run_lua("side.list", arguments)
    result = cast(dict[str, JsonValue], run.result)
    items = cast(list[dict[str, JsonValue]], result["items"])

    assert len(items) == expected_items
    assert result["next_cursor"] == next_cursor
    if "fields" in arguments:
        assert set(items[0]) == {"guid", "name"}


def test_lua_side_losses_get_normalizes_native_and_custom_entries() -> None:
    run = _run_lua("side.losses.get", {"side_guid": "SIDE-BLUE"})

    assert run.result == {
        "side_guid": "SIDE-BLUE",
        "side_name": "Blue",
        "losses": [
            {
                "type": "Aircraft",
                "dbid": 101,
                "name": "Test Fighter",
                "count": 2,
                "is_custom": False,
            },
            {
                "type": "Custom",
                "dbid": 0,
                "name": "Personnel casualties",
                "count": 25,
                "is_custom": True,
            },
        ],
        "expenditures": [
            {
                "type": "Weapon",
                "dbid": 301,
                "name": "Test AAM",
                "count": 6,
                "is_custom": False,
            }
        ],
    }


def test_lua_side_losses_get_returns_empty_collections_when_none_are_reported() -> None:
    run = _run_lua("side.losses.get", {"side_name": "Red"})

    assert run.result == {
        "side_guid": "SIDE-RED",
        "side_name": "Red",
        "losses": [],
        "expenditures": [],
    }


@pytest.mark.parametrize(
    ("mode", "reason"),
    [
        ("property_error", "side losses could not be read"),
        ("enumeration_error", "side losses could not be enumerated"),
        ("invalid_count", "side losses entry has an invalid count"),
        ("oversize", "side losses result exceeds the safe response budget"),
    ],
)
def test_lua_side_losses_get_fails_closed_on_untrustworthy_results(
    mode: str,
    reason: str,
) -> None:
    run = _run_lua(
        "side.losses.get",
        {"side_guid": "SIDE-BLUE"},
        side_losses_mode=mode,
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    assert error["code"] == "CMO_LUA_ERROR"
    assert reason in str(cast(dict[str, JsonValue], error["details"])["reason"])


@pytest.mark.parametrize(
    ("arguments", "expected_guid", "expected_next_cursor", "projected"),
    [
        (
            {
                "side_guid": "SIDE-BLUE",
                "page_size": 1,
                "fields": ["guid", "name", "type"],
            },
            "UNIT-BLUE-0",
            "1",
            True,
        ),
        (
            {
                "side_name": "Blue",
                "unit_type": "Aircraft",
                "name_contains": "Alpha",
            },
            "UNIT-BLUE-1",
            None,
            False,
        ),
    ],
)
def test_lua_unit_list_round_trip_filters_projects_and_pages(
    arguments: dict[str, object],
    expected_guid: str,
    expected_next_cursor: str | None,
    projected: bool,
) -> None:
    run = _run_lua("unit.list", arguments)
    result = cast(dict[str, JsonValue], run.result)
    items = cast(list[dict[str, JsonValue]], result["items"])

    assert [item["guid"] for item in items] == [expected_guid]
    assert result["next_cursor"] == expected_next_cursor
    if projected:
        assert set(items[0]) == {"guid", "name", "type"}
    else:
        assert items[0]["dbid"] == 101
        assert items[0]["class_name"] == "Test Fighter"
        assert items[0]["mission_guid"] == "MISSION-BLUE-1"
        assert items[0]["mission_name"] == "Blue CAP"
        assert items[0]["loadout_dbid"] == 501


def test_lua_unit_list_bounds_large_fixture_hydration_and_traverses_filtered_pages() -> None:
    first = _run_lua(
        "unit.list",
        {"side_guid": "SIDE-BLUE", "page_size": 500},
        large_unit_count=425,
    )
    first_result = cast(dict[str, JsonValue], first.result)
    first_items = cast(list[dict[str, JsonValue]], first_result["items"])
    assert [item["guid"] for item in first_items] == [
        f"UNIT-BLUE-{index:04d}" for index in range(20)
    ]
    assert first_result["next_cursor"] == "20"
    assert len(first.api_calls["get_unit"]) == 20

    cursor: str | None = None
    all_guids: list[str] = []
    calls_per_page: list[int] = []
    for _ in range(22):
        arguments: dict[str, object] = {"side_name": "Blue", "page_size": 500}
        if cursor is not None:
            arguments["cursor"] = cursor
        run = _run_lua(
            "unit.list",
            arguments,
            large_unit_count=425,
        )
        result = cast(dict[str, JsonValue], run.result)
        items = cast(list[dict[str, JsonValue]], result["items"])
        all_guids.extend(cast(str, item["guid"]) for item in items)
        calls_per_page.append(len(run.api_calls["get_unit"]))
        cursor = cast(str | None, result["next_cursor"])
        if cursor is None:
            break
    else:
        pytest.fail("large unit.list traversal did not terminate")

    assert all_guids == [f"UNIT-BLUE-{index:04d}" for index in range(425)]
    assert len(all_guids) == len(set(all_guids))
    assert calls_per_page == [20] * 21 + [5]
    assert sum(calls_per_page) == 425

    filtered = _run_lua(
        "unit.list",
        {
            "side_name": "Blue",
            "page_size": 500,
            "unit_type": "aIrCrAfT",
            "name_contains": "tArGeT",
        },
        large_unit_count=425,
    )
    filtered_result = cast(dict[str, JsonValue], filtered.result)
    filtered_items = cast(list[dict[str, JsonValue]], filtered_result["items"])
    assert [item["guid"] for item in filtered_items] == [
        "UNIT-BLUE-0000",
        "UNIT-BLUE-0120",
        "UNIT-BLUE-0240",
        "UNIT-BLUE-0360",
    ]
    assert filtered_result["next_cursor"] is None
    assert len(filtered.api_calls["get_unit"]) == 4


def test_lua_unit_catalog_returns_large_side_in_one_lightweight_page() -> None:
    run = _run_lua(
        "unit.catalog",
        {"side_guid": "SIDE-BLUE", "page_size": 500},
        large_unit_count=425,
    )
    result = cast(dict[str, JsonValue], run.result)
    items = cast(list[dict[str, JsonValue]], result["items"])

    assert result["side_guid"] == "SIDE-BLUE"
    assert result["side_name"] == "Blue"
    assert result["total_count"] == 425
    assert result["next_cursor"] is None
    assert len(items) == 425
    assert items[0] == {
        "guid": "UNIT-BLUE-0000",
        "name": "Target 0000",
        "type": "Aircraft",
    }
    assert items[-1]["guid"] == "UNIT-BLUE-0424"
    assert len(run.api_calls["get_unit"]) == 425


def test_lua_unit_catalog_applies_name_and_type_filters_before_hydration() -> None:
    run = _run_lua(
        "unit.catalog",
        {
            "side_name": "Blue",
            "page_size": 500,
            "unit_type": "aIrCrAfT",
            "name_contains": "aLpHa",
        },
    )
    result = cast(dict[str, JsonValue], run.result)
    items = cast(list[dict[str, JsonValue]], result["items"])

    assert result["total_count"] == 1
    assert result["next_cursor"] is None
    assert items == [
        {
            "guid": "UNIT-BLUE-1",
            "name": "Alpha One",
            "type": "Aircraft",
        }
    ]
    assert run.api_calls["get_unit"] == ({"guid": "UNIT-BLUE-1"},)


def test_lua_unit_catalog_uses_opaque_keyset_cursor_and_encoded_budget() -> None:
    first = _run_lua(
        "unit.catalog",
        {"side_name": "Blue", "page_size": 500},
        large_unit_count=30,
        large_unit_name_chars=3_000,
    )
    first_result = cast(dict[str, JsonValue], first.result)
    first_items = cast(list[dict[str, JsonValue]], first_result["items"])
    cursor = cast(str, first_result["next_cursor"])

    assert 0 < len(first_items) < 30
    assert cursor.startswith("uc1.")
    assert (
        len(json.dumps(first_result, ensure_ascii=False, separators=(",", ":")).encode()) < 50_000
    )

    all_guids = [cast(str, item["guid"]) for item in first_items]
    next_cursor: str | None = cursor
    while next_cursor is not None:
        page = _run_lua(
            "unit.catalog",
            {
                "side_name": "Blue",
                "page_size": 500,
                "cursor": next_cursor,
            },
            large_unit_count=30,
            large_unit_name_chars=3_000,
        )
        page_result = cast(dict[str, JsonValue], page.result)
        page_items = cast(list[dict[str, JsonValue]], page_result["items"])
        all_guids.extend(cast(str, item["guid"]) for item in page_items)
        next_cursor = cast(str | None, page_result["next_cursor"])

    assert all_guids == [f"UNIT-BLUE-{index:04d}" for index in range(30)]

    mismatch = _run_lua(
        "unit.catalog",
        {
            "side_name": "Blue",
            "page_size": 500,
            "cursor": cursor,
            "unit_type": "Aircraft",
        },
        large_unit_count=30,
        large_unit_name_chars=3_000,
        expect_ok=False,
    )
    error = cast(dict[str, JsonValue], mismatch.result)
    details = cast(dict[str, JsonValue], error["details"])
    assert "cursor does not match this query" in cast(str, details["reason"])


def test_lua_unit_overview_pages_native_text_with_bound_guid_cursor() -> None:
    first = _run_lua(
        "unit.overview",
        {"side_guid": "SIDE-BLUE", "page_size": 2},
    )
    first_result = cast(dict[str, JsonValue], first.result)
    first_text = cast(str, first_result["text"])
    cursor = cast(str, first_result["next_cursor"])

    assert first_result["item_count"] == 2
    assert first_text.count("--- CMO UNIT BEGIN ---") == 2
    assert "GUID: UNIT-BLUE-0" in first_text
    assert "GUID: UNIT-BLUE-1" in first_text
    assert cursor.startswith("uc1.")

    second = _run_lua(
        "unit.overview",
        {"side_guid": "SIDE-BLUE", "page_size": 2, "cursor": cursor},
    )
    second_result = cast(dict[str, JsonValue], second.result)
    assert second_result["item_count"] == 1
    assert "GUID: UNIT-BLUE-2" in cast(str, second_result["text"])
    assert second_result["next_cursor"] is None

    mismatch = _run_lua(
        "unit.overview",
        {
            "side_guid": "SIDE-BLUE",
            "page_size": 2,
            "cursor": cursor,
            "name_contains": "Alpha",
        },
        expect_ok=False,
    )
    error = cast(dict[str, JsonValue], mismatch.result)
    details = cast(dict[str, JsonValue], error["details"])
    assert "cursor does not match this query" in cast(str, details["reason"])


def test_lua_unit_overview_selects_guids_and_applies_name_and_type_filters() -> None:
    run = _run_lua(
        "unit.overview",
        {
            "side_name": "Blue",
            "unit_guids": ["UNIT-BLUE-2", "UNIT-BLUE-1", "UNIT-BLUE-0"],
            "unit_type": "aIrCrAfT",
            "name_contains": "aLpHa",
            "page_size": 50,
        },
    )
    result = cast(dict[str, JsonValue], run.result)
    text = cast(str, result["text"])

    assert result["item_count"] == 1
    assert result["next_cursor"] is None
    assert "GUID: UNIT-BLUE-1" in text
    assert "GUID: UNIT-BLUE-0" not in text
    assert "GUID: UNIT-BLUE-2" not in text
    assert run.api_calls["get_unit"] == ({"guid": "UNIT-BLUE-1"},)


def test_lua_unit_overview_cursor_is_bound_to_selected_guids() -> None:
    selected = ["UNIT-BLUE-2", "UNIT-BLUE-1", "UNIT-BLUE-0"]
    first = _run_lua(
        "unit.overview",
        {
            "side_guid": "SIDE-BLUE",
            "unit_guids": selected,
            "page_size": 1,
        },
    )
    first_result = cast(dict[str, JsonValue], first.result)
    cursor = cast(str, first_result["next_cursor"])

    assert first_result["item_count"] == 1
    assert "GUID: UNIT-BLUE-0" in cast(str, first_result["text"])
    assert cursor.startswith("uc1.")

    second = _run_lua(
        "unit.overview",
        {
            "side_guid": "SIDE-BLUE",
            "unit_guids": list(reversed(selected)),
            "page_size": 1,
            "cursor": cursor,
        },
    )
    second_result = cast(dict[str, JsonValue], second.result)
    assert second_result["item_count"] == 1
    assert "GUID: UNIT-BLUE-1" in cast(str, second_result["text"])

    mismatch = _run_lua(
        "unit.overview",
        {
            "side_guid": "SIDE-BLUE",
            "unit_guids": selected[:-1],
            "page_size": 1,
            "cursor": cursor,
        },
        expect_ok=False,
    )
    error = cast(dict[str, JsonValue], mismatch.result)
    details = cast(dict[str, JsonValue], error["details"])
    assert "cursor does not match this query" in cast(str, details["reason"])


def test_lua_unit_overview_stops_before_encoded_payload_budget() -> None:
    run = _run_lua(
        "unit.overview",
        {"side_name": "Blue", "page_size": 50},
        large_unit_count=20,
        large_unit_name_chars=6_000,
    )
    result = cast(dict[str, JsonValue], run.result)

    assert 0 < cast(int, result["item_count"]) < 20
    assert isinstance(result["next_cursor"], str)
    assert len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()) < 50_000

    all_guids = [
        line.removeprefix("GUID: ")
        for line in cast(str, result["text"]).splitlines()
        if line.startswith("GUID: ")
    ]
    next_cursor = cast(str | None, result["next_cursor"])
    while next_cursor is not None:
        page = _run_lua(
            "unit.overview",
            {"side_name": "Blue", "page_size": 50, "cursor": next_cursor},
            large_unit_count=20,
            large_unit_name_chars=6_000,
        )
        page_result = cast(dict[str, JsonValue], page.result)
        all_guids.extend(
            line.removeprefix("GUID: ")
            for line in cast(str, page_result["text"]).splitlines()
            if line.startswith("GUID: ")
        )
        next_cursor = cast(str | None, page_result["next_cursor"])

    assert all_guids == [f"UNIT-BLUE-{index:04d}" for index in range(20)]


def test_lua_unit_operational_status_batch_returns_narrow_input_order() -> None:
    run = _run_lua(
        "unit.operational_status.batch",
        {"unit_guids": ["UNIT-BLUE-1", "UNIT-BLUE-0"]},
    )
    result = cast(dict[str, JsonValue], run.result)
    items = cast(list[dict[str, JsonValue]], result["items"])

    assert [item["unit_guid"] for item in items] == ["UNIT-BLUE-1", "UNIT-BLUE-0"]
    assert items[0] == {
        "unit_guid": "UNIT-BLUE-1",
        "name": "Alpha One",
        "type": "Aircraft",
        "latitude": 10.5,
        "longitude": 20.5,
        "altitude": 3000,
        "speed": 250,
        "heading": 90,
        "operating": True,
        "condition": "Airborne",
        "unit_state": "OnPatrol",
        "fuel_state": "Full",
        "weapon_state": "Ready",
        "mission_guid": "MISSION-BLUE-1",
        "mission_name": "Blue CAP",
        "loadout_dbid": 501,
    }
    assert len(run.api_calls["get_unit"]) == 2


def test_readiness_distinguishes_turnaround_from_unknown_fuel_and_airborne_time() -> None:
    run = _run_lua(
        "unit.operational_status.batch",
        {"unit_guids": ["UNIT-BLUE-1"], "include_readiness": True},
        fixture_script="""
        local get = ScenEdit_GetUnit
        ScenEdit_GetUnit = function(selector)
            local u = get(selector)
            u.condition, u.isOperating = "Readying", false
            u.readytime_v, u.airbornetime_v, u.fuels = 123, nil, {}
            return u
        end
        """,
    )
    row = cast(dict[str, Any], run.result)["items"][0]
    assert row["condition"] == "Readying" and not row["operating"]
    assert row["readiness"] == {
        "ready_time_seconds": 123,
        "airborne_time_seconds": None,
        "fuels": [],
    }


def test_batch_and_observation_return_the_same_tanks_and_timers_as_detail() -> None:
    fixture = """
    local get = ScenEdit_GetUnit
    ScenEdit_GetUnit = function(selector)
        local u = get(selector)
        u.fuels = {{type=2001,name="Main",current=590,max=2360},
                   {type=2001,name="Drop",current=0,max=910},
                   {type=2001,name="Drop",current=455,max=910}}
        return u
    end
    """
    guid = "UNIT-BLUE-1"
    batch = _run_lua(
        "unit.operational_status.batch",
        {"unit_guids": [guid], "include_readiness": True},
        fixture_script=fixture,
    )
    observed = _run_lua(
        "observation.get",
        {"mission_guids": ["MISSION-BLUE-1"], "unit_guids": [guid], "include_unit_status": True},
        fixture_script=fixture,
    )
    single = _run_lua("unit.combat_status.get", {"unit_guid": guid}, fixture_script=fixture)
    item = cast(dict[str, Any], batch.result)["items"][0]
    row = cast(dict[str, Any], observed.result)["units"][0]
    detail = cast(dict[str, Any], single.result)
    assert len(batch.api_calls["get_unit"]) == len(observed.api_calls["get_unit"]) == 1
    assert (
        item["readiness"]
        == row["status"]["readiness"]
        == {
            "ready_time_seconds": 0,
            "airborne_time_seconds": 1200,
            "fuels": detail["fuels"],
        }
    )
    assert sorted(t["percent"] for t in detail["fuels"]) == [0, 25, 50]
    assert row["ready_seconds"] == 0
    assert cast(dict[str, Any], batch.result)["time_seconds"] == 1_768_478_400
    assert row["mission_guid"] == item["mission_guid"]
    for key in ("mission_name", "loadout_dbid", "altitude", "speed", "heading"):
        assert row["status"][key] == item[key]


@pytest.mark.parametrize(
    ("location", "reason"),
    [
        ("{}", "no land-cover data"),
        ("{cover={text='Unknown'}}", "invalid land-cover data"),
        ("{cover={value=-1}}", "invalid land-cover data"),
        ("{cover={value=1.25}}", "invalid land-cover data"),
    ],
)
@pytest.mark.parametrize("elevation", [-5.0, 0.0, 25.0])
def test_terrain_uses_elevation_only_when_cover_unusable(
    location: str, reason: str, elevation: float
) -> None:
    run = _run_lua(
        "terrain.point",
        {"latitude": 25.0, "longitude": 12.0},
        spatial_elevation_m=elevation,
        fixture_script=f"World_GetLocation=function() return {location} end",
    )
    sample = cast(dict[str, JsonValue], run.result)
    assert sample["is_land"] is (elevation > 0)
    assert sample["classification_reason"] == reason


def test_lua_terrain_point_returns_normalized_land_details() -> None:
    run = _run_lua("terrain.point", {"latitude": 27.0, "longitude": 10.0})

    assert run.result == {
        "latitude": 27.0,
        "longitude": 10.0,
        "elevation_m": 120.0,
        "is_land": True,
        "slope": 12.5,
        "cover_text": "Barren",
        "cover_value": 7,
        "classification_reason": "valid land",
    }
    assert run.api_calls["world_get_elevation"] == (
        {"latitude": 27.0, "longitude": 10.0},
    )
    assert len(run.api_calls["world_get_location"]) == 1


def test_lua_terrain_explicit_cover_classifies_below_sea_level_land() -> None:
    run = _run_lua(
        "terrain.point",
        {"latitude": 25.0, "longitude": 10.0},
        spatial_elevation_m=-28.0,
        spatial_cover_value=7.0,
        spatial_cover_text="Barren",
    )

    assert run.result == {
        "latitude": 25.0,
        "longitude": 10.0,
        "elevation_m": -28.0,
        "is_land": True,
        "slope": 0.0,
        "cover_text": "Barren",
        "cover_value": 7.0,
        "classification_reason": "valid land",
    }


def test_lua_terrain_batch_preserves_ids_order_and_water_classification() -> None:
    run = _run_lua(
        "terrain.batch",
        {
            "items": [
                {"query_id": "land", "latitude": 27.5, "longitude": 10.0},
                {"query_id": "water", "latitude": 25.5, "longitude": 11.0},
            ]
        },
    )
    result = cast(dict[str, JsonValue], run.result)
    items = cast(list[dict[str, JsonValue]], result["items"])

    assert [item["query_id"] for item in items] == ["land", "water"]
    assert items[0]["is_land"] is True
    assert items[1]["is_land"] is False
    assert items[1]["classification_reason"] == "water land-cover"


def test_lua_maximum_terrain_batch_is_checked_against_encoded_response_budget() -> None:
    query_id_suffix = "q" * 124
    run = _run_lua(
        "terrain.batch",
        {
            "items": [
                {
                    "query_id": f"{index:03d}-{query_id_suffix}",
                    "latitude": 27.0,
                    "longitude": 10.0,
                }
                for index in range(100)
            ]
        },
        spatial_cover_text="c" * 256,
        expect_ok=False,
    )

    assert "terrain.batch result exceeds the safe response budget" in json.dumps(run.result)


def test_lua_full_terrain_batch_with_typical_results_fits_encoded_response_budget() -> None:
    run = _run_lua(
        "terrain.batch",
        {
            "items": [
                {
                    "query_id": f"point-{index:03d}",
                    "latitude": 27.0,
                    "longitude": 10.0,
                }
                for index in range(100)
            ]
        },
    )

    encoded = json.dumps(run.result, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    assert len(encoded) < 48 * 1024


def test_lua_terrain_cover_text_bound_fails_closed() -> None:
    run = _run_lua(
        "terrain.point",
        {"latitude": 27.0, "longitude": 10.0},
        spatial_cover_text="c" * 257,
        expect_ok=False,
    )
    assert "World_GetLocation cover text exceeds the safe response bound" in json.dumps(
        run.result
    )


@pytest.mark.parametrize(
    ("operation", "arguments", "failure_mode", "error_text"),
    [
        (
            "terrain.point",
            {"latitude": 27.0, "longitude": 10.0},
            "elevation_nil",
            "World_GetElevation returned a non-numeric result",
        ),
        (
            "terrain.batch",
            {"items": [{"query_id": "one", "latitude": 27.0, "longitude": 10.0}]},
            "location_error",
            "World_GetLocation failed",
        ),
    ],
)
def test_lua_spatial_query_failures_are_explicit_and_non_mutating(
    operation: str,
    arguments: dict[str, object],
    failure_mode: str,
    error_text: str,
) -> None:
    run = _run_lua(
        operation,
        arguments,
        expect_ok=False,
        spatial_failure_mode=failure_mode,
    )

    assert error_text in json.dumps(run.result)
    assert run.api_calls["add_unit"] == ()
    assert run.set_unit_calls == ()
    assert run.api_calls["add_reference_point"] == ()


@pytest.mark.parametrize(
    "arguments",
    [
        {"unit_guid": "UNIT-BLUE-1"},
        {"side_name": "Blue", "unit_name": "Alpha One"},
    ],
)
def test_lua_unit_get_round_trip_supports_guid_and_name_selectors(
    arguments: dict[str, object],
) -> None:
    run = _run_lua("unit.get", arguments)
    result = cast(dict[str, JsonValue], run.result)

    assert result["guid"] == "UNIT-BLUE-1"
    assert result["name"] == "Alpha One"
    assert result["side_name"] == "Blue"
    assert result["type"] == "Aircraft"
    assert result["operating"] is True
    assert result["mission_guid"] == "MISSION-BLUE-1"
    assert result["mission_name"] == "Blue CAP"


@pytest.mark.parametrize(
    ("course", "expected"),
    [
        ("nil", None),
        ("{}", []),
        (
            "{[2]={Latitude=3, Longitude=4}, [1]={latitude=1, longitude=2, altitude=5}}",
            [
                {"latitude": 1, "longitude": 2, "altitude": 5},
                {"latitude": 3, "longitude": 4, "altitude": None},
            ],
        ),
        ("{{latitude=1, longitude=2}, {latitude=95, longitude=4}}", None),
    ],
)
def test_unit_get_reports_ordered_course_without_a_write(course: str, expected: object) -> None:
    run = _run_lua(
        "unit.get",
        {"unit_guid": "UNIT-BLUE-1"},
        fixture_script=f'ScenEdit_GetUnit({{guid="UNIT-BLUE-1"}}).course = {course}',
    )
    assert cast(dict[str, JsonValue], run.result)["course"] == expected
    assert run.set_unit_calls == ()


def test_lua_unit_combat_status_returns_damage_fuel_and_engagement_state() -> None:
    run = _run_lua("unit.combat_status.get", {"unit_guid": "UNIT-BLUE-1"})
    result = cast(dict[str, JsonValue], run.result)

    assert result["unit_guid"] == "UNIT-BLUE-1"
    assert result["condition_code"] == "Airborne"
    assert result["ready_time_seconds"] == 0
    assert result["airborne_time_seconds"] == 1_200
    assert result["loadout_dbid"] == 501
    assert result["damage"] == {
        "dp": 100,
        "start_dp": 100,
        "dp_percent": 100,
        "dp_percent_now": 0,
        "fires": "None",
        "flood": "None",
    }
    assert result["fuels"] == [
        {
            "type_code": 2001,
            "name": "AviationFuel",
            "current": 5_200,
            "max": 6_500,
            "percent": 80,
        }
    ]
    assert result["target_contact_guid"] == "CONTACT-BLUE-1"
    assert result["firing_at_contact_guids"] == []
    assert result["fired_on_by_unit_guids"] == ["UNIT-RED-1"]
    assert result["targeted_by_unit_guids"] == ["UNIT-RED-2"]


def test_lua_unit_loadout_get_returns_current_weapon_counts() -> None:
    run = _run_lua("unit.loadout.get", {"unit_guid": "UNIT-BLUE-1"})

    assert run.api_calls["get_loadout"] == ({"unitname": "UNIT-BLUE-1", "LoadoutID": 0},)
    assert run.result == {
        "unit_guid": "UNIT-BLUE-1",
        "loadout_dbid": 501,
        "name": "CAP Loadout",
        "ready_time_seconds": 0,
        "weapons": [
            {
                "guid": "WEAPON-LOAD-1",
                "dbid": 301,
                "name": "Test AAM",
                "type_code": 2001,
                "current": 4,
                "max_capacity": 4,
                "default": 4,
            }
        ],
    }


def test_lua_unit_loadout_set_uses_official_descriptor_and_rereads_actual() -> None:
    run = _run_lua(
        "unit.loadout.set",
        {
            "unit_guid": "UNIT-BLUE-1",
            "loadout_dbid": 777,
            "time_to_ready_minutes": 30,
            "ignore_magazines": True,
            "exclude_optional_weapons": False,
        },
    )

    assert run.api_calls["set_loadout"] == (
        {
            "unitname": "UNIT-BLUE-1",
            "LoadoutID": 777,
            "TimeToReady_Minutes": 30,
            "IgnoreMagazines": True,
            "ExcludeOptionalWeapons": False,
        },
    )
    result = cast(dict[str, JsonValue], run.result)
    assert result["loadout_dbid"] == result["requested_loadout_dbid"] == 777
    assert result["verified"] is True
    assert run.settlement == "completed"


def test_loadout_set_reports_actual_when_game_accepts_but_selects_another_loadout() -> None:
    run = _run_lua(
        "unit.loadout.set",
        {"unit_guid": "UNIT-BLUE-1", "loadout_dbid": 888},
        fixture_script="""
            local original = ScenEdit_SetLoadout
            ScenEdit_SetLoadout = function(args)
                original(args)
                local unit = ScenEdit_GetUnit({ guid = args.unitname })
                unit.readytime_v = 7200
                unit.loadoutdbid = 654
                unit.loadout.dbid = 654
                unit.loadout.name = "Alternate"
                return true
            end
        """,
        repeat_dispatches=2,
    )
    assert len(run.api_calls["set_loadout"]) == 1
    assert len(run.api_calls["get_loadout"]) == 1
    assert run.settlement == "completed"
    result = cast(dict[str, JsonValue], run.result)
    assert result["unit_guid"] == "UNIT-BLUE-1"
    assert result["requested_loadout_dbid"] == 888
    assert result["loadout_dbid"] == 654
    assert result["name"] == "Alternate"
    assert result["ready_time_seconds"] == 7200
    assert result["verified"] is False
    assert result["weapons"]
    assert "ready" in str(result["detail"]).lower()


@pytest.mark.parametrize(
    "script",
    [
        "ScenEdit_SetLoadout = function() return false end",
        "ScenEdit_SetLoadout = function() error('Game error') end",
        "ScenEdit_GetLoadout = function() return nil end",
        "ScenEdit_GetLoadout = function() return false end",
        "ScenEdit_GetLoadout = function() return {dbid=0} end",
        "ScenEdit_GetUnit = function() return {guid='OTHER-UNIT'} end",
    ],
)
def test_loadout_set_without_reliable_readback_remains_indeterminate(script: str) -> None:
    run = _run_lua(
        "unit.loadout.set",
        {"unit_guid": "UNIT-BLUE-1", "loadout_dbid": 700},
        fixture_script=script,
        expect_ok=False,
    )
    assert run.settlement is None
    assert cast(dict[str, JsonValue], run.result)["mutation_not_started"] is None


@pytest.mark.parametrize(
    ("operation", "field"),
    [("unit.launch", "launch"), ("unit.rtb", "rtb")],
)
def test_lua_unit_async_commands_report_acceptance_without_claiming_completion(
    operation: str,
    field: str,
) -> None:
    run = _run_lua(operation, {"unit_guid": "UNIT-BLUE-1"})

    assert run.set_unit_calls == ({"guid": "UNIT-BLUE-1", field: True},)
    assert run.result == {
        "unit_guid": "UNIT-BLUE-1",
        "command": operation.removeprefix("unit."),
        "accepted": True,
        "operating": True,
        "condition": "Airborne",
        "condition_code": "Airborne",
        "unit_state": "OnPatrol",
    }


def test_lua_unit_refuel_accepts_a_mission_set_and_returns_command_snapshot() -> None:
    run = _run_lua(
        "unit.refuel",
        {
            "unit_guid": "UNIT-BLUE-1",
            "tanker_mission_guids": ["MISSION-BLUE-1", "MISSION-BLUE-0"],
        },
    )

    assert run.api_calls["refuel_unit"] == (
        {
            "guid": "UNIT-BLUE-1",
            "missions": ("MISSION-BLUE-1", "MISSION-BLUE-0"),
        },
    )
    assert cast(dict[str, JsonValue], run.result)["command"] == "refuel"
    assert cast(dict[str, JsonValue], run.result)["accepted"] is True


def test_refuel_negative_return_rejects_once_without_claiming_preflight() -> None:
    run = _run_lua(
        "unit.refuel",
        {"unit_guid": "UNIT-BLUE-1", "tanker_guid": "TANKER-1"},
        fixture_script="""
            local original = ScenEdit_RefuelUnit
            ScenEdit_RefuelUnit = function(args)
                original(args)
                return "拒绝：条件不满足"
            end
        """,
        repeat_dispatches=2,
        expect_ok=False,
    )
    assert run.api_calls["refuel_unit"] == ({"guid": "UNIT-BLUE-1", "tanker": "TANKER-1"},)
    error = cast(dict[str, Any], run.result)
    assert run.settlement == "rejected"
    assert error["mutation_not_started"] is None
    assert error["details"] == {
        "operation": "unit.refuel",
        "outcome": "command_rejected",
        "unit_guid": "UNIT-BLUE-1",
        "reason": "拒绝：条件不满足",
    }


@pytest.mark.parametrize("statement", ["error('拒绝：条件不满足')", "return nil", "return false"])
def test_refuel_exception_or_unknown_return_does_not_settle(statement: str) -> None:
    run = _run_lua(
        "unit.refuel",
        {"unit_guid": "UNIT-BLUE-1"},
        fixture_script=f"ScenEdit_RefuelUnit = function() {statement} end",
        expect_ok=False,
    )
    assert run.settlement is None
    assert cast(dict[str, Any], run.result)["mutation_not_started"] is None


def test_lua_unit_engagement_options_get_assesses_all_carried_weapons_once() -> None:
    run = _run_lua(
        "unit.engagement_options.get",
        {
            "side_guid": "SIDE-BLUE",
            "attacker_unit_guid": "UNIT-BLUE-1",
            "contact_guid": "CONTACT-BLUE-1",
            "quantity": 2,
        },
    )

    result = cast(dict[str, JsonValue], run.result)
    options = cast(list[dict[str, JsonValue]], result["options"])
    assert result["target_domain"] == "air"
    assert result["contact_type_code"] == 0
    assert result["horizontal_range_nm"] == 50.0
    assert result["slant_range_nm"] == 50.1
    assert len(options) == 1
    option = options[0]
    assert option["weapon_dbid"] == 301
    assert option["available_quantity"] == 4
    assert option["quantity_sufficient"] is True
    assert option["nominal_min_range_nm"] == 2.0
    assert option["nominal_max_range_nm"] == 100.0
    assert option["range_status"] == "within_nominal_range"
    assert option["assessment"] == "appears_possible"
    assert [source["source"] for source in cast(list[dict[str, JsonValue]], option["sources"])] == [
        "loadout",
        "mount",
    ]
    assert run.api_calls["query_db"] == (("weapon", 301),)
    assert run.api_calls["tool_range"] == (False, True)


def test_lua_unit_engagement_options_get_sums_distinct_matching_mounts() -> None:
    run = _run_lua(
        "unit.engagement_options.get",
        {
            "side_guid": "SIDE-BLUE",
            "attacker_unit_guid": "UNIT-BLUE-1",
            "contact_guid": "CONTACT-BLUE-1",
            "weapon_dbid": 301,
            "mount_dbid": 601,
            "quantity": 5,
        },
        additional_weapon_mount_quantity=3,
    )

    option = cast(
        list[dict[str, JsonValue]],
        cast(dict[str, JsonValue], run.result)["options"],
    )[0]
    assert option["available_quantity"] == 5
    assert option["quantity_sufficient"] is True
    assert len(cast(list[dict[str, JsonValue]], option["sources"])) == 2


@pytest.mark.parametrize(
    ("contact_type_code", "contact_type", "expected_domain"),
    [
        (0, "Air", "air"),
        (2, "Surface", "surface"),
        (3, "Submarine", "subsurface"),
        (7, "Facility_Fixed", "land"),
    ],
)
def test_lua_unit_engagement_options_get_maps_official_contact_domains(
    contact_type_code: int,
    contact_type: str,
    expected_domain: str,
) -> None:
    run = _run_lua(
        "unit.engagement_options.get",
        {
            "side_guid": "SIDE-BLUE",
            "attacker_unit_guid": "UNIT-BLUE-1",
            "contact_guid": "CONTACT-BLUE-1",
        },
        engagement_contact_type_code=contact_type_code,
        engagement_contact_type_text=contact_type,
    )

    result = cast(dict[str, JsonValue], run.result)
    assert result["contact_type_code"] == contact_type_code
    assert result["target_domain"] == expected_domain


@pytest.mark.parametrize(
    ("contact_type", "expected_domain"),
    [
        ("Subsurface", "subsurface"),
        ("AirBase", "land"),
    ],
)
def test_lua_unit_engagement_options_get_text_fallback_avoids_overlapping_domains(
    contact_type: str,
    expected_domain: str,
) -> None:
    run = _run_lua(
        "unit.engagement_options.get",
        {
            "side_guid": "SIDE-BLUE",
            "attacker_unit_guid": "UNIT-BLUE-1",
            "contact_guid": "CONTACT-BLUE-1",
        },
        engagement_contact_type_code=None,
        engagement_contact_type_text=contact_type,
    )

    result = cast(dict[str, JsonValue], run.result)
    assert result["contact_type_code"] is None
    assert result["target_domain"] == expected_domain


@pytest.mark.parametrize(
    ("horizontal_range", "slant_range", "expected_status"),
    [
        (1.5, 1.5, "below_nominal_minimum"),
        (125.0, 125.1, "beyond_nominal_maximum"),
    ],
)
def test_lua_unit_engagement_options_get_reports_known_nominal_range_failures(
    horizontal_range: float,
    slant_range: float,
    expected_status: str,
) -> None:
    run = _run_lua(
        "unit.engagement_options.get",
        {
            "side_guid": "SIDE-BLUE",
            "attacker_unit_guid": "UNIT-BLUE-1",
            "contact_guid": "CONTACT-BLUE-1",
            "weapon_dbid": 301,
        },
        engagement_horizontal_range_nm=horizontal_range,
        engagement_slant_range_nm=slant_range,
    )

    option = cast(
        list[dict[str, JsonValue]],
        cast(dict[str, JsonValue], run.result)["options"],
    )[0]
    assert option["range_status"] == expected_status
    assert option["assessment"] == "known_no"


def test_lua_unit_engagement_options_get_treats_missing_maximum_as_unknown() -> None:
    run = _run_lua(
        "unit.engagement_options.get",
        {
            "side_guid": "SIDE-BLUE",
            "attacker_unit_guid": "UNIT-BLUE-1",
            "contact_guid": "CONTACT-BLUE-1",
            "weapon_dbid": 301,
        },
        weapon_air_max_range_nm=None,
    )

    option = cast(
        list[dict[str, JsonValue]],
        cast(dict[str, JsonValue], run.result)["options"],
    )[0]
    assert option["range_status"] == "unknown"
    assert option["assessment"] == "indeterminate"


def test_lua_unit_engagement_options_get_does_not_infer_too_close_without_slant() -> None:
    run = _run_lua(
        "unit.engagement_options.get",
        {
            "side_guid": "SIDE-BLUE",
            "attacker_unit_guid": "UNIT-BLUE-1",
            "contact_guid": "CONTACT-BLUE-1",
            "weapon_dbid": 301,
        },
        engagement_horizontal_range_nm=1.0,
        engagement_slant_range_nm=None,
    )

    option = cast(
        list[dict[str, JsonValue]],
        cast(dict[str, JsonValue], run.result)["options"],
    )[0]
    assert option["range_status"] == "unknown"
    assert option["assessment"] == "indeterminate"


def test_lua_unit_engagement_options_get_filters_mount_and_reports_no_domain_capability() -> None:
    run = _run_lua(
        "unit.engagement_options.get",
        {
            "side_guid": "SIDE-BLUE",
            "attacker_unit_guid": "UNIT-BLUE-1",
            "contact_guid": "CONTACT-BLUE-1",
            "weapon_dbid": 301,
            "mount_dbid": 601,
            "quantity": 2,
        },
        weapon_air_max_range_nm=0,
    )

    option = cast(
        list[dict[str, JsonValue]],
        cast(dict[str, JsonValue], run.result)["options"],
    )[0]
    assert option["available_quantity"] == 2
    assert option["range_status"] == "no_domain_capability"
    assert option["assessment"] == "known_no"
    assert [source["source"] for source in cast(list[dict[str, JsonValue]], option["sources"])] == [
        "mount"
    ]


def test_lua_unit_attack_contact_preserves_contact_guid_and_manual_allocation() -> None:
    run = _run_lua(
        "unit.attack_contact",
        {
            "side_guid": "SIDE-BLUE",
            "attacker_unit_guid": "UNIT-BLUE-1",
            "contact_guid": "CONTACT-BLUE-1",
            "mode": "manual_weapon",
            "mount_dbid": 601,
            "weapon_dbid": 301,
            "quantity": 2,
        },
    )

    assert run.api_calls["attack_contact"] == (
        (
            "UNIT-BLUE-1",
            "CONTACT-BLUE-1",
            {"mode": 1, "mount": 601, "weapon": 301, "qty": 2},
        ),
    )
    assert run.result == {
        "attacker_unit_guid": "UNIT-BLUE-1",
        "contact_guid": "CONTACT-BLUE-1",
        "mode": "manual_weapon",
        "accepted": True,
        "primary_target_contact_guid": "CONTACT-BLUE-1",
        "firing_at_contact_guids": [],
        "targeted_by_attacker": True,
    }


@pytest.mark.parametrize(
    ("statement", "settlement"),
    [("return false", "rejected"), ("return nil", None), ("error('false')", None)],
)
def test_only_explicit_false_rejects_an_attempted_contact_assignment(
    statement: str, settlement: str | None
) -> None:
    run = _run_lua(
        "unit.attack_contact",
        {
            "side_guid": "SIDE-BLUE",
            "attacker_unit_guid": "UNIT-BLUE-1",
            "contact_guid": "CONTACT-BLUE-1",
            "mode": "auto",
        },
        fixture_script=f"ScenEdit_AttackContact = function() {statement} end",
        expect_ok=False,
    )
    error = cast(dict[str, Any], run.result)
    assert run.settlement == settlement
    assert error["mutation_not_started"] is None
    if settlement == "rejected":
        assert error["details"]["contact_guid"] == "CONTACT-BLUE-1"
        assert error["details"]["unit_guid"] == "UNIT-BLUE-1"
        assert error["details"]["outcome"] == "command_rejected"


def test_lua_unit_attack_contact_rejects_known_out_of_range_before_mutation() -> None:
    run = _run_lua(
        "unit.attack_contact",
        {
            "side_guid": "SIDE-BLUE",
            "attacker_unit_guid": "UNIT-BLUE-1",
            "contact_guid": "CONTACT-BLUE-1",
            "mode": "manual_weapon",
            "weapon_dbid": 301,
            "quantity": 1,
        },
        expect_ok=False,
        engagement_horizontal_range_nm=125.0,
        engagement_slant_range_nm=125.1,
    )

    error = cast(dict[str, JsonValue], run.result)
    details = cast(dict[str, JsonValue], error["details"])
    assert "beyond_nominal_maximum" in str(details["reason"])
    evidence = cast(dict[str, JsonValue], error["mutation_not_started"])
    assert evidence["stage"] == "handler_preflight"
    assert evidence["mutation_barrier_written"] is False
    assert run.api_calls["attack_contact"] == ()


def test_lua_unit_attack_contact_allows_intentional_out_of_range_preallocation() -> None:
    run = _run_lua(
        "unit.attack_contact",
        {
            "side_guid": "SIDE-BLUE",
            "attacker_unit_guid": "UNIT-BLUE-1",
            "contact_guid": "CONTACT-BLUE-1",
            "mode": "manual_weapon",
            "weapon_dbid": 301,
            "quantity": 1,
            "allow_out_of_nominal_range": True,
        },
        engagement_horizontal_range_nm=125.0,
        engagement_slant_range_nm=125.1,
    )

    assert cast(dict[str, JsonValue], run.result)["accepted"] is True
    assert len(run.api_calls["attack_contact"]) == 1


@pytest.mark.parametrize("with_mount", [False, True])
def test_lua_unit_attack_contact_never_bypasses_missing_inventory(
    with_mount: bool,
) -> None:
    arguments: dict[str, object] = {
        "side_guid": "SIDE-BLUE",
        "attacker_unit_guid": "UNIT-BLUE-1",
        "contact_guid": "CONTACT-BLUE-1",
        "mode": "manual_weapon",
        "weapon_dbid": 301,
        "quantity": 5,
        "allow_out_of_nominal_range": True,
    }
    if with_mount:
        arguments["mount_dbid"] = 999
    run = _run_lua("unit.attack_contact", arguments, expect_ok=False)

    error = cast(dict[str, JsonValue], run.result)
    details = cast(dict[str, JsonValue], error["details"])
    assert "available" in str(details["reason"])
    assert run.api_calls["attack_contact"] == ()


def test_lua_unit_attack_contact_does_not_block_unknown_nominal_range() -> None:
    run = _run_lua(
        "unit.attack_contact",
        {
            "side_guid": "SIDE-BLUE",
            "attacker_unit_guid": "UNIT-BLUE-1",
            "contact_guid": "CONTACT-BLUE-1",
            "mode": "manual_weapon",
            "weapon_dbid": 301,
            "quantity": 1,
        },
        weapon_query_returns_none=True,
    )

    assert cast(dict[str, JsonValue], run.result)["accepted"] is True
    assert len(run.api_calls["attack_contact"]) == 1


def test_lua_unit_attack_contact_does_not_block_horizontal_only_too_close_guess() -> None:
    run = _run_lua(
        "unit.attack_contact",
        {
            "side_guid": "SIDE-BLUE",
            "attacker_unit_guid": "UNIT-BLUE-1",
            "contact_guid": "CONTACT-BLUE-1",
            "mode": "manual_weapon",
            "weapon_dbid": 301,
            "quantity": 1,
        },
        engagement_horizontal_range_nm=1.0,
        engagement_slant_range_nm=None,
    )

    assert cast(dict[str, JsonValue], run.result)["accepted"] is True
    assert len(run.api_calls["attack_contact"]) == 1


def test_lua_unit_attack_contact_rejects_attacker_from_another_side() -> None:
    run = _run_lua(
        "unit.attack_contact",
        {
            "side_guid": "SIDE-RED",
            "attacker_unit_guid": "UNIT-BLUE-1",
            "contact_guid": "CONTACT-BLUE-1",
            "mode": "auto",
        },
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    assert error["code"] == "CMO_LUA_ERROR"
    details = cast(dict[str, JsonValue], error["details"])
    assert "contact-observing side" in str(details["reason"])
    evidence = cast(dict[str, JsonValue], error["mutation_not_started"])
    assert evidence["schema_version"] == 1
    assert evidence["stage"] == "handler_preflight"
    assert evidence["operation"] == "unit.attack_contact"
    assert evidence["mutation_barrier_written"] is False
    assert evidence["execute_started"] is False
    assert run.api_calls["attack_contact"] == ()


def test_lua_unit_attack_contact_rejects_stale_contact_before_mutation() -> None:
    run = _run_lua(
        "unit.attack_contact",
        {
            "side_guid": "SIDE-BLUE",
            "attacker_unit_guid": "UNIT-BLUE-1",
            "contact_guid": "CONTACT-GONE",
            "mode": "auto",
        },
        expect_ok=False,
        repeat_dispatches=2,
        export_failures_before_success=1,
    )

    error = cast(dict[str, JsonValue], run.result)
    assert error["code"] == "CMO_LUA_ERROR"
    details = cast(dict[str, JsonValue], error["details"])
    assert "contact was not found" in str(details["reason"])
    evidence = cast(dict[str, JsonValue], error["mutation_not_started"])
    assert evidence["schema_version"] == 1
    assert evidence["stage"] == "handler_preflight"
    assert evidence["operation"] == "unit.attack_contact"
    assert evidence["mutation_barrier_written"] is False
    assert evidence["execute_started"] is False
    assert run.api_calls["attack_contact"] == ()
    assert run.api_calls["get_contact"] == ({"side": "SIDE-BLUE", "guid": "CONTACT-GONE"},)


@pytest.mark.parametrize(
    ("arguments", "expected_guid", "expected_next_cursor", "projected"),
    [
        (
            {"side_guid": "SIDE-BLUE", "page_size": 1},
            "CONTACT-BLUE-0",
            "1",
            False,
        ),
        (
            {
                "side_name": "Blue",
                "contact_type": "Air",
                "fields": ["guid", "name", "type"],
            },
            "CONTACT-BLUE-1",
            None,
            True,
        ),
    ],
)
def test_lua_contact_list_round_trip_filters_projects_and_pages(
    arguments: dict[str, object],
    expected_guid: str,
    expected_next_cursor: str | None,
    projected: bool,
) -> None:
    run = _run_lua("contact.list", arguments)
    result = cast(dict[str, JsonValue], run.result)
    items = cast(list[dict[str, JsonValue]], result["items"])

    assert [item["guid"] for item in items] == [expected_guid]
    assert result["next_cursor"] == expected_next_cursor
    if projected:
        assert set(items[0]) == {"guid", "name", "type"}
    else:
        assert items[0]["observer_side_guid"] == "SIDE-BLUE"
        assert items[0]["latitude"] is None
        assert items[0]["actual_unit_guid"] is None
        assert items[0]["actual_unit_dbid"] is None


@pytest.mark.parametrize(
    ("arguments", "expected_guid", "expected_next_cursor", "projected"),
    [
        (
            {"side_name": "Blue", "mission_class": "patrol"},
            "MISSION-BLUE-1",
            None,
            False,
        ),
        (
            {
                "side_guid": "SIDE-BLUE",
                "page_size": 1,
                "fields": ["guid", "name", "mission_class"],
            },
            "MISSION-BLUE-0",
            "1",
            True,
        ),
    ],
)
def test_lua_mission_list_round_trip_filters_projects_and_pages(
    arguments: dict[str, object],
    expected_guid: str,
    expected_next_cursor: str | None,
    projected: bool,
) -> None:
    run = _run_lua("mission.list", arguments)
    result = cast(dict[str, JsonValue], run.result)
    items = cast(list[dict[str, JsonValue]], result["items"])

    assert [item["guid"] for item in items] == [expected_guid]
    assert result["next_cursor"] == expected_next_cursor
    if projected:
        assert set(items[0]) == {"guid", "name", "mission_class"}
    else:
        assert items[0]["mission_class"] == "patrol"
        assert items[0]["mission_class_string"] == "Patrol"
        assert items[0]["assigned_unit_guids"] == ["UNIT-BLUE-1"]
        assert items[0]["target_guids"] == ["CONTACT-BLUE-1"]
        assert items[0]["patrol_type"] == "aaw"
        assert items[0]["reference_point_guids"] == ["RP-2", "RP-1"]
        assert items[0]["prosecution_zone_reference_point_guids"] == ["RP-4", "RP-3"]
        assert items[0]["flight_size"] == 2
        assert items[0]["use_flight_size"] is True
        assert items[0]["minimum_aircraft_required"] == 2
        assert items[0]["on_station"] == 1
        assert items[0]["one_third_rule"] is False
        assert items[0]["loop_type"] == 2


def test_mission_paging_hydrates_only_filtered_page_and_skips_details_for_headers() -> None:
    fixture = """
    local sample = ScenEdit_GetMissions("SIDE-BLUE")[1]
    function ScenEdit_GetMissions()
        local all = {}
        for i=32,1,-1 do
            local id = string.format("M%03d",i)
            local cls = i%2==0 and 2 or 3
            local m = {guid=id, name=id, type=cls, typeS=cls==2 and "Patrol" or "Support"}
            if i%3==0 then m.parentTaskPool={guid="POOL"} end
            setmetatable(m, {__index=function(_,key)
                if key=="targetlist" or key=="tankerUsage" then record_mission_read(id,key) end
                return sample[key]
            end})
            table.insert(all,m)
        end
        return all
    end
    """
    args: dict[str, object] = {
        "side_guid": "SIDE-BLUE",
        "mission_class": "patrol",
        "cursor": "2",
        "page_size": 1,
    }
    page = _run_lua("mission.list", args, fixture_script=fixture)
    result = cast(dict[str, Any], page.result)
    assert [row["guid"] for row in result["items"]] == ["M006"]
    assert result["next_cursor"] == "3"
    assert set(page.api_calls["mission_field"]) == {("M006", "tankerUsage"), ("M006", "targetlist")}
    assert len(page.api_calls["mission_field"]) == 2
    packages = _run_lua("mission.list", {**args, "category": "package"}, fixture_script=fixture)
    package = cast(dict[str, Any], packages.result)["items"][0]
    assert package["guid"] == "M018" and package["parent_task_pool_guid"] == "POOL"
    assert set(packages.api_calls["mission_field"]) == {
        ("M018", "tankerUsage"),
        ("M018", "targetlist"),
    }
    for patch in ({"fields": ["guid", "name", "mission_class"]}, {"cursor": "16"}):
        run = _run_lua("mission.list", {**args, **patch}, fixture_script=fixture)
        assert not run.api_calls["mission_field"]


@pytest.mark.parametrize(
    "arguments",
    [
        {"side_guid": "SIDE-BLUE", "mission_guid": "MISSION-BLUE-1"},
        {"side_name": "Blue", "mission_name": "Blue CAP"},
    ],
)
def test_lua_mission_get_round_trip_supports_guid_and_name_selectors(
    arguments: dict[str, object],
) -> None:
    run = _run_lua("mission.get", arguments)
    result = cast(dict[str, JsonValue], run.result)

    assert result["guid"] == "MISSION-BLUE-1"
    assert result["name"] == "Blue CAP"
    assert result["side_name"] == "Blue"
    assert result["mission_class"] == "patrol"
    assert result["patrol_type"] == "aaw"
    assert result["reference_point_guids"] == ["RP-2", "RP-1"]
    assert result["prosecution_zone_reference_point_guids"] == ["RP-4", "RP-3"]
    assert result["loop_type"] == 2


def test_lua_call_get_score_invokes_allowlisted_cmo_function() -> None:
    run = _run_lua(
        "lua.call",
        {"function": "ScenEdit_GetScore", "arguments": {"side": "Blue"}},
    )
    result = cast(dict[str, JsonValue], run.result)

    assert result == {"side": "Blue", "score": 42}
    assert run.score_sides == ("Blue",)


def test_lua_call_weather_reads_and_writes_negative_temperature() -> None:
    observed = _run_lua(
        "lua.call",
        {"function": "ScenEdit_GetWeather", "arguments": {}},
    )
    assert observed.result == {
        "temperature_c": -12.5,
        "rainfall": 3.25,
        "undercloud_fraction": 0.6,
        "sea_state": 4,
    }
    assert observed.api_calls["get_weather"] == ((),)

    changed = _run_lua(
        "lua.call",
        {
            "function": "ScenEdit_SetWeather",
            "arguments": {
                "temperature_c": -28.75,
                "rainfall": 7.5,
                "undercloud_fraction": 0.85,
                "sea_state": 6,
            },
        },
    )
    assert changed.api_calls["set_weather"] == ((-28.75, 7.5, 0.85, 6),)
    assert changed.result == {
        "temperature_c": -28.75,
        "rainfall": 7.5,
        "undercloud_fraction": 0.85,
        "sea_state": 6,
    }


def test_lua_call_title_and_timeline_mutations_return_scenario_readback() -> None:
    title = _run_lua(
        "lua.call",
        {
            "function": "SetScenarioTitle",
            "arguments": {"title": "Northern Shield"},
        },
    )
    assert title.api_calls["set_scenario_title"] == ("Northern Shield",)
    assert cast(dict[str, JsonValue], title.result)["title"] == "Northern Shield"

    timeline = _run_lua(
        "lua.call",
        {
            "function": "ScenEdit_SetTime",
            "arguments": {
                "current_time": "2026-07-16T13:14:15",
                "start_time": "2026-07-16T10:11:12",
                "duration": "2:03:45",
            },
        },
    )
    assert timeline.api_calls["set_time"] == (
        {
            "DateFormat": "YYYYMMDD",
            "Date": "2026.07.16",
            "Time": "13:14:15",
            "StartDate": "2026.07.16",
            "StartTime": "10:11:12",
            "Duration": "2:03:45",
        },
    )
    result = cast(dict[str, JsonValue], timeline.result)
    assert result["current_time"] == "2026-07-16T13:14:15"
    assert result["start_time"] == "2026-07-16T10:11:12"
    assert result["duration"] == "2:03:45"


def test_lua_call_side_add_returns_new_side_wrapper() -> None:
    run = _run_lua(
        "lua.call",
        {
            "function": "ScenEdit_AddSide",
            "arguments": {"name": "Green"},
        },
    )

    assert run.api_calls["add_side"] == ({"side": "Green"},)
    assert run.result == {
        "guid": "SIDE-ADDED-3",
        "name": "Green",
        "awareness": "Normal",
        "proficiency": "Regular",
        "computer_controlled_only": False,
        "unit_count": 0,
        "contact_count": 0,
        "mission_count": 0,
    }


def test_lua_call_side_options_maps_official_descriptor_and_reads_back() -> None:
    run = _run_lua(
        "lua.call",
        {
            "function": "ScenEdit_SetSideOptions",
            "arguments": {
                "side_guid": "SIDE-BLUE",
                "awareness": "AutoSideID",
                "proficiency": "Ace",
                "auto_track_civilians": True,
                "collective_responsibility": True,
                "computer_controlled_only": True,
            },
        },
    )

    assert run.api_calls["set_side_options"] == (
        {
            "side": "SIDE-BLUE",
            "awareness": "AutoSideID",
            "proficiency": "Ace",
            "AutoTrackCivillians": True,
            "collectiveResponsibility": True,
            "computerControlledOnly": True,
        },
    )
    result = cast(dict[str, JsonValue], run.result)
    assert result["guid"] == "SIDE-BLUE"
    assert result["awareness"] == "AutoSideID"
    assert result["proficiency"] == "Ace"
    assert result["computer_controlled_only"] is True


def test_lua_call_side_posture_and_score_mutations_verify_readback() -> None:
    posture = _run_lua(
        "lua.call",
        {
            "function": "ScenEdit_SetSidePosture",
            "arguments": {
                "side_a_guid": "SIDE-BLUE",
                "side_b_guid": "SIDE-RED",
                "posture": "U",
            },
        },
    )
    assert posture.api_calls["set_side_posture"] == (("SIDE-BLUE", "SIDE-RED", "U"),)
    assert posture.result == {
        "side_a_guid": "SIDE-BLUE",
        "side_b_guid": "SIDE-RED",
        "posture": "U",
    }

    score = _run_lua(
        "lua.call",
        {
            "function": "ScenEdit_SetScore",
            "arguments": {
                "side": "Blue",
                "score": -125,
                "reason": "Civilian losses",
            },
        },
    )
    assert score.api_calls["set_score"] == (("Blue", -125, "Civilian losses"),)
    assert score.result == {"side": "Blue", "score": -125}


def test_lua_call_event_create_preserves_editor_flags() -> None:
    run = _run_lua(
        "lua.call",
        {
            "function": "ScenEdit_SetEvent",
            "arguments": {
                "mode": "add",
                "event_id_or_name": "Enemy detected",
                "active": False,
                "shown": True,
                "repeatable": True,
                "probability": 75,
            },
        },
    )

    assert run.api_calls["set_event"] == (
        (
            "Enemy detected",
            {
                "mode": "add",
                "isActive": False,
                "isShown": True,
                "IsRepeatable": True,
                "Probability": 75,
            },
        ),
    )
    result = cast(dict[str, JsonValue], run.result)
    assert result["operation"] == "ScenEdit_SetEvent"
    assert result["accepted"] is True
    event = cast(dict[str, JsonValue], result["data"])
    assert event["guid"] == "EVENT-ADDED-2"
    assert event["description"] == "Enemy detected"
    assert event["isShown"] is True
    assert event["IsRepeatable"] is True
    assert event["Probability"] == 75


@pytest.mark.parametrize("interval", [0, "0"])
def test_lua_call_regular_time_zero_preset_is_forwarded_unchanged(interval: int | str) -> None:
    run = _run_lua(
        "lua.call",
        {
            "function": "ScenEdit_SetTrigger",
            "arguments": {
                "mode": "add",
                "component_id_or_name": "Every second",
                "component_type": "RegularTime",
                "parameters_json": json.dumps({"Interval": interval}),
            },
        },
    )

    assert run.api_calls["set_trigger"] == (
        {
            "mode": "add",
            "description": "Every second",
            "type": "RegularTime",
            "Interval": interval,
        },
    )
    result = cast(dict[str, JsonValue], run.result)
    component = cast(dict[str, JsonValue], result["data"])
    assert component["Interval"] == interval


def test_lua_call_event_component_normalizes_lua_script_to_crlf() -> None:
    run = _run_lua(
        "lua.call",
        {
            "function": "ScenEdit_SetAction",
            "arguments": {
                "mode": "add",
                "component_id_or_name": "Notify Blue",
                "component_type": "LuaScript",
                "parameters_json": json.dumps({"ScriptText": "line one\nline two\rline three\r\n"}),
            },
        },
    )
    expected_script = "line one\r\nline two\r\nline three\r\n"

    assert run.api_calls["set_action"] == (
        {
            "mode": "add",
            "description": "Notify Blue",
            "type": "LuaScript",
            "ScriptText": expected_script,
        },
    )
    result = cast(dict[str, JsonValue], run.result)
    component = cast(dict[str, JsonValue], result["data"])
    assert component["ScriptText"] == expected_script


def test_lua_call_event_component_update_preflights_matching_type_and_omits_type() -> None:
    run = _run_lua(
        "lua.call",
        {
            "function": "ScenEdit_SetAction",
            "arguments": {
                "mode": "update",
                "component_id_or_name": "ACTION-COMPONENT-BASE",
                "component_type": "Message",
                "parameters_json": json.dumps({"SideID": "SIDE-BLUE", "Text": "Updated"}),
            },
        },
    )

    assert run.api_calls["set_action"] == (
        {
            "mode": "list",
            "description": "ACTION-COMPONENT-BASE",
        },
        {
            "mode": "update",
            "description": "ACTION-COMPONENT-BASE",
            "SideID": "SIDE-BLUE",
            "Text": "Updated",
        },
    )


def test_lua_call_event_component_update_wrong_type_fails_before_claim() -> None:
    run = _run_lua(
        "lua.call",
        {
            "function": "ScenEdit_SetAction",
            "arguments": {
                "mode": "update",
                "component_id_or_name": "ACTION-COMPONENT-BASE",
                "component_type": "LuaScript",
                "parameters_json": json.dumps({"ScriptText": "return true"}),
            },
        },
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    assert error["code"] == "CMO_LUA_ERROR"
    assert "component type mismatch" in str(cast(dict[str, JsonValue], error["details"])["reason"])
    evidence = cast(dict[str, JsonValue], error["mutation_not_started"])
    assert evidence["stage"] == "handler_preflight"
    assert evidence["mutation_barrier_written"] is False
    assert evidence["execute_started"] is False
    assert run.api_calls["set_action"] == (
        {
            "mode": "list",
            "description": "ACTION-COMPONENT-BASE",
        },
    )


def test_lua_call_event_component_rename_and_remove_preflight_existence() -> None:
    renamed = _run_lua(
        "lua.call",
        {
            "function": "ScenEdit_SetAction",
            "arguments": {
                "mode": "update",
                "component_id_or_name": "ACTION-COMPONENT-BASE",
                "new_description": "Renamed action",
                "parameters_json": "{}",
            },
        },
    )
    assert renamed.api_calls["set_action"] == (
        {
            "mode": "list",
            "description": "ACTION-COMPONENT-BASE",
        },
        {
            "mode": "update",
            "description": "ACTION-COMPONENT-BASE",
            "newname": "Renamed action",
        },
    )

    removed = _run_lua(
        "lua.call",
        {
            "function": "ScenEdit_SetAction",
            "arguments": {
                "mode": "remove",
                "component_id_or_name": "ACTION-COMPONENT-BASE",
                "parameters_json": "{}",
            },
        },
    )
    assert removed.api_calls["set_action"] == (
        {
            "mode": "list",
            "description": "ACTION-COMPONENT-BASE",
        },
        {
            "mode": "remove",
            "description": "ACTION-COMPONENT-BASE",
        },
    )


@pytest.mark.parametrize("mode", ["update", "remove"])
def test_lua_call_event_component_missing_update_or_remove_fails_before_claim(
    mode: str,
) -> None:
    arguments: dict[str, JsonValue] = {
        "mode": mode,
        "component_id_or_name": "MISSING-ACTION",
        "parameters_json": "{}",
    }
    if mode == "update":
        arguments["new_description"] = "Still missing"
    run = _run_lua(
        "lua.call",
        {
            "function": "ScenEdit_SetAction",
            "arguments": arguments,
        },
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    evidence = cast(dict[str, JsonValue], error["mutation_not_started"])
    assert evidence["stage"] == "handler_preflight"
    assert evidence["mutation_barrier_written"] is False
    assert evidence["execute_started"] is False
    assert run.api_calls["set_action"] == (
        {
            "mode": "list",
            "description": "MISSING-ACTION",
        },
    )


@pytest.mark.parametrize("mode", ["update", "remove"])
def test_lua_call_event_component_managed_update_or_remove_fails_before_claim(
    mode: str,
) -> None:
    arguments: dict[str, JsonValue] = {
        "mode": mode,
        "component_id_or_name": "CMOAgentBridge protected action",
        "parameters_json": "{}",
    }
    if mode == "update":
        arguments["new_description"] = "Renamed action"
    run = _run_lua(
        "lua.call",
        {
            "function": "ScenEdit_SetAction",
            "arguments": arguments,
        },
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    assert error["code"] == "CMO_LUA_ERROR"
    assert "bridge-managed event components cannot be modified" in str(
        cast(dict[str, JsonValue], error["details"])["reason"]
    )
    evidence = cast(dict[str, JsonValue], error["mutation_not_started"])
    assert evidence["stage"] == "handler_preflight"
    assert evidence["mutation_barrier_written"] is False
    assert evidence["execute_started"] is False
    assert run.api_calls["set_action"] == ()


def test_lua_call_event_component_rejects_untrusted_envelope_fields_before_queueing() -> None:
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        _run_lua(
            "lua.call",
            {
                "function": "ScenEdit_SetAction",
                "arguments": {
                    "mode": "add",
                    "component_id_or_name": "Safe action",
                    "component_type": "LuaScript",
                    "parameters_json": json.dumps(
                        {
                            "mode": "remove",
                            "description": "Bridge action",
                            "id": "ACTION-COMPONENT-BASE",
                            "type": "Points",
                            "ScriptText": "return true",
                        }
                    ),
                },
            },
        )


def test_lua_call_event_component_list_failure_is_rejected_before_mutation() -> None:
    run = _run_lua(
        "lua.call",
        {
            "function": "ScenEdit_SetAction",
            "arguments": {
                "mode": "list",
                "component_id_or_name": "Missing action",
            },
        },
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    assert error["code"] == "CMO_LUA_ERROR"
    evidence = cast(dict[str, JsonValue], error["mutation_not_started"])
    assert evidence["stage"] == "handler_preflight"
    assert evidence["mutation_barrier_written"] is False
    assert evidence["execute_started"] is False
    assert run.api_calls["set_action"] == (
        {
            "mode": "list",
            "description": "Missing action",
        },
    )


@pytest.mark.parametrize(
    ("function_name", "call_name", "component_guid", "event_field"),
    [
        ("ScenEdit_SetEventTrigger", "set_event_trigger", "TRIGGER-BASE", "triggers"),
        (
            "ScenEdit_SetEventCondition",
            "set_event_condition",
            "CONDITION-BASE",
            "conditions",
        ),
        (
            "ScenEdit_SetEventAction",
            "set_event_action",
            "ACTION-COMPONENT-BASE",
            "actions",
        ),
    ],
)
def test_lua_call_event_component_link_updates_event_state(
    function_name: str,
    call_name: str,
    component_guid: str,
    event_field: str,
) -> None:
    run = _run_lua(
        "lua.call",
        {
            "function": function_name,
            "arguments": {
                "mode": "add",
                "event_id_or_name": "EVENT-BASE",
                "component_id_or_name": component_guid,
            },
        },
    )

    assert run.api_calls[call_name] == (
        (
            "EVENT-BASE",
            {"mode": "add", "description": component_guid},
        ),
    )
    result = cast(dict[str, JsonValue], run.result)
    event = cast(dict[str, JsonValue], result["data"])
    linked = cast(list[dict[str, JsonValue]], event[event_field])
    assert [item["guid"] for item in linked] == [component_guid]


def test_lua_call_special_action_create_normalizes_script_and_reads_back() -> None:
    run = _run_lua(
        "lua.call",
        {
            "function": "ScenEdit_AddSpecialAction",
            "arguments": {
                "side_guid": "SIDE-BLUE",
                "name": "Launch reserve",
                "description": "Launch the reserve package.",
                "active": True,
                "repeatable": False,
                "script_text": "print('launch')\nreturn true\r",
            },
        },
    )
    expected_script = "print('launch')\r\nreturn true\r\n"

    assert run.api_calls["add_special_action"] == (
        {
            "side": "SIDE-BLUE",
            "ActionNameOrID": "Launch reserve",
            "description": "Launch the reserve package.",
            "IsActive": True,
            "IsRepeatable": False,
            "ScriptText": expected_script,
        },
    )
    result = cast(dict[str, JsonValue], run.result)
    action = cast(dict[str, JsonValue], result["data"])
    assert action["name"] == "Launch reserve"
    assert action["isActive"] is True
    assert action["ScriptText"] == expected_script


def test_lua_call_special_action_update_mutates_existing_state() -> None:
    run = _run_lua(
        "lua.call",
        {
            "function": "ScenEdit_SetSpecialAction",
            "arguments": {
                "side_guid": "SIDE-BLUE",
                "action_id_or_name": "ACTION-BLUE-1",
                "new_name": "Emergency Reserve",
                "description": "Deploy the ready reserve.",
                "active": False,
                "repeatable": True,
                "script_text": "return false\nprint('complete')",
            },
        },
    )
    expected_script = "return false\r\nprint('complete')"

    assert run.api_calls["set_special_action"] == (
        {
            "side": "SIDE-BLUE",
            "ActionNameOrID": "ACTION-BLUE-1",
            "newname": "Emergency Reserve",
            "description": "Deploy the ready reserve.",
            "isActive": False,
            "IsRepeatable": True,
            "ScriptText": expected_script,
        },
    )
    result = cast(dict[str, JsonValue], run.result)
    action = cast(dict[str, JsonValue], result["data"])
    assert action["name"] == "Emergency Reserve"
    assert action["description"] == "Deploy the ready reserve."
    assert action["isActive"] is False
    assert action["IsRepeatable"] is True
    assert action["ScriptText"] == expected_script


def test_lua_call_received_envelope_cannot_select_non_allowlisted_function() -> None:
    run = _run_lua(
        "lua.call",
        {"function": "ScenEdit_GetWeather", "arguments": {}},
        wire_argument_overrides={
            "function": "load",
            "arguments": {"source": "return ScenEdit_DeleteUnit('UNIT-BLUE-1')"},
        },
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    assert error["code"] == "CMO_LUA_ERROR"
    details = cast(dict[str, JsonValue], error["details"])
    assert "lua.call function is not enabled" in str(details["reason"])
    assert run.api_calls["get_weather"] == ()
    assert run.api_calls["delete_unit"] == ()


def test_lua_unit_set_uses_official_descriptor_and_returns_updated_state() -> None:
    run = _run_lua(
        "unit.set",
        {
            "unit_guid": "UNIT-BLUE-1",
            "name": "Alpha Prime",
            "speed": 310,
            "altitude": 4_200,
            "heading": 123,
            "course": [
                {"latitude": 30.5, "longitude": 40.5},
                {"latitude": 31.5, "longitude": 41.5, "altitude": 5_500},
            ],
        },
    )
    result = cast(dict[str, JsonValue], run.result)

    assert run.set_unit_calls == (
        {
            "guid": "UNIT-BLUE-1",
            "newname": "Alpha Prime",
            "speed": 310,
            "altitude": 4_200,
            "heading": 123,
            "course": [
                {"latitude": 30.5, "longitude": 40.5},
                {"latitude": 31.5, "longitude": 41.5, "altitude": 5_500},
            ],
        },
    )
    assert result["unit_guid"] == "UNIT-BLUE-1"
    assert result["name"] == "Alpha Prime"
    assert result["speed"] == 310
    assert result["altitude"] == 4_200
    assert result["heading"] == 123
    assert result["course"] == [
        {"latitude": 30.5, "longitude": 40.5, "altitude": None},
        {"latitude": 31.5, "longitude": 41.5, "altitude": 5_500},
    ]
    assert result["force_speed"] is False
    assert result["obey_emcon"] is True


def test_lua_unit_set_preserves_empty_course_as_an_explicit_clear() -> None:
    run = _run_lua(
        "unit.set",
        {"unit_guid": "UNIT-BLUE-1", "course": []},
    )
    result = cast(dict[str, JsonValue], run.result)

    assert run.set_unit_calls == ({"guid": "UNIT-BLUE-1", "course": []},)
    assert result["unit_guid"] == "UNIT-BLUE-1"
    assert result["name"] == "Alpha One"
    assert result["speed"] == 250
    assert result["altitude"] == 3_000
    assert result["heading"] == 90
    assert result["course"] == []


@pytest.mark.parametrize("escort", [False, True])
def test_lua_unit_assign_mission_uses_positional_api_and_reports_assignment(
    escort: bool,
) -> None:
    run = _run_lua(
        "unit.assign_mission",
        {
            "unit_guid": "UNIT-BLUE-1",
            "mission_guid": "MISSION-BLUE-1",
            "escort": escort,
        },
    )
    result = cast(dict[str, JsonValue], run.result)

    assert run.assign_mission_calls == (("UNIT-BLUE-1", "MISSION-BLUE-1", escort),)
    assert result == {
        "unit_guid": "UNIT-BLUE-1",
        "mission_guid": "MISSION-BLUE-1",
        "escort": escort,
    }


def test_lua_reference_point_list_projects_live_side_wrappers() -> None:
    run = _run_lua(
        "reference_point.list",
        {"side_guid": "SIDE-BLUE", "fields": ["guid", "name", "latitude"]},
    )
    result = cast(dict[str, JsonValue], run.result)
    items = cast(list[dict[str, JsonValue]], result["items"])

    assert items[0] == {"guid": "RP-1", "name": "CAP North", "latitude": 10.0}
    assert [item["guid"] for item in items] == ["RP-1", "RP-2", "RP-3", "RP-4"]


def test_lua_reference_point_add_uses_official_descriptor_and_rereads_actual() -> None:
    run = _run_lua(
        "reference_point.add",
        {
            "side_guid": "SIDE-BLUE",
            "name": "Bridge RP",
            "latitude": 40.0,
            "longitude": 120.0,
        },
    )
    result = cast(dict[str, JsonValue], run.result)

    assert run.api_calls["add_reference_point"] == (
        {
            "side": "SIDE-BLUE",
            "name": "Bridge RP",
            "latitude": 40.0,
            "longitude": 120.0,
        },
    )
    assert result == {
        "guid": "RP-5",
        "name": "Bridge RP",
        "side_guid": "SIDE-BLUE",
        "latitude": 40.125,
        "longitude": 119.875,
        "relative_to_type": None,
        "relative_to_guid": None,
        "relative_bearing_deg": None,
        "relative_distance_nm": None,
        "bearing_type": None,
    }
    assert run.api_calls["get_reference_points"][-1] == {
        "side": "SIDE-BLUE",
        "area": ("RP-5",),
    }


def test_lua_reference_point_update_renames_with_newname_and_rereads() -> None:
    run = _run_lua(
        "reference_point.update",
        {
            "side_guid": "SIDE-BLUE",
            "reference_point_guid": "RP-1",
            "name": "CAP North Updated",
            "latitude": 15.5,
        },
    )
    result = cast(dict[str, JsonValue], run.result)

    assert run.api_calls["set_reference_point"] == (
        {
            "side": "SIDE-BLUE",
            "guid": "RP-1",
            "newname": "CAP North Updated",
            "latitude": 15.5,
        },
    )
    assert result["name"] == "CAP North Updated"
    assert result["latitude"] == 15.5
    assert result["longitude"] == 20.0


def test_lua_relative_reference_point_add_maps_anchor_and_reads_it_back() -> None:
    run = _run_lua(
        "reference_point.add",
        {
            "side_guid": "SIDE-BLUE",
            "name": "Carrier CAP",
            "relative_to_type": "unit",
            "relative_to_guid": "UNIT-BLUE-0",
            "relative_bearing_deg": 135,
            "relative_distance_nm": 45,
            "bearing_type": "rotating",
        },
    )
    result = cast(dict[str, JsonValue], run.result)

    assert run.api_calls["add_reference_point"] == (
        {
            "side": "SIDE-BLUE",
            "name": "Carrier CAP",
            "relativeto": "UNIT-BLUE-0",
            "bearing": 135.0,
            "distance": 45.0,
            "bearingtype": 1,
        },
    )
    assert result["relative_to_type"] == "unit"
    assert result["relative_to_guid"] == "UNIT-BLUE-0"
    assert result["relative_bearing_deg"] == 135.0
    assert result["relative_distance_nm"] == 45.0
    assert result["bearing_type"] == "rotating"


@pytest.mark.parametrize(
    ("location", "expected_descriptor", "expected_position"),
    [
        (
            {"latitude": 30.0, "longitude": 50.0},
            {"latitude": 30.0, "longitude": 50.0},
            (30.25, 49.75),
        ),
        (
            {"base_guid": "UNIT-BLUE-0"},
            {"base": "UNIT-BLUE-0"},
            (11.0, 21.0),
        ),
    ],
)
def test_lua_unit_add_supports_coordinate_or_base_and_rereads_actual(
    location: dict[str, object],
    expected_descriptor: dict[str, object],
    expected_position: tuple[float, float],
) -> None:
    arguments = {
        "side_guid": "SIDE-BLUE",
        "unit_type": "Aircraft",
        "dbid": 9001,
        "name": "Bridge Aircraft",
        "altitude": 2_000,
        "loadout_dbid": 7001,
        **location,
    }
    run = _run_lua("unit.add", arguments)
    result = cast(dict[str, JsonValue], run.result)
    descriptor = cast(dict[str, object], run.api_calls["add_unit"][0])

    assert descriptor == {
        "side": "SIDE-BLUE",
        "type": "Aircraft",
        "dbid": 9001,
        "unitname": "Bridge Aircraft",
        "altitude": 2_000,
        "loadoutid": 7001,
        **expected_descriptor,
    }
    assert (result["latitude"], result["longitude"]) == expected_position
    assert result["unit_guid"] == "UNIT-ADDED-4"


def test_lua_unit_unassign_mission_uses_unassign_and_verifies_empty_assignment() -> None:
    run = _run_lua("unit.unassign_mission", {"unit_guid": "UNIT-BLUE-1"})

    assert run.set_unit_calls == ({"guid": "UNIT-BLUE-1", "unassign": True},)
    assert run.result == {
        "unit_guid": "UNIT-BLUE-1",
        "mission_guid": None,
        "escort": False,
    }


_EDITOR_TARGETS = """
local sides=VP_GetSides()
local blue=sides[2]
blue.rps={{guid="P",name="Point"}}
blue.standardzones={{guid="Z",description="Range"}}
function blue:getstandardzone(guid)
    if guid=="Z" then return self.standardzones[1] end
end
function ScenEdit_DeleteReferencePoint(args)
    assert(args.side=="SIDE-BLUE" and args.guid=="P")
    blue.rps={}
    return true
end
function ScenEdit_RemoveZone(side,kind,descriptor)
    assert(side=="SIDE-BLUE" and kind==-925 and descriptor.description=="Range")
    blue.standardzones={}
    return true
end
"""


@pytest.mark.parametrize(
    ("kind", "target", "name"),
    [
        ("reference_point", "P", "Point"),
        ("standard_zone", "Z", "Range"),
    ],
)
def test_editor_delete_reports_only_the_verified_target(kind: str, target: str, name: str) -> None:
    run = _run_lua(
        "editor_object.delete",
        {"side_guid": "SIDE-BLUE", "target_guid": target, "object_kind": kind},
        fixture_script=_EDITOR_TARGETS,
    )
    assert run.result == {"object_kind": kind, "deleted_name": name, "deleted_guid": target}


def test_editor_delete_rejects_player_before_claim_and_flags_residual_after_claim() -> None:
    refused = _run_lua(
        "editor_object.delete",
        dict(side_guid="SIDE-BLUE", target_guid="SIDE-BLUE", object_kind="side"),
        fixture_script=_EDITOR_TARGETS,
        expect_ok=False,
    )
    error = cast(dict[str, Any], refused.result)
    assert not error["mutation_not_started"]["execute_started"]
    assert "player side" in error["details"]["reason"]
    unchanged = _run_lua(
        "editor_object.delete",
        dict(side_guid="SIDE-BLUE", target_guid="P", object_kind="reference_point"),
        fixture_script=_EDITOR_TARGETS + "function ScenEdit_DeleteReferencePoint() return true end",
        expect_ok=False,
    )
    error = cast(dict[str, Any], unchanged.result)
    assert not error.get("mutation_not_started")
    assert "Target still present" in error["details"]["reason"]


def test_lua_unit_delete_removes_exact_guid_and_returns_deleted_identity() -> None:
    run = _run_lua("unit.delete", {"unit_guid": "UNIT-BLUE-0"})

    assert run.api_calls["delete_unit"] == ("UNIT-BLUE-0",)
    assert run.result == {
        "deleted_guid": "UNIT-BLUE-0",
        "deleted_name": "Bravo Destroyer",
        "object_kind": "unit",
    }


@pytest.mark.parametrize(
    ("operation", "arguments", "delete_call"),
    [
        ("unit.delete", {"unit_guid": "UNIT-BLUE-0"}, "delete_unit"),
        (
            "mission.delete",
            {"side_guid": "SIDE-BLUE", "mission_guid": "MISSION-BLUE-0"},
            "delete_mission",
        ),
    ],
)
@pytest.mark.parametrize("invalid_proof", [None, "F" * 64, "f" * 63, "z" * 64])
def test_lua_delete_rejects_invalid_confirmation_before_calling_cmo(
    operation: str,
    arguments: dict[str, object],
    delete_call: str,
    invalid_proof: object,
) -> None:
    run = _run_lua(
        operation,
        arguments,
        wire_argument_overrides={"confirmation_proof": invalid_proof},
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    assert error["code"] == "CMO_LUA_ERROR"
    assert run.api_calls[delete_call] == ()


@pytest.mark.parametrize(
    ("details", "expected_class", "expected_subtype", "expected_option"),
    [
        (
            {
                "mission_class": "patrol",
                "patrol_type": "aaw",
                "reference_point_guids": ["RP-3", "RP-1", "RP-2"],
            },
            "Patrol",
            "aaw",
            {"type": "aaw", "zone": ("RP-3", "RP-1", "RP-2")},
        ),
        (
            {
                "mission_class": "support",
                "reference_point_guids": ["RP-4", "RP-2"],
            },
            "Support",
            None,
            {"zone": ("RP-4", "RP-2")},
        ),
        (
            {
                "mission_class": "strike",
                "strike_type": "land",
                "target_guids": ["CONTACT-BLUE-0", "CONTACT-BLUE-1"],
            },
            "Strike",
            "land",
            {"type": "land"},
        ),
        (
            {"mission_class": "ferry", "destination_guid": "UNIT-BLUE-0"},
            "Ferry",
            None,
            {"destination": "UNIT-BLUE-0"},
        ),
    ],
)
def test_lua_mission_create_builds_class_options_and_returns_wrapper_state(
    details: dict[str, object],
    expected_class: str,
    expected_subtype: str | None,
    expected_option: dict[str, object],
) -> None:
    run = _run_lua(
        "mission.create",
        {"side_guid": "SIDE-BLUE", "name": "Bridge Mission", "details": details},
    )
    result = cast(dict[str, JsonValue], run.result)

    assert run.api_calls["add_mission"] == (
        ("SIDE-BLUE", "Bridge Mission", expected_class, expected_option),
    )
    assert result == {
        "mission_guid": "MISSION-ADDED-4",
        "name": "Bridge Mission",
        "side_guid": "SIDE-BLUE",
        "mission_class": expected_class.lower(),
        "subtype": expected_subtype,
        "category": "mission",
        "parent_task_pool_guid": None,
        "active": False,
    }
    assert run.api_calls["set_mission"] == (("SIDE-BLUE", "MISSION-ADDED-4", {"isactive": False}),)
    if details["mission_class"] == "strike":
        assert run.api_calls["assign_target"] == (
            (("CONTACT-BLUE-0", "CONTACT-BLUE-1"), "MISSION-ADDED-4"),
        )


def test_lua_mission_create_allows_an_inactive_strike_without_initial_targets() -> None:
    run = _run_lua(
        "mission.create",
        {
            "side_guid": "SIDE-BLUE",
            "name": "Dynamic Strike",
            "details": {"mission_class": "strike", "strike_type": "land"},
        },
    )

    assert run.api_calls["assign_target"] == ()
    assert cast(dict[str, JsonValue], run.result)["active"] is False


@pytest.mark.parametrize(
    ("public_arguments", "wire_overrides", "expected_reason"),
    [
        (
            {
                "side_guid": "SIDE-MISSING",
                "name": "Missing Side",
                "details": {"mission_class": "strike", "strike_type": "land"},
            },
            None,
            "side was not found",
        ),
        (
            {
                "side_guid": "SIDE-BLUE",
                "name": "Bad Category",
                "details": {"mission_class": "strike", "strike_type": "land"},
            },
            {"category": "unknown"},
            "unsupported mission category",
        ),
        (
            {
                "side_guid": "SIDE-BLUE",
                "name": "Missing Zone Point",
                "details": {
                    "mission_class": "patrol",
                    "patrol_type": "aaw",
                    "reference_point_guids": ["RP-1", "RP-2", "RP-MISSING"],
                },
            },
            None,
            "details.reference_point_guids reference point was not found",
        ),
    ],
)
def test_lua_mission_create_rejects_deterministic_errors_before_mutation(
    public_arguments: dict[str, object],
    wire_overrides: dict[str, object] | None,
    expected_reason: str,
) -> None:
    run = _run_lua(
        "mission.create",
        public_arguments,
        wire_argument_overrides=wire_overrides,
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    details = cast(dict[str, JsonValue], error["details"])
    assert expected_reason in str(details["reason"])
    evidence = cast(dict[str, JsonValue], error["mutation_not_started"])
    assert evidence["stage"] == "handler_preflight"
    assert evidence["operation"] == "mission.create"
    assert run.api_calls["add_mission"] == ()


@pytest.mark.parametrize(
    ("public_arguments", "expected_reason"),
    [
        (
            {
                "side_guid": "SIDE-BLUE",
                "name": "Missing Ferry Destination",
                "details": {
                    "mission_class": "ferry",
                    "destination_guid": "UNIT-MISSING",
                },
            },
            "details.destination_guid actual unit was not found",
        ),
        (
            {
                "side_guid": "SIDE-BLUE",
                "name": "Missing Cargo Destination",
                "details": {
                    "mission_class": "cargo",
                    "cargo_subtype": "transfer",
                    "destination_guid": "UNIT-MISSING",
                },
            },
            "details.destination_guid actual unit was not found",
        ),
        (
            {
                "side_guid": "SIDE-BLUE",
                "name": "Missing Parent Pool",
                "category": "package",
                "parent_task_pool_guid": "MISSION-MISSING",
                "details": {
                    "mission_class": "strike",
                    "strike_type": "land",
                },
            },
            "parent_task_pool_guid mission was not found on the selected side",
        ),
        (
            {
                "side_guid": "SIDE-BLUE",
                "name": "Non-Pool Parent",
                "category": "package",
                "parent_task_pool_guid": "MISSION-BLUE-1",
                "details": {
                    "mission_class": "strike",
                    "strike_type": "land",
                },
            },
            "parent_task_pool_guid does not identify a task-pool mission",
        ),
    ],
)
def test_lua_mission_create_rejects_invalid_references_before_mutation(
    public_arguments: dict[str, object],
    expected_reason: str,
) -> None:
    run = _run_lua("mission.create", public_arguments, expect_ok=False)

    error = cast(dict[str, JsonValue], run.result)
    details = cast(dict[str, JsonValue], error["details"])
    assert expected_reason in str(details["reason"])
    evidence = cast(dict[str, JsonValue], error["mutation_not_started"])
    assert evidence["stage"] == "handler_preflight"
    assert evidence["operation"] == "mission.create"
    assert run.api_calls["add_mission"] == ()


@pytest.mark.parametrize(
    ("delete_mode", "delete_diagnostic"),
    [("failure", "boolean(false)"), ("residual", "boolean(true)")],
)
def test_lua_mission_create_reports_an_unverifiable_rollback_when_finalize_fails(
    delete_mode: str,
    delete_diagnostic: str,
) -> None:
    run = _run_lua(
        "mission.create",
        {
            "side_guid": "SIDE-BLUE",
            "name": "Failed Finalize Mission",
            "details": {"mission_class": "strike", "strike_type": "land"},
        },
        mission_create_finalize_failure=True,
        mission_delete_mode=delete_mode,
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    assert error["code"] == "CMO_LUA_ERROR"
    details = cast(dict[str, JsonValue], error["details"])
    reason = str(details["reason"])
    assert "new mission could not be made inactive" in reason
    assert "rollback could not be verified" in reason
    assert f"delete={delete_diagnostic}" in reason
    assert "remaining=table(" in reason
    assert run.api_calls["delete_mission"] == (("SIDE-BLUE", "MISSION-ADDED-4"),)
    assert "MISSION-ADDED-4" in run.mission_target_guids


def test_lua_mission_create_verifies_canonical_target_guids_returned_by_cmo() -> None:
    run = _run_lua(
        "mission.create",
        {
            "side_guid": "SIDE-BLUE",
            "name": "Canonical Target Strike",
            "details": {
                "mission_class": "strike",
                "strike_type": "land",
                "target_guids": ["CONTACT-BLUE-0", "CONTACT-BLUE-1"],
            },
        },
        target_guid_aliases={
            "CONTACT-BLUE-0": "UNIT-RED-0",
            "CONTACT-BLUE-1": "UNIT-RED-1",
        },
    )

    assert cast(dict[str, JsonValue], run.result)["mission_guid"] == "MISSION-ADDED-4"
    assert run.api_calls["assign_target"] == (
        (("CONTACT-BLUE-0", "CONTACT-BLUE-1"), "MISSION-ADDED-4"),
    )


@pytest.mark.parametrize(
    ("category", "parent_guid", "expected_options"),
    [
        ("task_pool", None, {"category": "taskpool", "type": "land"}),
        (
            "package",
            "MISSION-BLUE-0",
            {
                "category": "package",
                "pool": "MISSION-BLUE-0",
                "type": "land",
            },
        ),
    ],
)
def test_lua_mission_create_maps_task_pool_and_package_categories(
    category: str,
    parent_guid: str | None,
    expected_options: dict[str, object],
) -> None:
    arguments: dict[str, object] = {
        "side_guid": "SIDE-BLUE",
        "name": f"Bridge {category}",
        "category": category,
        "details": {
            "mission_class": "strike",
            "strike_type": "land",
            "target_guids": [],
        },
    }
    if parent_guid is not None:
        arguments["parent_task_pool_guid"] = parent_guid
    run = _run_lua(
        "mission.create",
        arguments,
        task_pool_mission_guid=parent_guid,
    )
    result = cast(dict[str, JsonValue], run.result)

    assert run.api_calls["add_mission"] == (
        ("SIDE-BLUE", f"Bridge {category}", "Strike", expected_options),
    )
    assert result["category"] == category
    assert result["parent_task_pool_guid"] == parent_guid


def test_lua_mission_air_refueling_update_maps_and_reads_back_settings() -> None:
    run = _run_lua(
        "mission.air_refueling.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-1",
            "use_refuel_unrep": "Always_IncludingTankersRefuellingTankers",
            "tanker_usage": "mission",
            "launch_without_tankers_in_place": False,
            "tanker_follows_receivers": True,
            "keep_on_mission_without_tankers_in_place": False,
            "tanker_mission_guids": ["MISSION-BLUE-0"],
            "minimum_tankers_total": 2,
            "minimum_tankers_airborne": 1,
            "minimum_tankers_on_station": 1,
            "max_receivers_in_queue_per_tanker": 3,
            "fuel_percent_to_start_looking": 40,
            "tanker_max_distance_nm": 250,
        },
    )
    result = cast(dict[str, JsonValue], run.result)
    _, _, descriptor = cast(
        tuple[object, object, dict[str, object]],
        run.api_calls["set_mission"][0],
    )

    assert descriptor["tankerUsage"] == "Mission"
    assert descriptor["tankerMissionList"] == ("MISSION-BLUE-0",)
    assert descriptor["tankerMinNumber_total"] == 2
    assert descriptor["fuelQtyToStartLookingForTanker_airborne"] == 40.0
    assert result["mission_guid"] == "MISSION-BLUE-1"
    assert result["tanker_usage"] == "mission"
    assert result["tanker_mission_guids"] == ["MISSION-BLUE-0"]
    assert result["minimum_tankers_total"] == 2
    assert result["tanker_max_distance_nm"] == 250.0


def test_lua_mission_air_refueling_rejects_support_only_fields_before_mutation() -> None:
    run = _run_lua(
        "mission.air_refueling.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-1",
            "tanker_one_time": True,
        },
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    evidence = cast(dict[str, JsonValue], error["mutation_not_started"])
    assert evidence["stage"] == "handler_preflight"
    assert evidence["operation"] == "mission.air_refueling.update"
    assert run.api_calls["set_mission"] == ()


def test_lua_mission_air_refueling_rejects_missing_tanker_mission_before_mutation() -> None:
    run = _run_lua(
        "mission.air_refueling.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-1",
            "tanker_usage": "mission",
            "tanker_mission_guids": ["MISSION-MISSING"],
        },
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    details = cast(dict[str, JsonValue], error["details"])
    assert "tanker_mission_guids[1] mission was not found" in str(details["reason"])
    evidence = cast(dict[str, JsonValue], error["mutation_not_started"])
    assert evidence["stage"] == "handler_preflight"
    assert evidence["operation"] == "mission.air_refueling.update"
    assert run.api_calls["set_mission"] == ()


def test_lua_mission_flight_plan_create_uses_tot_and_returns_generated_course() -> None:
    run = _run_lua(
        "mission.flight_plan.create",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-1",
            "date_on_target": "2026/07/16",
            "time_on_target": "12:30:00",
        },
    )
    result = cast(dict[str, JsonValue], run.result)

    assert run.api_calls["create_mission_flight_plan"] == (
        (
            "SIDE-BLUE",
            "MISSION-BLUE-1",
            {"DATEONTARGET": "2026/07/16", "TIMEONTARGET": "12:30:00"},
        ),
    )
    assert result["created_flight_guids"] == ["FLIGHT-1"]
    assert result["verified"] is True
    assert result["time_on_target"] == "12:30:00"
    flights = cast(list[dict[str, JsonValue]], result["flights"])
    assert flights[0]["guid"] == "FLIGHT-1"
    waypoints = cast(list[dict[str, JsonValue]], flights[0]["waypoints"])
    assert waypoints[0]["name"] == "Ingress"
    assert waypoints[0]["desired_altitude_m"] == 9000.0


_REBUILD = """
local m=ScenEdit_GetMission("SIDE-BLUE","MISSION-BLUE-1")
m.flightlist={{guid="OLD",name="Tiger14",course={}}}
function ScenEdit_CreateMissionFlightPlan(side,guid,args)
    m.flightlist={}
    m.TakeOffTime=args.TAKEOFFDATE .. ' ' .. args.TAKEOFFTIME
    return nil
end
"""


@pytest.mark.parametrize("ids", [None, ["OTHER"], ["OLD", "EXTRA"], ["OLD"]])
def test_destructive_regeneration_is_opt_in_and_reports_lost_flights(ids: list[str] | None) -> None:
    args: dict[str, object] = dict(
        side_guid="SIDE-BLUE",
        mission_guid="MISSION-BLUE-1",
        takeoff_date="2023/01/16",
        takeoff_time="12:15:00",
        replace_flight_guids=ids,
    )
    allowed = ids == ["OLD"]
    run = _run_lua("mission.flight_plan.create", args, fixture_script=_REBUILD, expect_ok=allowed)
    result = cast(dict[str, Any], run.result)
    if not allowed:
        assert not result["mutation_not_started"]["execute_started"]
        assert "flight" in result["details"]["reason"].lower()
    else:
        assert result["status"] == "flights_removed" and not result["verified"]
        assert result["created_flight_guids"] == [] and result["removed_flight_guids"] == ["OLD"]
        assert result["takeoff_time"] == "2023/01/16 12:15:00"


@pytest.mark.parametrize("store_schedule", [True, False])
def test_create_flight_plan_nil_does_not_hide_readable_state(store_schedule: bool) -> None:
    run = _run_lua(
        "mission.flight_plan.create",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-1",
            "takeoff_date": "2026/05/22",
            "takeoff_time": "18:30:00",
        },
        fixture_script="""
        function ScenEdit_CreateMissionFlightPlan(side, guid, args)
            local m=ScenEdit_GetMission(side,guid)
            if STORE then m.TakeOffTime=args.TAKEOFFDATE .. ' ' .. args.TAKEOFFTIME end
            return nil
        end
        """.replace("STORE", "true" if store_schedule else "false"),
    )
    result = cast(dict[str, JsonValue], run.result)
    assert result["verified"] is False
    assert result["status"] == "no_new_flights"
    assert result["created_flight_guids"] == []
    if store_schedule:
        assert result["takeoff_time"] == "2026/05/22 18:30:00"


def test_lua_mission_flight_plan_create_rejects_missing_mission_before_mutation() -> None:
    run = _run_lua(
        "mission.flight_plan.create",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-MISSING",
            "date_on_target": "2026/07/16",
            "time_on_target": "12:30:00",
        },
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    evidence = cast(dict[str, JsonValue], error["mutation_not_started"])
    assert evidence["stage"] == "handler_preflight"
    assert evidence["operation"] == "mission.flight_plan.create"
    assert run.api_calls["create_mission_flight_plan"] == ()


def test_lua_mission_delete_removes_exact_guid_and_returns_deleted_identity() -> None:
    run = _run_lua(
        "mission.delete",
        {"side_guid": "SIDE-BLUE", "mission_guid": "MISSION-BLUE-0"},
    )

    assert run.api_calls["delete_mission"] == (("SIDE-BLUE", "MISSION-BLUE-0"),)
    assert run.result == {
        "deleted_guid": "MISSION-BLUE-0",
        "deleted_name": "Blue Strike",
        "object_kind": "mission",
    }


def test_lua_mission_delete_rejects_missing_mission_before_mutation() -> None:
    run = _run_lua(
        "mission.delete",
        {"side_guid": "SIDE-BLUE", "mission_guid": "MISSION-MISSING"},
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    evidence = cast(dict[str, JsonValue], error["mutation_not_started"])
    assert evidence["stage"] == "handler_preflight"
    assert evidence["operation"] == "mission.delete"
    assert run.api_calls["delete_mission"] == ()


def test_lua_mission_delete_lookup_failure_after_delete_is_unverifiable() -> None:
    run = _run_lua(
        "mission.delete",
        {"side_guid": "SIDE-BLUE", "mission_guid": "MISSION-BLUE-0"},
        mission_delete_mode="verify_error",
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    details = cast(dict[str, JsonValue], error["details"])
    assert "mission deletion could not be verified" in str(details["reason"])
    assert "simulated post-delete lookup failure" in str(details["reason"])
    assert error["mutation_not_started"] is None
    assert run.api_calls["delete_mission"] == (("SIDE-BLUE", "MISSION-BLUE-0"),)


def test_lua_mission_update_preserves_zone_order_and_returns_actual_wrapper() -> None:
    run = _run_lua(
        "mission.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-1",
            "active": False,
            "start_time": "2026-07-15T11:00:00Z",
            "end_time": "2026-07-15T13:00:00Z",
            "flight_size": 3,
            "use_flight_size": True,
            "minimum_aircraft_required": 2,
            "on_station": 1,
            "one_third_rule": True,
            "reference_point_guids": ["RP-3", "RP-1", "RP-2"],
            "prosecution_zone_reference_point_guids": ["RP-4", "RP-2"],
        },
    )
    result = cast(dict[str, JsonValue], run.result)

    assert run.api_calls["set_mission"] == (
        (
            "SIDE-BLUE",
            "MISSION-BLUE-1",
            {
                "isactive": False,
                "starttime": "2026-07-15T11:00:00Z",
                "endtime": "2026-07-15T13:00:00Z",
                "FlightSize": 3,
                "UseFlightSize": True,
                "MinAircraftReq": 2,
                "OnStation": 1,
                "OneThirdRule": True,
                "PatrolZone": ("RP-3", "RP-1", "RP-2"),
                "ProsecutionZone": ("RP-4", "RP-2"),
            },
        ),
    )
    assert result["active"] is False
    assert result["flight_size"] == 3
    assert result["use_flight_size"] is True
    assert result["minimum_aircraft_required"] == 2
    assert result["on_station"] == 1
    assert result["reference_point_guids"] == ["RP-3", "RP-1", "RP-2"]
    assert result["prosecution_zone_reference_point_guids"] == ["RP-4", "RP-2"]


@pytest.mark.parametrize(
    ("arguments", "expected_reason"),
    [
        (
            {
                "side_guid": "SIDE-MISSING",
                "mission_guid": "MISSION-BLUE-1",
                "active": False,
            },
            "side was not found",
        ),
        (
            {
                "side_guid": "SIDE-BLUE",
                "mission_guid": "MISSION-MISSING",
                "active": False,
            },
            "mission could not be read back",
        ),
        (
            {
                "side_guid": "SIDE-BLUE",
                "mission_guid": "MISSION-BLUE-0",
                "on_station": 1,
            },
            "only patrol and support missions support on-station requirements",
        ),
        (
            {
                "side_guid": "SIDE-BLUE",
                "mission_guid": "MISSION-BLUE-1",
                "reference_point_guids": ["RP-1", "RP-MISSING"],
            },
            "reference_point_guids reference point was not found: RP-MISSING",
        ),
        (
            {
                "side_guid": "SIDE-BLUE",
                "mission_guid": "MISSION-BLUE-2",
                "destination_guid": "UNIT-MISSING",
            },
            "destination_guid actual unit was not found: UNIT-MISSING",
        ),
    ],
)
def test_lua_mission_update_rejects_deterministic_errors_before_mutation(
    arguments: dict[str, object],
    expected_reason: str,
) -> None:
    run = _run_lua("mission.update", arguments, expect_ok=False)

    error = cast(dict[str, JsonValue], run.result)
    details = cast(dict[str, JsonValue], error["details"])
    assert expected_reason in str(details["reason"])
    evidence = cast(dict[str, JsonValue], error["mutation_not_started"])
    assert evidence["stage"] == "handler_preflight"
    assert evidence["operation"] == "mission.update"
    assert evidence["mutation_barrier_written"] is False
    assert evidence["execute_started"] is False
    assert run.api_calls["set_mission"] == ()


@pytest.mark.parametrize(
    ("mission_guid", "extra_mission_class", "updates", "expected_descriptor"),
    [
        (
            "MISSION-BLUE-1",
            None,
            {
                "loop_type": 2,
                "check_opa": True,
                "check_wwr": False,
                "active_emcon": True,
                "attack_throttle_aircraft": "Full",
                "attack_altitude_aircraft": 1_000,
                "attack_depth_submarine": -50,
            },
            {
                "LoopType": 2,
                "CheckOPA": True,
                "CheckWWR": False,
                "ActiveEMCON": True,
                "AttackThrottleAircraft": "Full",
                "AttackAltitudeAircraft": 1_000,
                "AttackDepthSubmarine": -50,
            },
        ),
        (
            "MISSION-EXTRA",
            "support",
            {
                "loop_type": 1,
                "active_emcon": True,
                "transit_throttle_aircraft": "Cruise",
            },
            {
                "LoopType": 1,
                "ActiveEMCON": True,
                "TransitThrottleAircraft": "Cruise",
            },
        ),
        (
            "MISSION-EXTRA",
            "mine_clearing",
            {"loop_type": 1},
            {"LoopType": 1},
        ),
        (
            "MISSION-EXTRA",
            "ferry",
            {
                "flight_size": 2,
                "use_flight_size": True,
                "minimum_aircraft_required": 1,
            },
            {
                "FlightSize": 2,
                "UseFlightSize": True,
                "MinAircraftReq": 1,
            },
        ),
        (
            "MISSION-EXTRA",
            "mining",
            {
                "flight_size": 2,
                "use_flight_size": True,
                "minimum_aircraft_required": 1,
                "group_size": 2,
                "use_group_size": True,
                "station_altitude_aircraft": 1_500,
            },
            {
                "FlightSize": 2,
                "UseFlightSize": True,
                "MinAircraftReq": 1,
                "GroupSize": 2,
                "UseGroupSize": True,
                "StationAltitudeAircraft": 1_500,
            },
        ),
        (
            "MISSION-BLUE-2",
            None,
            {
                "use_flight_size": True,
                "use_group_size": True,
                "transit_throttle_ship": "Cruise",
                "station_depth_submarine": -50,
            },
            {
                "UseFlightSize": True,
                "UseGroupSize": True,
                "TransitThrottleShip": "Cruise",
                "StationDepthSubmarine": -50,
            },
        ),
    ],
)
def test_lua_mission_update_applies_class_specific_loop_and_emcon_fields(
    mission_guid: str,
    extra_mission_class: str | None,
    updates: dict[str, object],
    expected_descriptor: dict[str, object],
) -> None:
    run = _run_lua(
        "mission.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": mission_guid,
            **updates,
        },
        extra_mission_class=extra_mission_class,
    )

    assert run.api_calls["set_mission"] == (("SIDE-BLUE", mission_guid, expected_descriptor),)


@pytest.mark.parametrize(
    ("mission_guid", "extra_mission_class", "updates", "expected_reason"),
    [
        (
            "MISSION-EXTRA",
            "support",
            {"loop_type": 2},
            "support loop_type must be 0 or 1",
        ),
        (
            "MISSION-BLUE-0",
            None,
            {"loop_type": 0},
            "loop_type is not supported by strike missions",
        ),
        (
            "MISSION-EXTRA",
            "support",
            {"check_opa": True},
            "check_opa requires a patrol mission",
        ),
        (
            "MISSION-BLUE-0",
            None,
            {"check_wwr": True},
            "check_wwr requires a patrol mission",
        ),
        (
            "MISSION-BLUE-0",
            None,
            {"active_emcon": True},
            "active_emcon requires a patrol or support mission",
        ),
        (
            "MISSION-EXTRA",
            "mine_clearing",
            {"active_emcon": True},
            "active_emcon requires a patrol or support mission",
        ),
        (
            "MISSION-BLUE-2",
            None,
            {"flight_size": 2},
            "flight_size is not supported by cargo missions",
        ),
        (
            "MISSION-BLUE-2",
            None,
            {"minimum_aircraft_required": 1},
            "minimum_aircraft_required is not supported by cargo missions",
        ),
        (
            "MISSION-EXTRA",
            "ferry",
            {"group_size": 2},
            "group_size is not supported by ferry missions",
        ),
        (
            "MISSION-EXTRA",
            "ferry",
            {"use_group_size": True},
            "use_group_size is not supported by ferry missions",
        ),
        (
            "MISSION-BLUE-2",
            None,
            {"group_size": 2},
            "group_size is not supported by cargo missions",
        ),
        (
            "MISSION-BLUE-0",
            None,
            {"transit_throttle_aircraft": "Cruise"},
            "transit_throttle_aircraft is not supported by strike missions",
        ),
        (
            "MISSION-EXTRA",
            "ferry",
            {"station_altitude_aircraft": 1_500},
            "station_altitude_aircraft is not supported by ferry missions",
        ),
        (
            "MISSION-BLUE-2",
            None,
            {"attack_throttle_aircraft": "Full"},
            "attack_throttle_aircraft requires a patrol mission",
        ),
        (
            "MISSION-EXTRA",
            "support",
            {"attack_altitude_aircraft": 1_000},
            "attack_altitude_aircraft requires a patrol mission",
        ),
        (
            "MISSION-EXTRA",
            "mining",
            {"attack_depth_submarine": -50},
            "attack_depth_submarine requires a patrol mission",
        ),
    ],
)
def test_lua_mission_update_rejects_class_inapplicable_fields_before_mutation(
    mission_guid: str,
    extra_mission_class: str | None,
    updates: dict[str, object],
    expected_reason: str,
) -> None:
    run = _run_lua(
        "mission.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": mission_guid,
            **updates,
        },
        extra_mission_class=extra_mission_class,
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    details = cast(dict[str, JsonValue], error["details"])
    assert expected_reason in str(details["reason"])
    evidence = cast(dict[str, JsonValue], error["mutation_not_started"])
    assert evidence["stage"] == "handler_preflight"
    assert evidence["operation"] == "mission.update"
    assert run.api_calls["set_mission"] == ()


def test_lua_mission_update_maps_strike_execution_controls_and_verifies_them() -> None:
    run = _run_lua(
        "mission.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-0",
            "flight_size": 4,
            "use_flight_size": True,
            "minimum_aircraft_required": 2,
            "one_time_only": True,
            "preplanned_only": False,
        },
    )

    assert run.api_calls["set_mission"] == (
        (
            "SIDE-BLUE",
            "MISSION-BLUE-0",
            {
                "StrikeFlightSize": 4,
                "StrikeUseFlightSize": True,
                "StrikeMinAircraftReq": 2,
                "StrikeOneTimeOnly": True,
                "StrikePreplan": False,
            },
        ),
    )
    result = cast(dict[str, JsonValue], run.result)
    assert result["flight_size"] == 4
    assert result["use_flight_size"] is True
    assert result["minimum_aircraft_required"] == 2
    assert result["one_time_only"] is True
    assert result["preplanned_only"] is False


@pytest.mark.parametrize(
    "readback_mode",
    ["returned_only", "named_enum", "build_1868_core"],
)
def test_lua_mission_update_verifies_flight_size_across_build_1868_wrapper_shapes(
    readback_mode: str,
) -> None:
    run = _run_lua(
        "mission.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-1",
            "flight_size": 2,
        },
        flight_size_readback_mode=readback_mode,
    )

    assert cast(dict[str, JsonValue], run.result)["flight_size"] == 2


def test_lua_mission_get_reads_build_1868_core_size_values() -> None:
    run = _run_lua(
        "mission.get",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-1",
        },
        flight_size_readback_mode="build_1868_core",
    )

    result = cast(dict[str, JsonValue], run.result)
    assert result["flight_size"] == 2
    assert result["group_size"] == 1


def test_lua_mission_update_verifies_build_1868_core_group_size() -> None:
    run = _run_lua(
        "mission.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-1",
            "group_size": 4,
        },
        flight_size_readback_mode="build_1868_core",
    )

    assert cast(dict[str, JsonValue], run.result)["group_size"] == 4
    # One pre-read plus the fake SetMission implementation's internal lookup;
    # the dispatcher must not issue a third post-write ScenEdit_GetMission call.
    assert run.api_calls["get_mission"] == (
        ("SIDE-BLUE", "MISSION-BLUE-1"),
        ("SIDE-BLUE", "MISSION-BLUE-1"),
    )


@pytest.mark.parametrize(
    "readback_mode",
    ["value_then_code", "name_then_description"],
)
def test_lua_mission_update_skips_unparseable_flight_size_wrapper_fields(
    readback_mode: str,
) -> None:
    run = _run_lua(
        "mission.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-1",
            "flight_size": 2,
        },
        flight_size_readback_mode=readback_mode,
    )

    assert cast(dict[str, JsonValue], run.result)["flight_size"] == 2


def test_lua_mission_update_rejects_unobservable_flight_size_with_diagnostics() -> None:
    run = _run_lua(
        "mission.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-1",
            "flight_size": 2,
        },
        flight_size_readback_mode="missing",
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    assert error["code"] == "CMO_LUA_ERROR"
    details = cast(dict[str, JsonValue], error["details"])
    reason = str(details["reason"])
    assert "flight_size could not be verified" in reason
    assert "requested=number(2)" in reason
    assert "ScenEdit_SetMission.return.__mission.FlightSize.value" in reason


@pytest.mark.parametrize(
    ("operation", "mission", "extra", "values"),
    [
        (
            "mission.update",
            "MISSION-EXTRA",
            "support",
            {
                "transit_altitude_aircraft": ("TransitAltitudeAircraft", 9753.6),
                "station_altitude_aircraft": ("StationAltitudeAircraft", 10972.8),
            },
        ),
        (
            "mission.update",
            "MISSION-BLUE-1",
            None,
            {
                "attack_altitude_aircraft": ("AttackAltitudeAircraft", 34.3),
                "transit_depth_submarine": ("TransitDepthSubmarine", -52.3),
                "station_depth_submarine": ("StationDepthSubmarine", -30.48),
                "attack_depth_submarine": ("AttackDepthSubmarine", -20.7),
            },
        ),
        (
            "mission.update",
            "MISSION-BLUE-0",
            None,
            {
                "strike_min_distance_aircraft": ("StrikeMinDistAircraft", 11.1),
                "strike_max_distance_aircraft": ("StrikeMaxDistAircraft", 99.2),
                "strike_min_distance_ship": ("StrikeMinDistShip", 0.3),
                "strike_max_distance_ship": ("StrikeMaxDistShip", 53.6),
            },
        ),
        (
            "mission.update",
            "MISSION-EXTRA",
            "mining",
            {
                "mine_spacing_m": ("MinesLaidInterval", 32.6),
                "set_spacing_m": ("MinesLaidSetInterval", 502.8),
            },
        ),
        (
            "mission.air_refueling.update",
            "MISSION-BLUE-1",
            None,
            {
                "fuel_percent_to_start_looking": ("fuelQtyToStartLookingForTanker_airborne", 41.7),
                "tanker_max_distance_nm": ("tankerMaxDistance_airborne", 123.4),
            },
        ),
    ],
)
def test_mission_measurements_accept_single_precision_and_preserve_actuals(
    operation: str, mission: str, extra: str | None, values: dict[str, tuple[str, float]]
) -> None:
    supplied = {key: val for key, (_, val) in values.items()}
    returned = {
        field: struct.unpack("f", struct.pack("f", val))[0] for field, val in values.values()
    }
    run = _run_lua(
        operation,
        {"side_guid": "SIDE-BLUE", "mission_guid": mission, **supplied},
        extra_mission_class=extra,
        mission_readback_overrides=returned,
    )
    assert len(run.api_calls["set_mission"]) == 1
    result = cast(dict[str, JsonValue], run.result)
    for key, (field, value) in values.items():
        assert returned[field] != value
        assert result[key] == pytest.approx(returned[field], rel=1e-12)


@pytest.mark.parametrize("observed", [9753.6005859375, 9753.60001, 9754, "9753.6", None])
def test_mission_measurements_reject_other_roundings_and_missing_readback(
    observed: object,
) -> None:
    run = _run_lua(
        "mission.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-1",
            "transit_altitude_aircraft": 9753.6,
        },
        mission_readback_overrides={"TransitAltitudeAircraft": observed},
        expect_ok=False,
    )
    assert "transit_altitude_aircraft did not match" in str(run.result)
    assert len(run.api_calls["set_mission"]) == 1


def test_lua_mission_update_rejects_conflicting_flight_size_readbacks() -> None:
    run = _run_lua(
        "mission.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-1",
            "flight_size": 2,
        },
        flight_size_readback_mode="conflict",
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    details = cast(dict[str, JsonValue], error["details"])
    reason = str(details["reason"])
    assert "flight_size readback mismatch" in reason
    assert "observed=number(4)" in reason
    assert "path=ScenEdit_SetMission.return.__mission.FlightSize.value" in reason
    assert error["mutation_not_started"] is None
    assert len(run.api_calls["set_mission"]) == 1


@pytest.mark.parametrize(
    ("operation", "target_guid", "assigned", "expected_targets"),
    [
        (
            "mission.target.add",
            "CONTACT-BLUE-1",
            True,
            ["CONTACT-BLUE-0", "CONTACT-BLUE-1"],
        ),
        ("mission.target.remove", "CONTACT-BLUE-0", False, []),
    ],
)
def test_lua_mission_target_updates_are_verified_on_strike_wrapper(
    operation: str,
    target_guid: str,
    assigned: bool,
    expected_targets: list[str],
) -> None:
    run = _run_lua(
        operation,
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-0",
            "target_guid": target_guid,
        },
    )

    assert run.result == {
        "mission_guid": "MISSION-BLUE-0",
        "target_guid": target_guid,
        "assigned": assigned,
        "target_guids": expected_targets,
    }


def test_lua_mission_target_add_rejects_non_strike_mission_before_mutation() -> None:
    run = _run_lua(
        "mission.target.add",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-1",
            "target_guid": "CONTACT-BLUE-1",
        },
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    evidence = cast(dict[str, JsonValue], error["mutation_not_started"])
    assert evidence["stage"] == "handler_preflight"
    assert evidence["operation"] == "mission.target.add"
    assert run.api_calls["assign_target"] == ()


def test_lua_mission_target_add_accepts_actual_unit_guid() -> None:
    run = _run_lua(
        "mission.target.add",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-0",
            "target_guid": "UNIT-BLUE-0",
        },
    )

    assert cast(dict[str, JsonValue], run.result)["assigned"] is True
    assert run.api_calls["assign_target"] == ((("UNIT-BLUE-0",), "MISSION-BLUE-0"),)


def test_lua_mission_target_add_rejects_unknown_target_before_mutation() -> None:
    run = _run_lua(
        "mission.target.add",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-0",
            "target_guid": "TARGET-MISSING",
        },
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    evidence = cast(dict[str, JsonValue], error["mutation_not_started"])
    assert evidence["stage"] == "handler_preflight"
    assert evidence["operation"] == "mission.target.add"
    assert run.api_calls["assign_target"] == ()


@pytest.mark.parametrize(
    ("operation", "target_guid", "assigned", "expected_targets"),
    [
        (
            "mission.target.add",
            "CONTACT-BLUE-1",
            True,
            ["UNIT-RED-0", "UNIT-RED-1"],
        ),
        ("mission.target.remove", "CONTACT-BLUE-0", False, []),
    ],
)
def test_lua_mission_target_updates_verify_canonical_guids_returned_by_cmo(
    operation: str,
    target_guid: str,
    assigned: bool,
    expected_targets: list[str],
) -> None:
    run = _run_lua(
        operation,
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-0",
            "target_guid": target_guid,
        },
        target_guid_aliases={
            "CONTACT-BLUE-0": "UNIT-RED-0",
            "CONTACT-BLUE-1": "UNIT-RED-1",
        },
    )

    assert run.result == {
        "mission_guid": "MISSION-BLUE-0",
        "target_guid": target_guid,
        "assigned": assigned,
        "target_guids": expected_targets,
    }


def test_lua_mission_target_remove_rejects_an_unexpected_canonical_guid() -> None:
    run = _run_lua(
        "mission.target.remove",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-0",
            "target_guid": "CONTACT-BLUE-0",
        },
        target_api_return_mode="canonical_not_in_before",
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    assert error["code"] == "CMO_LUA_ERROR"
    details = cast(dict[str, JsonValue], error["details"])
    reason = str(details["reason"])
    assert "mission target removal returned an unexpected canonical GUID" in reason
    assert "expected=CONTACT-BLUE-0" in reason
    assert "canonical=UNIT-RED-NOT-PRESENT" in reason
    assert run.mission_target_guids["MISSION-BLUE-0"] == ("CONTACT-BLUE-0",)


def test_lua_mission_target_remove_rejects_an_unassigned_target_before_mutation() -> None:
    run = _run_lua(
        "mission.target.remove",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-0",
            "target_guid": "CONTACT-BLUE-1",
        },
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    assert error["code"] == "CMO_LUA_ERROR"
    details = cast(dict[str, JsonValue], error["details"])
    assert "mission target was not assigned before removal" in str(details["reason"])
    evidence = cast(dict[str, JsonValue], error["mutation_not_started"])
    assert evidence["stage"] == "handler_preflight"
    assert evidence["mutation_barrier_written"] is False
    assert evidence["execute_started"] is False
    assert run.api_calls["remove_target"] == ()


@pytest.mark.parametrize(
    ("operation", "target_guid", "api_name"),
    [
        ("mission.target.add", "CONTACT-BLUE-1", "ScenEdit_AssignUnitAsTarget"),
        ("mission.target.remove", "CONTACT-BLUE-0", "ScenEdit_RemoveUnitAsTarget"),
    ],
)
def test_lua_mission_target_update_rejects_an_invalid_extra_api_result(
    operation: str,
    target_guid: str,
    api_name: str,
) -> None:
    run = _run_lua(
        operation,
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-0",
            "target_guid": target_guid,
        },
        target_api_return_mode="invalid_extra",
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    assert error["code"] == "CMO_LUA_ERROR"
    details = cast(dict[str, JsonValue], error["details"])
    reason = str(details["reason"])
    assert f"{api_name} returned a non-GUID target" in reason


def test_lua_doctrine_get_normalizes_numeric_and_wrapper_values() -> None:
    run = _run_lua(
        "doctrine.get",
        {"scope": "side", "side_guid": "SIDE-BLUE", "actual": True},
    )

    assert run.result == {
        "scope": "side",
        "target_guid": "SIDE-BLUE",
        "actual": True,
        "weapon_control_air": "Free",
        "weapon_control_surface": "Tight",
        "weapon_control_subsurface": "Hold",
        "weapon_control_land": "Free",
        "nuclear_use": False,
        "refuel_unrep": "Never",
        "engage_opportunity_targets": True,
        "automatic_evasion": True,
        "ignore_plotted_course": False,
        "ignore_emcon_while_under_attack": True,
        "maintain_standoff": False,
        "use_sams_in_anti_surface_mode": True,
        "engaging_ambiguous_targets": 1,
        "fuel_state_planned": "Joker",
        "fuel_state_rtb": 2,
        "weapon_state_planned": "Winchester",
        "weapon_state_rtb": 1,
        "withdraw_on_attack": 2,
        "withdraw_on_damage": 1,
        "withdraw_on_defence": 3,
        "withdraw_on_fuel": 2,
        "bvr_logic": 1,
        "dipping_sonar": 0,
        "use_aip": 2,
        "recharge_on_attack": 30,
        "recharge_on_patrol": 50,
        "radar": "Passive",
        "sonar": "Active",
        "oecm": "Passive",
    }


def test_lua_doctrine_set_uses_official_keys_and_returns_actual_readback() -> None:
    run = _run_lua(
        "doctrine.set",
        {
            "scope": "mission",
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-1",
            "weapon_control_air": "Hold",
            "nuclear_use": True,
            "refuel_unrep": "Always_IncludingTankersRefuellingTankers",
        },
    )
    result = cast(dict[str, JsonValue], run.result)

    assert run.api_calls["set_doctrine"] == (
        (
            "MISSION-BLUE-1",
            {
                "weapon_control_status_air": "Hold",
                "use_nuclear_weapons": True,
                "use_refuel_unrep": 2,
            },
        ),
    )
    assert result["weapon_control_air"] == "Hold"
    assert result["nuclear_use"] is True
    assert result["refuel_unrep"] == "Always_IncludingTankersRefuellingTankers"


@pytest.mark.parametrize(
    ("requested", "native", "effective"),
    [
        ("Always_ExceptTankersRefuellingTankers", 0, "Always_ExceptTankersRefuellingTankers"),
        ("Never", 1, "Never"),
        ("Always_IncludingTankersRefuellingTankers", 2, "Always_IncludingTankersRefuellingTankers"),
        (0, 0, "Always_ExceptTankersRefuellingTankers"),
        (1, 1, "Never"),
        (2, 2, "Always_IncludingTankersRefuellingTankers"),
        ("inherit", "inherit", None),
    ],
)
def test_lua_doctrine_set_sends_refuel_codes_and_preserves_inheritance(
    requested: str | int, native: str | int, effective: str | None
) -> None:
    run = _run_lua(
        "doctrine.set",
        {"scope": "unit", "unit_guid": "UNIT-BLUE-1", "refuel_unrep": requested},
    )
    assert run.api_calls["set_doctrine"] == (("UNIT-BLUE-1", {"use_refuel_unrep": native}),)
    assert cast(dict[str, JsonValue], run.result)["refuel_unrep"] == effective


@pytest.mark.parametrize(
    ("operation", "scope", "selector", "expected_target_guid"),
    [
        ("doctrine.get", "side", {"side_guid": "SIDE-BLUE"}, "SIDE-BLUE"),
        (
            "doctrine.get",
            "unit",
            {"side_guid": "SIDE-BLUE", "unit_guid": "UNIT-BLUE-1"},
            "UNIT-BLUE-1",
        ),
        (
            "doctrine.get",
            "mission",
            {"side_guid": "SIDE-BLUE", "mission_guid": "MISSION-BLUE-1"},
            "MISSION-BLUE-1",
        ),
        ("doctrine.set", "side", {"side_guid": "SIDE-BLUE"}, "SIDE-BLUE"),
        (
            "doctrine.set",
            "unit",
            {"side_guid": "SIDE-BLUE", "unit_guid": "UNIT-BLUE-1"},
            "UNIT-BLUE-1",
        ),
        (
            "doctrine.set",
            "mission",
            {"side_guid": "SIDE-BLUE", "mission_guid": "MISSION-BLUE-1"},
            "MISSION-BLUE-1",
        ),
    ],
)
def test_lua_doctrine_get_and_set_project_the_scope_target_guid(
    operation: str,
    scope: str,
    selector: dict[str, object],
    expected_target_guid: str,
) -> None:
    arguments = {"scope": scope, **selector}
    if operation == "doctrine.get":
        arguments["actual"] = True
    else:
        arguments["weapon_control_air"] = "Hold"

    run = _run_lua(operation, arguments)
    result = cast(dict[str, JsonValue], run.result)

    assert result["scope"] == scope
    assert result["target_guid"] == expected_target_guid


def test_lua_emcon_set_reads_back_transmitters_when_inheritance_is_unobservable() -> None:
    run = _run_lua(
        "emcon.set",
        {
            "scope": "unit",
            "target_guid": "UNIT-BLUE-1",
            "inherit": True,
            "radar": "Active",
            "sonar": "Passive",
        },
    )

    assert run.api_calls["set_emcon"] == (
        ("Unit", "UNIT-BLUE-1", "Inherit;Radar=Active;Sonar=Passive"),
    )
    assert run.result == {
        "scope": "unit",
        "target_guid": "UNIT-BLUE-1",
        "inherit": None,
        "radar": "Active",
        "sonar": "Passive",
        "oecm": "Passive",
    }


def test_lua_emcon_set_resolves_mission_side_before_write_and_readback() -> None:
    run = _run_lua(
        "emcon.set",
        {
            "scope": "mission",
            "target_guid": "MISSION-BLUE-1",
            "radar": "Active",
            "oecm": "Active",
        },
    )

    assert run.api_calls["set_emcon"] == (
        ("Mission", "MISSION-BLUE-1", "Radar=Active;OECM=Active"),
    )
    assert run.api_calls["get_doctrine"] == (
        {
            "target": "MISSION-BLUE-1",
            "side": "SIDE-BLUE",
            "actual": False,
        },
        {
            "target": "MISSION-BLUE-1",
            "side": "SIDE-BLUE",
            "actual": True,
        },
    )
    assert run.result == {
        "scope": "mission",
        "target_guid": "MISSION-BLUE-1",
        "inherit": None,
        "radar": "Active",
        "sonar": "Active",
        "oecm": "Active",
    }


def test_lua_emcon_set_rejects_an_unknown_mission_before_mutation() -> None:
    run = _run_lua(
        "emcon.set",
        {
            "scope": "mission",
            "target_guid": "MISSION-MISSING",
            "radar": "Active",
        },
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    assert error["code"] == "CMO_LUA_ERROR"
    evidence = cast(dict[str, JsonValue], error["mutation_not_started"])
    assert evidence["schema_version"] == 1
    assert evidence["stage"] == "handler_preflight"
    assert evidence["operation"] == "emcon.set"
    assert evidence["mutation_barrier_written"] is False
    assert evidence["execute_started"] is False
    assert run.api_calls["set_emcon"] == ()
    assert run.api_calls["get_doctrine"] == ()


@pytest.mark.parametrize(
    ("code", "expected_multiplier"),
    [(0, 1), (1, 2), (2, 5), (3, 15), (4, 30), (5, 150)],
)
def test_lua_scenario_time_compression_set_uses_code_and_verifies_multiplier_readback(
    code: int,
    expected_multiplier: int,
) -> None:
    run = _run_lua("scenario.time_compression.set", {"code": code})

    assert run.api_calls["set_time_compression"] == (code,)
    assert run.result == {
        "code": code,
        "observed_time_compression": expected_multiplier,
        "accepted": True,
    }


def test_lua_repeated_delivery_executes_handler_and_exports_response_once() -> None:
    dispatcher = render_dispatcher(create_runtime_snapshot()).decode("utf-8")
    assert "CMO_AGENT_BRIDGE_RESPONSE_CACHE" in dispatcher
    assert "CMO_AGENT_BRIDGE_RESPONSE_CACHE =" in dispatcher
    assert "_G.CMO_AGENT_BRIDGE_RESPONSE_CACHE" not in dispatcher
    assert 'rawget(_G, "CMO_AGENT_BRIDGE_RESPONSE_CACHE")' not in dispatcher
    assert 'rawset(_G, "CMO_AGENT_BRIDGE_RESPONSE_CACHE"' not in dispatcher

    run = _run_lua(
        "scenario.time_compression.set",
        {"code": 5},
        repeat_dispatches=20,
    )

    assert run.api_calls["set_time_compression"] == (5,)
    assert len(run.api_calls["export_inst"]) == 1
    assert isinstance(run.result, dict)
    assert run.result["observed_time_compression"] == 150


def test_lua_named_global_cache_does_not_require_g_table() -> None:
    run = _run_lua(
        "scenario.time_compression.set",
        {"code": 4},
        repeat_dispatches=20,
        remove_g_table_before_dispatch=True,
    )

    assert run.api_calls["set_time_compression"] == (4,)
    assert len(run.api_calls["export_inst"]) == 1
    assert isinstance(run.result, dict)
    assert run.result["observed_time_compression"] == 30


def test_lua_delivery_cache_clear_allows_reexecution_and_reuses_export_anchor() -> None:
    run = _run_lua(
        "scenario.time_compression.set",
        {"code": 3},
        repeat_dispatches=2,
        clear_delivery_cache_between_dispatches=True,
    )

    assert run.api_calls["set_time_compression"] == (3, 3)
    assert len(run.api_calls["export_inst"]) == 2
    assert run.api_calls["get_sides"] == (None,)


def test_lua_stale_cached_export_anchor_is_refreshed_and_retried_once() -> None:
    run = _run_lua(
        "scenario.time_compression.set",
        {"code": 3},
        repeat_dispatches=2,
        clear_delivery_cache_between_dispatches=True,
        stale_export_anchor_after_first_success=True,
    )

    assert run.api_calls["set_time_compression"] == (3, 3)
    assert len(run.api_calls["export_inst"]) == 3
    assert run.api_calls["get_sides"] == (None, None)
    assert run.export_units == ("UNIT-BLUE-0",)


def test_lua_export_failure_retries_cached_envelope_without_rerunning_handler() -> None:
    run = _run_lua(
        "scenario.time_compression.set",
        {"code": 2},
        repeat_dispatches=3,
        export_failures_before_success=1,
    )

    assert run.api_calls["set_time_compression"] == (2,)
    assert len(run.api_calls["export_inst"]) == 2
    assert run.api_calls["export_inst"][0] == run.api_calls["export_inst"][1]
    assert isinstance(run.result, dict)
    assert run.result["observed_time_compression"] == 5


def test_lua_zero_export_result_retries_cached_envelope_without_rerunning_handler() -> None:
    run = _run_lua(
        "scenario.time_compression.set",
        {"code": 1},
        repeat_dispatches=3,
        zero_export_results_before_success=1,
    )

    assert run.api_calls["set_time_compression"] == (1,)
    assert len(run.api_calls["export_inst"]) == 2
    assert run.api_calls["export_inst"][0] == run.api_calls["export_inst"][1]
    assert isinstance(run.result, dict)
    assert run.result["observed_time_compression"] == 2


def test_lua_side_posture_get_uses_both_side_guids() -> None:
    run = _run_lua(
        "side.posture.get",
        {"side_a_guid": "SIDE-BLUE", "side_b_guid": "SIDE-RED"},
    )

    assert run.api_calls["get_side_posture"] == (("SIDE-BLUE", "SIDE-RED"),)
    assert run.result == {
        "side_a_guid": "SIDE-BLUE",
        "side_b_guid": "SIDE-RED",
        "posture": "H",
    }


def test_lua_contact_get_projects_detection_emission_and_engagement_details() -> None:
    run = _run_lua(
        "contact.get",
        {"side_guid": "SIDE-BLUE", "contact_guid": "CONTACT-BLUE-1"},
    )
    result = cast(dict[str, JsonValue], run.result)

    assert result["guid"] == "CONTACT-BLUE-1"
    assert result["age_seconds"] == 90
    assert result["area_of_uncertainty"] == [
        {"latitude": 12.4, "longitude": 22.4},
        {"latitude": 12.6, "longitude": 22.6},
    ]
    assert result["detection_by"] == {
        "visual": 30,
        "infrared": 20,
        "radar": 1,
        "esm": 4,
    }
    assert cast(list[dict[str, JsonValue]], result["emissions"])[0]["sensor_dbid"] == 1484
    assert (
        cast(list[dict[str, JsonValue]], result["last_detections"])[0]["detector_guid"]
        == "UNIT-BLUE-1"
    )
    assert cast(list[dict[str, JsonValue]], result["potential_matches"])[0]["subtype"] == 2001
    assert result["bda"] == {
        "fires": "None",
        "flood": "None",
        "structural": "Light",
    }
    assert result["detected_by_side_guid"] == "SIDE-BLUE"
    assert result["observer_side_guid_shared"] == "SIDE-ALLY"
    assert result["targeted_by_unit_guids"] == ["UNIT-BLUE-1"]
    assert result["fired_on_by_unit_guids"] == ["UNIT-BLUE-0"]
    assert result["firing_at_contact_guids"] == ["CONTACT-BLUE-0"]


def test_lua_contact_posture_set_mutates_wrapper_and_returns_detailed_readback() -> None:
    run = _run_lua(
        "contact.posture.set",
        {
            "side_guid": "SIDE-BLUE",
            "contact_guid": "CONTACT-BLUE-1",
            "posture": "H",
        },
    )

    result = cast(dict[str, JsonValue], run.result)
    assert result["guid"] == "CONTACT-BLUE-1"
    assert result["posture"] == "H"
    assert len(run.api_calls["get_contact"]) == 2


def test_lua_contact_weapon_allocations_get_normalizes_official_six_fields() -> None:
    run = _run_lua(
        "contact.weapon_allocations.get",
        {"side_guid": "SIDE-BLUE", "contact_guid": "CONTACT-BLUE-1"},
    )

    assert run.api_calls["weapon_allocation"] == ((None, "CONTACT-BLUE-1", "SIDE-BLUE"),)
    assert run.result == {
        "contact_guid": "CONTACT-BLUE-1",
        "allocations": [
            {
                "shooter_guid": "UNIT-BLUE-1",
                "quantity_assigned": 2,
                "weapon_dbid": 301,
                "weapon_name": "Test AAM",
                "target_guid": "CONTACT-BLUE-1",
                "quantity_fired": 1,
            }
        ],
    }


def test_lua_contact_weapon_allocations_get_normalizes_nil_as_empty() -> None:
    run = _run_lua(
        "contact.weapon_allocations.get",
        {"side_guid": "SIDE-BLUE", "contact_guid": "CONTACT-BLUE-1"},
        weapon_allocation_returns_nil=True,
    )

    assert run.result == {
        "contact_guid": "CONTACT-BLUE-1",
        "allocations": [],
    }


def test_lua_unit_inventory_get_normalizes_sensor_mount_magazine_and_cargo() -> None:
    run = _run_lua("unit.inventory.get", {"unit_guid": "UNIT-BLUE-1"})
    result = cast(dict[str, JsonValue], run.result)

    assert result["unit_guid"] == "UNIT-BLUE-1"
    assert cast(list[dict[str, JsonValue]], result["sensors"])[0] == {
        "guid": "SENSOR-BLUE-1",
        "dbid": 401,
        "name": "Test AESA",
        "max_range_nm": 180,
        "active": False,
        "status": "Operational",
        "role": 2003,
        "type": 2001,
    }
    assert cast(list[dict[str, JsonValue]], result["mounts"])[0]["guid"] == "MOUNT-BLUE-1"
    assert cast(list[dict[str, JsonValue]], result["magazines"])[0]["guid"] == "MAG-BLUE-1"
    assert cast(list[dict[str, JsonValue]], result["cargo"])[0]["guid"] == "CARGO-BLUE-1"
    assert cast(list[dict[str, JsonValue]], result["cargo"])[0]["object_type"] == 2


def test_lua_unit_sensor_set_uses_nested_sensor_descriptor_and_rereads() -> None:
    run = _run_lua(
        "unit.sensor.set",
        {
            "unit_guid": "UNIT-BLUE-1",
            "sensor_guid": "SENSOR-BLUE-1",
            "active": True,
            "obey_emcon": False,
        },
    )

    assert run.set_unit_calls == (
        {
            "guid": "UNIT-BLUE-1",
            "sensors": {
                "sensor_guid": "SENSOR-BLUE-1",
                "sensor_isactive": True,
            },
            "obeyEMCON": False,
        },
    )
    assert run.result == {
        "unit_guid": "UNIT-BLUE-1",
        "sensor_guid": "SENSOR-BLUE-1",
        "active": True,
        "obey_emcon": False,
    }


def test_lua_unit_magazine_adjust_uses_official_descriptor_and_inventory_readback() -> None:
    run = _run_lua(
        "unit.magazine.adjust",
        {
            "unit_guid": "UNIT-BLUE-1",
            "magazine_guid": "MAG-BLUE-1",
            "weapon_dbid": 301,
            "mode": "add",
            "quantity": 3,
            "max_capacity": 20,
            "allow_new": True,
        },
    )

    assert run.api_calls["add_weapon_to_magazine"] == (
        {
            "guid": "UNIT-BLUE-1",
            "mag_guid": "MAG-BLUE-1",
            "wpn_dbid": 301,
            "number": 3,
            "maxcap": 20,
            "new": True,
        },
    )
    magazine = cast(
        list[dict[str, JsonValue]],
        cast(dict[str, JsonValue], run.result)["magazines"],
    )[0]
    assert cast(list[dict[str, JsonValue]], magazine["weapons"])[0]["current"] == 11


def test_lua_unit_mount_reload_adjust_maps_remove_and_addascell() -> None:
    run = _run_lua(
        "unit.mount_reload.adjust",
        {
            "unit_guid": "UNIT-BLUE-1",
            "mount_guid": "MOUNT-BLUE-1",
            "weapon_dbid": 301,
            "mode": "remove",
            "quantity": 1,
            "add_as_cell": False,
        },
    )

    assert run.api_calls["add_reloads_to_unit"] == (
        {
            "guid": "UNIT-BLUE-1",
            "mount_guid": "MOUNT-BLUE-1",
            "wpn_dbid": 301,
            "number": 1,
            "remove": True,
            "addascell": False,
        },
    )
    mount = cast(
        list[dict[str, JsonValue]],
        cast(dict[str, JsonValue], run.result)["mounts"],
    )[0]
    assert cast(list[dict[str, JsonValue]], mount["weapons"])[0]["current"] == 1


def test_lua_unit_cargo_transfer_preserves_guid_and_quantity_dbid_forms() -> None:
    run = _run_lua(
        "unit.cargo.transfer",
        {
            "from_unit_guid": "UNIT-BLUE-1",
            "to_unit_guid": "UNIT-BLUE-0",
            "items": [
                {"cargo_guid": "CARGO-BLUE-1"},
                {"quantity": 3, "dbid": 801},
            ],
        },
    )

    assert run.api_calls["transfer_cargo"] == (
        (
            "UNIT-BLUE-1",
            "UNIT-BLUE-0",
            ("CARGO-BLUE-1", (3, 801)),
        ),
    )
    assert run.result == {
        "from_unit_guid": "UNIT-BLUE-1",
        "to_unit_guid": "UNIT-BLUE-0",
        "command": "transfer",
        "accepted": True,
    }


def test_lua_unit_cargo_unload_uses_unit_guid_and_reports_acceptance() -> None:
    run = _run_lua("unit.cargo.unload", {"unit_guid": "UNIT-BLUE-1"})

    assert run.api_calls["unload_cargo"] == ("UNIT-BLUE-1",)
    assert run.result == {
        "unit_guid": "UNIT-BLUE-1",
        "command": "unload",
        "accepted": True,
    }


def test_lua_unit_set_maps_submarine_navigation_and_manual_controls() -> None:
    run = _run_lua(
        "unit.set",
        {
            "unit_guid": "UNIT-BLUE-2",
            "depth": -120,
            "throttle": "Full",
            "force_speed": True,
            "desired_heading": 225,
            "move_to": True,
            "manual_throttle": 4,
            "manual_speed": 18,
            "manual_altitude": -120,
            "hold_position": True,
            "hold_fire": True,
            "sprint_drift": False,
            "avoid_cavitation": False,
            "obey_emcon": False,
        },
    )

    assert run.set_unit_calls == (
        {
            "guid": "UNIT-BLUE-2",
            "depth": -120,
            "throttle": "Full",
            "forceSpeed": True,
            "desiredHeading": 225,
            "moveto": True,
            "manualthrottle": 4,
            "manualspeed": 18,
            "manualaltitude": -120,
            "holdPosition": True,
            "holdFire": True,
            "sprintDrift": False,
            "avoidcavitation": False,
            "obeyEMCON": False,
        },
    )
    result = cast(dict[str, JsonValue], run.result)
    assert result["depth"] == -120
    assert result["desired_heading"] == 225
    assert result["sprint_drift"] is False
    assert result["avoid_cavitation"] is False
    assert result["obey_emcon"] is False


@pytest.mark.parametrize(
    ("details", "expected_class", "expected_options", "expected_set"),
    [
        (
            {
                "mission_class": "mining",
                "reference_point_guids": ["RP-1", "RP-2", "RP-3"],
            },
            "Mining",
            {"zone": ("RP-1", "RP-2", "RP-3")},
            {"isactive": False},
        ),
        (
            {
                "mission_class": "mine_clearing",
                "reference_point_guids": ["RP-2", "RP-3", "RP-4"],
            },
            "MineClearing",
            {},
            {"isactive": False, "Zone": ("RP-2", "RP-3", "RP-4")},
        ),
        (
            {
                "mission_class": "cargo",
                "cargo_subtype": "transfer",
                "destination_guid": "UNIT-BLUE-0",
            },
            "Cargo",
            {},
            {
                "isactive": False,
                "subtype": "transfer",
                "DestinationUnitID": "UNIT-BLUE-0",
            },
        ),
        (
            {
                "mission_class": "cargo",
                "cargo_subtype": "delivery",
                "reference_point_guids": ["RP-1", "RP-3", "RP-4"],
            },
            "Cargo",
            {"zone": ("RP-1", "RP-3", "RP-4")},
            {"isactive": False, "subtype": "delivery"},
        ),
    ],
)
def test_lua_mission_create_supports_mining_mineclearing_and_cargo(
    details: dict[str, object],
    expected_class: str,
    expected_options: dict[str, object],
    expected_set: dict[str, object],
) -> None:
    run = _run_lua(
        "mission.create",
        {"side_guid": "SIDE-BLUE", "name": "Extended Mission", "details": details},
    )

    assert run.api_calls["add_mission"] == (
        ("SIDE-BLUE", "Extended Mission", expected_class, expected_options),
    )
    assert run.api_calls["set_mission"] == (("SIDE-BLUE", "MISSION-ADDED-4", expected_set),)
    result = cast(dict[str, JsonValue], run.result)
    assert result["mission_guid"] == "MISSION-ADDED-4"
    assert result["active"] is False


@pytest.mark.parametrize(
    ("requested", "observed", "display"),
    [
        ("Hostile", "Hostile: 3", "Hostile: 3"),
        (3, "Hostile: 3", "Hostile: 3"),
        ("Unfriendly", "Unfriendly: 2", "Unfriendly: 2"),
        (0, 0, "0"),
        ("Hostile", _FakeCmoEnumWrapper("Hostile", 3), "Hostile: 3"),
        (3, _FakeCmoEnumWrapper("Hostile", 3), "Hostile: 3"),
    ],
)
def test_strike_trigger_preserves_readback_after_compound_update(
    requested: str | int, observed: object, display: str
) -> None:
    run = _run_lua(
        "mission.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-0",
            "active": False,
            "flight_size": 1,
            "strike_minimum_trigger": requested,
        },
        mission_readback_overrides={"StrikeMinimumTrigger": observed},
    )
    assert len(run.api_calls["set_mission"]) == 1
    result = cast(dict[str, JsonValue], run.result)
    assert result["active"] is False
    assert result["flight_size"] == 1
    assert result["strike_minimum_trigger"] == display


@pytest.mark.parametrize(
    ("requested", "observed"),
    [
        ("Hostile", "Unfriendly: 2"),
        (2, "Hostile: 3"),
        ("Hostile", "Hostile: three"),
        ("Hostile", None),
        ("Hostile", _FakeCmoEnumWrapper("Hostile", 3, display="Hostile: 2")),
    ],
)
def test_strike_trigger_requires_consistent_readback(requested: str | int, observed: object) -> None:
    run = _run_lua(
        "mission.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-0",
            "strike_minimum_trigger": requested,
        },
        mission_readback_overrides={"StrikeMinimumTrigger": observed},
        expect_ok=False,
    )
    assert len(run.api_calls["set_mission"]) == 1
    assert "strike_minimum_trigger did not match" in str(run.result)


@pytest.mark.parametrize("requested", [1, 2, 3, 4, 6, 8, 12])
@pytest.mark.parametrize("decorated", [False, True])
def test_minimum_flights_matches_complete_enum_name(requested: int, decorated: bool) -> None:
    observed = f"Flight_x{requested}"
    if decorated:
        observed += f": {requested}"
    run = _run_lua(
        "mission.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-0",
            "minimum_aircraft_required": requested,
        },
        mission_readback_overrides={"StrikeMinAircraftReq": observed},
    )
    result = cast(dict[str, JsonValue], run.result)
    assert result["minimum_aircraft_required"] == requested


@pytest.mark.parametrize("observed", ["Flight_x10", "Flight_x100: 100", "NotFlight_x1"])
def test_minimum_flights_rejects_partial_match(observed: str) -> None:
    run = _run_lua(
        "mission.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-0",
            "minimum_aircraft_required": 1,
        },
        mission_readback_overrides={"StrikeMinAircraftReq": observed},
        expect_ok=False,
    )
    assert "minimum_aircraft_required did not match" in str(run.result)


def test_lua_mission_update_maps_extended_strike_controls() -> None:
    run = _run_lua(
        "mission.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-0",
            "group_size": 2,
            "use_group_size": True,
            "strike_minimum_trigger": "Hostile",
            "strike_max_flights": 3,
            "strike_auto_planner": True,
            "strike_min_distance_aircraft": 25,
            "strike_max_distance_aircraft": 500,
            "strike_min_distance_ship": 15,
            "strike_max_distance_ship": 300,
            "focus_on_strike": True,
        },
    )

    descriptor = cast(tuple[object, object, dict[str, object]], run.api_calls["set_mission"][0])
    assert descriptor[2] == {
        "StrikeGroupSize": 2,
        "StrikeUseGroupSize": True,
        "StrikeMinimumTrigger": "Hostile",
        "StrikeMax": 3,
        "StrikeAutoPlanner": True,
        "StrikeMinDistAircraft": 25,
        "StrikeMaxDistAircraft": 500,
        "StrikeMinDistShip": 15,
        "StrikeMaxDistShip": 300,
        "FocusOnStrike": True,
    }
    result = cast(dict[str, JsonValue], run.result)
    assert result["group_size"] == 2
    assert result["strike_minimum_trigger"] == "Hostile"
    assert result["focus_on_strike"] is True


@pytest.mark.parametrize(
    ("argument_name", "cmo_field"),
    [
        ("transit_throttle_aircraft", "TransitThrottleAircraft"),
        ("transit_throttle_ship", "TransitThrottleShip"),
        ("transit_throttle_submarine", "TransitThrottleSubmarine"),
        ("station_throttle_aircraft", "StationThrottleAircraft"),
        ("station_throttle_ship", "StationThrottleShip"),
        ("station_throttle_submarine", "StationThrottleSubmarine"),
        ("attack_throttle_aircraft", "AttackThrottleAircraft"),
        ("attack_throttle_ship", "AttackThrottleShip"),
        ("attack_throttle_submarine", "AttackThrottleSubmarine"),
    ],
)
def test_lua_mission_update_accepts_named_cmo_enum_wrappers_for_all_throttles(
    argument_name: str,
    cmo_field: str,
) -> None:
    run = _run_lua(
        "mission.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-1",
            argument_name: "Full",
        },
        wire_argument_overrides={argument_name: "ModeAlpha"},
        mission_readback_overrides={
            cmo_field: _FakeCmoEnumWrapper("ModeAlpha", 73),
        },
    )

    descriptor = cast(tuple[object, object, dict[str, object]], run.api_calls["set_mission"][0])
    assert descriptor[2][cmo_field] == "ModeAlpha"


def test_lua_mission_update_accepts_numeric_cmo_enum_wrapper_value() -> None:
    run = _run_lua(
        "mission.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-1",
            "attack_throttle_aircraft": "Full",
        },
        wire_argument_overrides={"attack_throttle_aircraft": 73},
        mission_readback_overrides={
            "AttackThrottleAircraft": _FakeCmoEnumWrapper("ModeAlpha", 73),
        },
    )

    descriptor = cast(tuple[object, object, dict[str, object]], run.api_calls["set_mission"][0])
    assert descriptor[2]["AttackThrottleAircraft"] == 73.0


@pytest.mark.parametrize("requested", ["ModeAlpha", "ModeAlpha: 73", 73.0])
def test_lua_mission_update_accepts_decorated_plain_cmo_enum_readbacks(
    requested: str | float,
) -> None:
    run = _run_lua(
        "mission.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-1",
            "attack_throttle_aircraft": "Full",
        },
        wire_argument_overrides={"attack_throttle_aircraft": requested},
        mission_readback_overrides={"AttackThrottleAircraft": "ModeAlpha: 73"},
    )

    assert cast(dict[str, JsonValue], run.result)["attack_throttle_aircraft"] == "ModeAlpha: 73"


def test_lua_mission_update_accepts_wrapper_with_opaque_display() -> None:
    _run_lua(
        "mission.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-1",
            "attack_throttle_aircraft": "Full",
        },
        wire_argument_overrides={"attack_throttle_aircraft": "ModeAlpha"},
        mission_readback_overrides={
            "AttackThrottleAircraft": _FakeCmoEnumWrapper(
                "ModeAlpha",
                73,
                display="Command_Core.Throttle: 123456",
            ),
        },
    )


@pytest.mark.parametrize("requested", ["ModeAlpha", 73.0])
def test_lua_mission_update_preserves_exact_plain_throttle_readbacks(
    requested: str | float,
) -> None:
    run = _run_lua(
        "mission.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-1",
            "attack_throttle_aircraft": "Full",
        },
        wire_argument_overrides={"attack_throttle_aircraft": requested},
        mission_readback_overrides={"AttackThrottleAircraft": requested},
    )

    assert cast(dict[str, JsonValue], run.result)["attack_throttle_aircraft"] == requested


@pytest.mark.parametrize(
    ("requested", "observed"),
    [
        ("ModeAlpha", _FakeCmoEnumWrapper("ModeBeta", 73)),
        (74.0, _FakeCmoEnumWrapper("ModeAlpha", 73)),
        (
            "ModeAlpha",
            _FakeCmoEnumWrapper("ModeAlpha", 73, display="ModeAlpha: 74"),
        ),
        (
            "ModeAlpha",
            _FakeCmoEnumWrapper("ModeAlpha", 73, display="ModeBeta: 73"),
        ),
        (
            "ModeAlpha",
            _FakeCmoEnumWrapper("ModeBeta", 73, display="ModeAlpha"),
        ),
        (
            "ModeAlpha",
            _FakeCmoEnumWrapper("ModeAlpha", None, display="ModeAlpha"),
        ),
    ],
)
def test_lua_mission_update_rejects_true_cmo_enum_wrapper_mismatches(
    requested: str | float,
    observed: _FakeCmoEnumWrapper,
) -> None:
    run = _run_lua(
        "mission.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-1",
            "attack_throttle_aircraft": "Full",
        },
        wire_argument_overrides={"attack_throttle_aircraft": requested},
        mission_readback_overrides={"AttackThrottleAircraft": observed},
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    assert error["code"] == "CMO_LUA_ERROR"
    details = cast(dict[str, JsonValue], error["details"])
    reason = str(details["reason"])
    assert "attack_throttle_aircraft" in reason
    assert "readback" in reason


def test_lua_mission_update_keeps_non_enum_strings_strict() -> None:
    run = _run_lua(
        "mission.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-2",
            "destination_guid": "UNIT-BLUE-0",
        },
        mission_readback_overrides={
            "DestinationUnitID": "UNIT-BLUE-0: 73",
        },
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    assert error["code"] == "CMO_LUA_ERROR"
    details = cast(dict[str, JsonValue], error["details"])
    reason = str(details["reason"])
    assert "destination_guid" in reason
    assert "readback" in reason


def test_lua_mission_cargo_update_calls_wrapper_method_and_rereads() -> None:
    run = _run_lua(
        "mission.cargo.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-2",
            "action": "assign",
            "cargo_kind": "object",
            "object_type": 2,
            "dbid": 802,
            "cargo_guid": "CARGO-BLUE-2",
        },
    )

    result = cast(dict[str, JsonValue], run.result)
    assert result["mission_guid"] == "MISSION-BLUE-2"
    assert result["action"] == "assign"
    assert cast(list[dict[str, JsonValue]], result["assigned_cargo"])[-1] == {
        "object_type": 2,
        "dbid": 802,
        "guid": "CARGO-BLUE-2",
        "quantity": 1,
    }


@pytest.mark.parametrize("mode", ["no_op_nil", "no_op_truthy"])
def test_lua_mission_cargo_update_rejects_wrapper_noop_after_readback(
    mode: str,
) -> None:
    run = _run_lua(
        "mission.cargo.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-2",
            "action": "assign",
            "cargo_kind": "object",
            "object_type": 2,
            "dbid": 802,
            "cargo_guid": "CARGO-BLUE-2",
        },
        mission_cargo_update_mode=mode,
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    details = cast(dict[str, JsonValue], error["details"])
    assert "addAssignedCargo readback mismatch" in str(details["reason"])
    assert error["mutation_not_started"] is None


def test_lua_mission_cargo_update_rejects_absent_object_before_mutation() -> None:
    run = _run_lua(
        "mission.cargo.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-2",
            "action": "unassign",
            "cargo_kind": "object",
            "object_type": 2,
            "dbid": 802,
            "cargo_guid": "CARGO-BLUE-2",
        },
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    evidence = cast(dict[str, JsonValue], error["mutation_not_started"])
    assert evidence["stage"] == "handler_preflight"
    assert "does not contain the requested object" in str(
        cast(dict[str, JsonValue], error["details"])["reason"]
    )


def test_lua_mission_cargo_update_verifies_mount_quantity_delta() -> None:
    run = _run_lua(
        "mission.cargo.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-2",
            "action": "assign",
            "cargo_kind": "mount",
            "dbid": 901,
            "quantity": 3,
        },
    )

    result = cast(dict[str, JsonValue], run.result)
    matching = [
        item
        for item in cast(list[dict[str, JsonValue]], result["assigned_cargo"])
        if item["dbid"] == 901
    ]
    assert matching == [{"object_type": 1, "dbid": 901, "guid": None, "quantity": 3}]


def test_lua_mission_cargo_update_rejects_non_cargo_mission_before_mutation() -> None:
    run = _run_lua(
        "mission.cargo.update",
        {
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-1",
            "action": "assign",
            "cargo_kind": "object",
            "object_type": 2,
            "dbid": 802,
            "cargo_guid": "CARGO-BLUE-2",
        },
        expect_ok=False,
    )

    error = cast(dict[str, JsonValue], run.result)
    evidence = cast(dict[str, JsonValue], error["mutation_not_started"])
    assert evidence["stage"] == "handler_preflight"
    assert evidence["operation"] == "mission.cargo.update"


def test_lua_doctrine_set_maps_extended_fields_and_returns_readback() -> None:
    run = _run_lua(
        "doctrine.set",
        {
            "scope": "unit",
            "side_guid": "SIDE-BLUE",
            "unit_guid": "UNIT-BLUE-1",
            "engage_opportunity_targets": False,
            "automatic_evasion": False,
            "maintain_standoff": True,
            "bvr_logic": 2,
            "recharge_on_patrol": 80,
        },
    )

    assert run.api_calls["set_doctrine"] == (
        (
            "UNIT-BLUE-1",
            {
                "engage_opportunity_targets": False,
                "automatic_evasion": False,
                "maintain_standoff": True,
                "bvr_logic": 2,
                "recharge_on_patrol": 80,
            },
        ),
    )
    result = cast(dict[str, JsonValue], run.result)
    assert result["engage_opportunity_targets"] is False
    assert result["automatic_evasion"] is False
    assert result["maintain_standoff"] is True
    assert result["bvr_logic"] == 2
    assert result["recharge_on_patrol"] == 80


def test_lua_doctrine_set_preserves_inherit_for_boolean_fields() -> None:
    run = _run_lua(
        "doctrine.set",
        {
            "scope": "unit",
            "side_guid": "SIDE-BLUE",
            "unit_guid": "UNIT-BLUE-1",
            "maintain_standoff": "inherit",
        },
    )

    assert run.api_calls["set_doctrine"] == (("UNIT-BLUE-1", {"maintain_standoff": "inherit"}),)
    assert cast(dict[str, JsonValue], run.result).get("maintain_standoff") is None


def test_lua_doctrine_wra_get_uses_weapon_id_and_normalizes_entries() -> None:
    run = _run_lua(
        "doctrine.wra.get",
        {
            "scope": "unit",
            "side_guid": "SIDE-BLUE",
            "unit_guid": "UNIT-BLUE-1",
            "target_type": "Aircraft",
            "weapon_dbid": 301,
            "full_wra": True,
        },
    )

    assert run.api_calls["get_doctrine_wra"] == (
        {
            "side": "SIDE-BLUE",
            "guid": "UNIT-BLUE-1",
            "target_type": "Aircraft",
            "weapon_id": 301,
            "full_wra": True,
        },
    )
    assert run.result == {
        "scope": "unit",
        "target_guid": "UNIT-BLUE-1",
        "level": "Unit",
        "target_type": 2001,
        "entries": [
            {
                "weapon_dbid": 301,
                "weapon_name": "Test AAM",
                "weapons_per_salvo": 2,
                "shooters_per_salvo": 1,
                "firing_range": "75ofmax",
                "self_defence_range": "Max",
            }
        ],
    }


@pytest.mark.parametrize(
    "operation", ["doctrine.get", "doctrine.set", "doctrine.wra.get", "doctrine.wra.set"]
)
@pytest.mark.parametrize("with_null_side", [False, True])
def test_lua_unit_doctrine_guid_only_omits_side_in_all_selectors(
    operation: str, with_null_side: bool
) -> None:
    arguments: dict[str, object] = {"scope": "unit", "unit_guid": "UNIT-BLUE-1"}
    if with_null_side:
        arguments["side_guid"] = None
    if "wra" in operation:
        arguments.update({"target_type": "Aircraft", "weapon_dbid": 301})
        if operation.endswith("set"):
            arguments.update(
                {
                    "weapons_per_salvo": "max",
                    "shooters_per_salvo": 2,
                    "firing_range": 90,
                    "self_defence_range": "inherit",
                }
            )
        else:
            arguments["full_wra"] = True
    elif operation.endswith("set"):
        arguments["weapon_control_air"] = "Hold"
    run = _run_lua(operation, arguments)
    result = cast(dict[str, JsonValue], run.result)
    assert result["target_guid"] == "UNIT-BLUE-1"
    if "wra" in operation:
        for selector in run.api_calls["get_doctrine_wra"]:
            assert "side" not in cast(dict[str, object], selector)
        if operation.endswith("set"):
            write = cast(tuple[dict[str, object], object], run.api_calls["set_doctrine_wra"][0])
            assert "side" not in write[0]
            assert write[0]["guid"] == "UNIT-BLUE-1"
    else:
        for call in run.api_calls["get_doctrine"]:
            assert cast(dict[str, object], call)["side"] is None


def test_lua_doctrine_wra_get_normalizes_documented_nil_as_empty_result() -> None:
    run = _run_lua(
        "doctrine.wra.get",
        {
            "scope": "side",
            "side_guid": "SIDE-BLUE",
            "target_type": "NoMatch",
            "full_wra": True,
        },
    )

    assert run.api_calls["get_doctrine_wra"] == (
        {
            "side": "SIDE-BLUE",
            "target_type": "NoMatch",
            "full_wra": True,
        },
    )
    assert run.result == {
        "scope": "side",
        "target_guid": "SIDE-BLUE",
        "level": "side",
        "target_type": "NoMatch",
        "entries": [],
    }


def test_lua_doctrine_wra_get_reads_header_and_nested_settings() -> None:
    run = _run_lua(
        "doctrine.wra.get",
        {
            "scope": "side",
            "side_guid": "SIDE-BLUE",
            "contact_guid": "CONTACT-BLUE-1",
            "weapon_dbid": 903,
            "full_wra": True,
        },
        fixture_script="""
        ScenEdit_GetDoctrineWRA = function()
            return {LEVEL="SIDE", TARGET_TYPE={value__=3100}, WEAPON_DBID=903,
                    WEAPON_NAME="Test weapon", WRA={QTY_SALVO=3, SHOOTER_SALVO=0,
                    FIRING_RANGE="Max", SELF_DEFENCE=-1.0}}
        end
        """,
    )
    assert run.result == {
        "scope": "side",
        "target_guid": "SIDE-BLUE",
        "level": "SIDE",
        "target_type": 3100,
        "entries": [
            {
                "weapon_dbid": 903,
                "weapon_name": "Test weapon",
                "weapons_per_salvo": 3,
                "shooters_per_salvo": 0,
                "firing_range": "Max",
                "self_defence_range": -1,
            }
        ],
    }


def test_lua_doctrine_wra_header_without_settings_does_not_imply_a_rule() -> None:
    run = _run_lua(
        "doctrine.wra.get",
        {
            "scope": "side",
            "side_guid": "SIDE-BLUE",
            "contact_guid": "CONTACT-BLUE-1",
            "weapon_dbid": 903,
            "full_wra": True,
        },
        fixture_script="""
        ScenEdit_GetDoctrineWRA = function()
            return {LEVEL="SIDE", TARGET_TYPE={value__=3100}, WEAPON_DBID=903,
                    WEAPON_NAME="Test weapon"}
        end
        """,
    )
    result = cast(dict[str, JsonValue], run.result)
    assert result["target_type"] == 3100
    assert result["entries"] == [{"weapon_dbid": 903, "weapon_name": "Test weapon"}]


def test_lua_doctrine_wra_get_does_not_treat_positions_as_weapon_ids() -> None:
    run = _run_lua(
        "doctrine.wra.get",
        {"scope": "unit", "unit_guid": "UNIT-BLUE-1", "target_type": 2001},
        fixture_script="""
        ScenEdit_GetDoctrineWRA = function()
            return {WRA_77={QTY_SALVO=1}, wra_42={weapon_name="Test", qty_salvo=2},
                    [1]={QTY_SALVO=12}, note_7={QTY_SALVO=10}, [3]={WEAPON_DBID=51,
                    WRA={QTY_SALVO=0}}}
        end
        """,
    )
    result = cast(dict[str, JsonValue], run.result)
    entries = cast(list[dict[str, JsonValue]], result["entries"])
    assert [(e["weapon_dbid"], e["weapons_per_salvo"]) for e in entries] == [
        (42, 2),
        (51, 0),
        (77, 1),
    ]


def test_lua_doctrine_wra_set_uses_ordered_array_and_complete_setter_result() -> None:
    run = _run_lua(
        "doctrine.wra.set",
        {
            "scope": "mission",
            "side_guid": "SIDE-BLUE",
            "mission_guid": "MISSION-BLUE-1",
            "contact_guid": "CONTACT-BLUE-1",
            "weapon_dbid": 301,
            "weapons_per_salvo": "max",
            "shooters_per_salvo": 2,
            "firing_range": 90,
            "self_defence_range": "inherit",
        },
    )

    assert run.api_calls["set_doctrine_wra"] == (
        (
            {
                "side": "SIDE-BLUE",
                "mission": "MISSION-BLUE-1",
                "contact_id": "CONTACT-BLUE-1",
                "weapon_dbid": 301,
            },
            ("max", 2, 90, "inherit"),
        ),
    )
    assert not run.api_calls.get("get_doctrine_wra")
    result = cast(dict[str, JsonValue], run.result)
    entry = cast(list[dict[str, JsonValue]], result["entries"])[0]
    assert entry["weapons_per_salvo"] == "max"
    assert entry["shooters_per_salvo"] == 2
    assert entry["firing_range"] == 90
    assert entry["self_defence_range"] == "inherit"


@pytest.mark.parametrize(
    "response",
    [
        "true",
        "{}",
        "{WEAPON_DBID=301, WRA={QTY_SALVO=8}}",
        "{WEAPON_DBID=909, WRA={QTY_SALVO=1, SHOOTER_SALVO=1, FIRING_RANGE=1, SELF_DEFENCE=1}}",
    ],
)
def test_lua_doctrine_wra_set_falls_back_to_one_read_not_an_input_echo(response: str) -> None:
    run = _run_lua(
        "doctrine.wra.set",
        {
            "scope": "unit",
            "unit_guid": "UNIT-BLUE-1",
            "target_type": 2001,
            "weapon_dbid": 301,
            "weapons_per_salvo": 3,
            "shooters_per_salvo": 1,
            "firing_range": 30,
            "self_defence_range": "none",
        },
        fixture_script=f"ScenEdit_SetDoctrineWRA = function() return {response} end",
    )
    assert len(run.api_calls["get_doctrine_wra"]) == 1
    result = cast(dict[str, Any], run.result)
    assert result["entries"][0]["weapon_dbid"] == 301
    assert result["entries"][0]["weapons_per_salvo"] == 2


def test_lua_special_action_list_all_sides_omits_script_text() -> None:
    run = _run_lua("special_action.list", {})

    assert run.api_calls["get_special_action"] == ({"mode": "list"},)
    assert run.result == {
        "items": [
            {
                "guid": "ACTION-BLUE-1",
                "name": "Emergency Reinforcement",
                "description": "Deploy reserve aircraft",
                "active": True,
                "repeatable": False,
            }
        ]
    }


@pytest.mark.parametrize(
    "special_action_execute_effect",
    ["none", "delete", "rename"],
)
def test_lua_special_action_execute_uses_preflight_snapshot_without_post_read(
    special_action_execute_effect: str,
) -> None:
    run = _run_lua(
        "special_action.execute",
        {"side_guid": "SIDE-BLUE", "action_guid": "ACTION-BLUE-1"},
        special_action_execute_effect=special_action_execute_effect,
    )

    assert run.api_calls["execute_special_action"] == ("ACTION-BLUE-1",)
    assert run.api_calls["get_special_action"] == (
        {"side": "SIDE-BLUE", "ActionNameOrID": "ACTION-BLUE-1"},
    )
    assert run.result == {
        "action_guid": "ACTION-BLUE-1",
        "name": "Emergency Reinforcement",
        "accepted": True,
        "active": True,
        "repeatable": False,
    }
