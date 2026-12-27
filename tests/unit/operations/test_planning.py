"""Reject invalid planning requests before the durable queue sees them."""

from typing import Any

import pytest
from pydantic import ValidationError

from cmo_agent_bridge.operations import planning as p


@pytest.mark.parametrize(
    ("model", "args"),
    [
        (p.OperationSetArgs, {"side_guid": "S"}),
        (p.OperationSetArgs, {"side_guid": "S", "h_hour": "2025/02/29 01:02:03"}),
        (
            p.MissionPlannerSetArgs,
            {"side_guid": "S", "mission_guid": "M", "after_mission_guids": ["m"]},
        ),
        (
            p.MissionPlannerSetArgs,
            {"side_guid": "S", "mission_guid": "M", "after_mission_guids": ["A", "a"]},
        ),
        (
            p.MissionPlannerSetArgs,
            {
                "side_guid": "S",
                "mission_guid": "M",
                "after_mission_guids": [],
                "prerequisites_enabled": True,
            },
        ),
        (
            p.UnitQueueSetArgs,
            {"unit_guid": "U", "mission_guids": ["M1", "M2"], "allow_multi_mission": False},
        ),
        (p.UnitQueueSetArgs, {"unit_guid": "U", "mission_guids": ["M1", "m1"]}),
        (p.UnitInitialSetArgs, {"unit_guid": "U", "latitude": 12}),
        (p.UnitInitialSetArgs, {"unit_guid": "U", "latitude": 91, "longitude": 60}),
        (p.UnitHostArgs, {"unit_guid": "U", "parent_guid": "u", "mode": "assign_base"}),
        (p.EditorFieldsArgs, {"target": "flight", "side_guid": "S", "object_guid": "M"}),
        (p.EditorFieldsArgs, {"target": "scenario", "object_guid": "M"}),
        (p.ZoneUpdateArgs, {"side_guid": "S", "kind": "standard", "zone_guid": "Z"}),
    ],
)
def test_invalid_patches(model: type[p.Contract], args: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        model.model_validate(args)


@pytest.mark.parametrize(
    "options",
    [
        {"action": "delete", "index": 1},
        {"action": "delete", "index": 0, "waypoint_guid": "P"},
        {"action": "insert_before", "index": 1, "waypoint_guid": "P", "latitude": 6},
        {"action": "refresh", "index": 1, "waypoint_guid": "P"},
        {"action": "refresh", "name": "Renamed"},
    ],
)
def test_waypoint_action_must_be_unambiguous(options: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        p.FlightWaypointEditArgs(side_guid="S", mission_guid="M", flight_guid="F", **options)


def test_zone_type_and_vertex_contracts() -> None:
    vertices = [p.ZoneVertex(name=str(n), latitude=n % 2, longitude=n) for n in range(3)]
    common: dict[str, Any] = dict(side_guid="S", name="Z", kind="standard", vertices=vertices)
    assert p.ZoneAddArgs(**common).active is False
    for change in (
        {"mark_as": "H"},
        {"affects": ["aircraft"]},
        {"vertices": [*vertices[:2], vertices[0]]},
    ):
        with pytest.raises(ValidationError):
            p.ZoneAddArgs.model_validate({**common, **change})
