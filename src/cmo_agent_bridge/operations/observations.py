"""A single player-visible poll, shared by execution, changes and bounded watches."""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import Field, StringConstraints, model_validator

from cmo_agent_bridge.operations.planning import Contract

WorkflowId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=96)]


class ObservationArgs(Contract):
    mission_guids: list[WorkflowId] = Field(default_factory=list, max_length=8)
    unit_guids: list[WorkflowId] = Field(default_factory=list, max_length=32)
    include_contacts: bool = True
    unit_offset: int = Field(default=0, ge=0)
    unit_limit: int = Field(default=32, ge=1, le=32)

    @model_validator(mode="after")
    def distinct(self) -> Self:
        for ids in (self.mission_guids, self.unit_guids):
            if len({item.casefold() for item in ids}) != len(ids):
                raise ValueError("Duplicate observation IDs")
        return self


class ObservedContact(Contract):
    guid: str
    name: str
    type: str
    classification: str | None
    posture: str | None
    latitude: float | None
    longitude: float | None


class ObservedUnit(Contract):
    guid: str
    name: str
    type: str
    mission_guid: str | None
    group_guid: str | None = None
    operating: bool | None
    condition: str | None
    unit_state: str | None
    fuel_state: str | None
    weapon_state: str | None
    latitude: float | None
    longitude: float | None
    damage_points: float | None
    damage_percent: float | None
    fires: str | None
    flood: str | None
    ready_seconds: float | None
    in_area: bool | None


class ObservedMission(Contract):
    guid: str
    name: str
    mission_class: str
    active: bool | None
    assignment_entries: int | None = Field(
        description="Raw CMO UnitList length, including group containers; use progress.assigned for members."
    )
    assigned_unit_guids: list[str] | None = None
    flight_count: int | None = None
    flight_size: int | None = None
    use_flight_size: bool | None = None
    minimum_aircraft_required: int | Literal["all"] | None = None
    on_station: int | None = None
    takeoff_time: str | None = None
    time_on_target: str | None = None
    area: list[list[float]] | None = None


class ObservationResult(Contract):
    scenario_guid: str
    run_id: str
    activation_id: str
    side_guid: str
    side_name: str
    time_seconds: float | None
    score: int | None
    contacts: list[ObservedContact]
    missions: list[ObservedMission]
    units: list[ObservedUnit]
    missing_mission_guids: list[str]
    missing_unit_guids: list[str]
    truncated: list[str]
    unavailable: list[str]
    unit_count: int
    next_unit_offset: int | None
