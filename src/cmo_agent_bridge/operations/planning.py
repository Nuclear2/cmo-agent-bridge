"""Typed scenario editor and Operation Planner input/readback contracts."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


Id = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=250)]
Phase = Literal["auto", "completed", "active", "on_hold", "none"]
Hour = Annotated[str, StringConstraints(pattern=r"^\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2}$")]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)


class OperationGetArgs(Contract):
    side_guid: Id


class OperationSetArgs(OperationGetArgs):
    h_hour: Hour | None = None
    l_hour: Hour | None = None
    relative: bool | None = None
    h_hour_mission_guid: Id | None = None
    l_hour_mission_guid: Id | None = None

    @model_validator(mode="after")
    def validate_patch(self) -> Self:
        if not self.model_dump(exclude_none=True, exclude={"side_guid"}):
            raise ValueError("Specify a clock or anchor to update")
        for time in (self.h_hour, self.l_hour):
            if time:
                datetime.strptime(time, "%Y/%m/%d %H:%M:%S")
        return self


class MissionPlannerSetArgs(OperationGetArgs):
    mission_guid: Id
    operation_name: Label | None = None
    phase: Phase | None = None
    priority_weight: int | None = Field(default=None, ge=0, le=2147483647)
    start_offset_seconds: int | None = Field(default=None, ge=-2147483648, le=2147483647)
    start_time_enabled: bool | None = None
    after_mission_guids: list[Id] | None = Field(default=None, max_length=64)
    prerequisites_enabled: bool | None = None
    prerequisites_operator: Literal["and", "or"] | None = None
    complete_after_seconds: int | None = Field(default=None, ge=0, le=2147483647)
    completion_enabled: bool | None = None

    @model_validator(mode="after")
    def validate_dependencies(self) -> Self:
        if not self.model_dump(exclude_none=True, exclude={"side_guid", "mission_guid"}):
            raise ValueError("Specify one or more planner fields")
        values = self.after_mission_guids
        if values is not None:
            keys = {v.casefold() for v in values}
            if self.mission_guid.casefold() in keys or len(keys) != len(values):
                raise ValueError(
                    "Dependencies must be unique and cannot include the mission itself"
                )
            if not keys and self.prerequisites_enabled:
                raise ValueError("Cannot enable an explicitly empty prerequisite list")
        return self


class UnitQueueGetArgs(Contract):
    unit_guid: Id


class UnitQueueSetArgs(UnitQueueGetArgs):
    mission_guids: list[Id] = Field(max_length=64)
    allow_multi_mission: bool = True

    @model_validator(mode="after")
    def validate_queue(self) -> Self:
        if len({v.casefold() for v in self.mission_guids}) != len(self.mission_guids):
            raise ValueError("Mission GUIDs must be unique")
        if len(self.mission_guids) > 1 and not self.allow_multi_mission:
            raise ValueError("Multiple missions require allow_multi_mission")
        return self


class PlannerMission(Contract):
    mission_guid: str
    name: str
    operation_name: str | None
    phase: str | None
    priority_weight: int | None
    start_offset_seconds: int | None
    start_time_enabled: bool | None
    after_mission_guids: list[str] | None
    prerequisites_enabled: bool | None
    prerequisites_operator: str | None
    complete_after_seconds: int | None
    completion_enabled: bool | None


class OperationResult(Contract):
    side_guid: str
    available: bool
    h_hour: str | None
    l_hour: str | None
    relative: bool | None
    h_hour_mission_guid: str | None
    l_hour_mission_guid: str | None
    missions: list[PlannerMission]
    truncated: bool


class UnitQueueResult(Contract):
    unit_guid: str
    allow_multi_mission: bool | None
    mission_guids: list[str] | None


class PlannerEditResult(Contract):
    verified: bool
    status: Literal["verified", "unsupported", "unverified", "rejected"]
    detail: str
    operation: OperationResult | None = None
    mission: PlannerMission | None = None
    unit: UnitQueueResult | None = None


class EditorFieldsArgs(Contract):
    target: Literal["scenario", "side", "operation", "mission", "unit", "flight"]
    side_guid: Id | None = None
    object_guid: Id | None = None
    flight_guid: Id | None = None

    @model_validator(mode="after")
    def require_selectors(self) -> Self:
        if (self.target in {"side", "operation", "mission", "flight"}) != bool(self.side_guid):
            raise ValueError("Only side, operation, mission or flight needs side_guid")
        if (self.target in {"mission", "unit", "flight"}) != bool(self.object_guid):
            raise ValueError("Supply object_guid for a unit or a mission (also for flight)")
        if (self.target == "flight") != bool(self.flight_guid):
            raise ValueError("Only flight requires flight_guid")
        return self


class EditorFieldsResult(Contract):
    target: str
    supported: bool
    fields: list[str]
    truncated: bool


ZoneKind = Literal["no_navigation", "exclusion", "standard"]
AffectedType = Literal["ship", "aircraft", "submarine", "facility"]
Latitude = Annotated[float, Field(ge=-90, le=90)]
Longitude = Annotated[float, Field(ge=-180, le=180)]


class ZoneVertex(Contract):
    name: Label
    latitude: Latitude
    longitude: Longitude


class ZoneListArgs(OperationGetArgs):
    kind: ZoneKind


class ZoneAddArgs(ZoneListArgs):
    name: Label
    vertices: list[ZoneVertex] = Field(min_length=3, max_length=64)
    active: bool = False
    locked: bool | None = None
    affects: list[AffectedType] | None = Field(default=None, min_length=1, max_length=4)
    mark_as: Literal["H", "U", "N", "F"] | None = None

    @model_validator(mode="after")
    def validate_zone(self) -> Self:
        if len({p.name.casefold() for p in self.vertices}) != len(self.vertices):
            raise ValueError("Zone vertex names must be unique")
        if len({(p.latitude, p.longitude) for p in self.vertices}) < 3:
            raise ValueError("Provide at least three distinct positions")
        if self.mark_as and self.kind != "exclusion":
            raise ValueError("Only exclusion zones set a posture")
        if self.kind == "standard" and self.affects:
            raise ValueError("Standard zones do not restrict unit classes")
        if self.affects and len(set(self.affects)) != len(self.affects):
            raise ValueError("Do not repeat affected unit classes")
        return self


class ZoneUpdateArgs(ZoneListArgs):
    zone_guid: Id
    active: bool | None = None
    locked: bool | None = None
    rename: Label | None = None

    @model_validator(mode="after")
    def require_change(self) -> Self:
        if self.active is None and self.locked is None and self.rename is None:
            raise ValueError("Specify active, locked or rename")
        return self


class ZoneRecord(Contract):
    guid: str
    name: str
    kind: ZoneKind
    active: bool | None
    locked: bool | None
    point_guids: list[str] | None
    affects: list[str] | None = None
    mark_as: str | None = None


class ZoneListResult(Contract):
    side_guid: str
    items: list[ZoneRecord]
    truncated: bool


class ZoneEditResult(Contract):
    verified: bool
    status: str
    detail: str
    zone: ZoneRecord | None = None


class UnitEditorGetArgs(Contract):
    unit_guid: Id


class UnitInitialSetArgs(UnitEditorGetArgs):
    latitude: Latitude | None = None
    longitude: Longitude | None = None
    heading: float | None = Field(default=None, ge=0, le=360)
    auto_detectable: bool | None = None
    ready_minutes: int | None = Field(default=None, ge=0, le=525600)

    @model_validator(mode="after")
    def validate_location(self) -> Self:
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("Specify latitude and longitude together")
        if not self.model_dump(exclude={"unit_guid"}, exclude_none=True):
            raise ValueError("Specify an initial state change")
        return self


class UnitHostArgs(UnitEditorGetArgs):
    parent_guid: Id
    mode: Literal["assign_base", "move_to_host"]

    @model_validator(mode="after")
    def different_parent(self) -> Self:
        if self.parent_guid.casefold() == self.unit_guid.casefold():
            raise ValueError("A unit cannot host itself")
        return self


class FormationSetArgs(UnitEditorGetArgs):
    bearing_deg: float = Field(ge=0, le=360)
    bearing_type: Literal["fixed", "rotating"]
    distance_nm: float = Field(ge=0)
    sprint_drift: bool = False


class FormationStation(Contract):
    guid: str
    bearing_deg: float | None
    bearing_type: str | None
    distance_nm: float | None
    sprint_drift: bool | None


class FormationResult(Contract):
    group_guid: str
    name: str | None
    lead_guid: str | None
    members: list[FormationStation]


class UnitEditorResult(Contract):
    unit_guid: str
    latitude: float | None
    longitude: float | None
    heading: float | None
    ready_seconds: float | None
    auto_detectable: bool | None
    base_guid: str | None
    group_guid: str | None
    formation: FormationStation | None


class UnitEditResult(Contract):
    verified: bool
    status: str
    detail: str
    unit: UnitEditorResult | None = None


class FlightWaypointEditArgs(OperationGetArgs):
    mission_guid: Id
    flight_guid: Id
    action: Literal["insert_before", "delete", "refresh"]
    index: int | None = Field(default=None, ge=1)
    waypoint_guid: Id | None = None
    latitude: Latitude | None = None
    longitude: Longitude | None = None
    name: Label | None = None

    @model_validator(mode="after")
    def validate_edit(self) -> Self:
        if (self.action == "refresh") != (self.index is None) or (self.index is None) != (
            self.waypoint_guid is None
        ):
            raise ValueError(
                "Supply both 1-based index and waypoint_guid for insert_before or delete; neither for refresh"
            )
        if self.action == "insert_before":
            if self.latitude is None or self.longitude is None:
                raise ValueError("Insertion needs a position")
        elif self.latitude is not None or self.longitude is not None or self.name is not None:
            raise ValueError("Only insertion takes a position and name")
        return self


class FlightWaypointEditResult(Contract):
    verified: bool
    status: str
    detail: str
    flight_guid: str
    previous_count: int
    current_count: int | None
