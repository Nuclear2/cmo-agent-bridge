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
    include_unit_status: bool = False
    summary_only: bool = False
    unit_offset: int = Field(default=0, ge=0)
    unit_limit: int = Field(default=32, ge=1, le=32)

    @model_validator(mode="after")
    def distinct(self) -> Self:
        if self.summary_only and (
            self.unit_guids or self.include_unit_status or self.unit_offset or self.unit_limit != 32
        ):
            raise ValueError("Mission summaries do not take individual units or detail pages")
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


class UnitFuelResult(Contract):
    type_code: int
    name: str
    current: float
    max: float
    percent: float | None


class UnitReadiness(Contract):
    ready_time_seconds: float | None
    airborne_time_seconds: float | None
    fuels: list[UnitFuelResult] = Field(
        description="Per-tank readings. Multiple rows can share a fuel type. Empty means unreported."
    )


class _UnitState(Contract):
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
    in_area: bool | None


class UnitStatusDetails(Contract):
    altitude: float | None
    speed: float | None
    heading: float | None
    mission_name: str | None
    loadout_dbid: int | None
    readiness: UnitReadiness


class ObservedUnit(_UnitState):
    guid: str
    ready_seconds: float | None
    status: UnitStatusDetails | None = Field(default=None, exclude_if=lambda v: v is None)


class UnitSnapshot(_UnitState, UnitStatusDetails):
    """Batch-compatible unit fields plus group, damage and area evidence."""

    unit_guid: str

    @classmethod
    def from_observed(cls, unit: ObservedUnit) -> Self:
        if unit.status is None:
            raise ValueError("Missing requested unit status")
        values = unit.model_dump(exclude={"guid", "ready_seconds", "status"})
        # The existing batch uses empty text for unavailable CMO state labels.
        # Normalize only the public snapshot; keep nullable evidence for comparisons.
        for field in ("condition", "unit_state", "fuel_state", "weapon_state"):
            values[field] = values[field] or ""
        return cls(unit_guid=unit.guid, **values, **unit.status.model_dump())


class UnitFlag(Contract):
    unit_guid: str
    reasons: list[
        Literal["unavailable", "damaged", "low_fuel", "fuel_state", "weapon_state", "rtb"]
    ]


class FuelBands(Contract):
    below_25: int
    from_25_to_50: int
    at_least_50: int
    unknown: int


class MissionMetrics(Contract):
    """One Lua callback. Counts cover observed non-group members unless noted."""

    phase: str | None = Field(description="Operation Planner phase, not a victory assessment.")
    complete: bool = Field(description="Roster was fully resolved, not mission completion.")
    observed: int
    groups: int
    operating: int
    operating_unknown: int
    operating_in_area: int | None = Field(
        description="CMO inArea for operating members. Unknown or a support track: null."
    )
    returning: int = Field(description="Operating members with a reported RTB state.")
    readying: int
    ready_timer_positive: int
    damaged: int
    damage_unknown: int
    fuel_percent: FuelBands
    fuel_states: dict[str, int]
    weapon_states: dict[str, int]
    attention: list[UnitFlag]
    attention_omitted: int


class ObservedMission(Contract):
    guid: str
    name: str
    mission_class: str
    active: bool | None
    assignment_entries: int | None = Field(
        description="Raw CMO UnitList length, including group containers; use progress.assigned for members."
    )
    summary: MissionMetrics | None = Field(default=None, exclude_if=lambda v: v is None)
    assigned_unit_guids: list[str] | None = None
    flight_count: int | None = None
    flight_size: int | None = None
    use_flight_size: bool | None = None
    minimum_aircraft_required: int | Literal["all"] | None = None
    on_station: int | None = None
    takeoff_time: str | None = None
    time_on_target: str | None = None
    area: list[list[float]] | None = None
    track: list[list[float]] | None = Field(
        default=None,
        exclude_if=lambda v: v is None,
        description="Ordered [latitude, longitude] support points, not a coverage area.",
    )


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
    summary_groups: int | None = Field(default=None, exclude_if=lambda v: v is None)
    next_unit_offset: int | None
