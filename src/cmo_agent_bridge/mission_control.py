"""Read-only summaries over a player-scoped observation, and static plan previews."""

from __future__ import annotations

from collections import Counter, OrderedDict
from typing import Literal, TypeAlias
from uuid import uuid4

from pydantic import Field

from cmo_agent_bridge.errors import BridgeError, ErrorCode
from cmo_agent_bridge.operations.models import PlanApplyArgs
from cmo_agent_bridge.operations.observations import (
    MissionMetrics,
    ObservationArgs,
    ObservationResult,
    ObservedMission,
    ObservedUnit,
    UnitSnapshot,
)
from cmo_agent_bridge.operations.planning import Contract


class MissionPreview(Contract):
    id: str
    name: str
    new_point_names: list[str]
    assignments: int
    minimum_aircraft_if_fixed: int | None
    after: list[str]
    generate_flight: bool
    activate: bool


class PlanPreview(Contract):
    source: Literal["local_validation"] = "local_validation"
    checked_live_objects: Literal[False] = False
    missions: list[MissionPreview]
    allow_reassignment: bool
    warnings: list[str]


def preview_plan(plan: PlanApplyArgs) -> PlanPreview:
    rows: list[MissionPreview] = []
    warnings: list[str] = []
    for mission in plan.missions:
        count = len(mission.assigned_units)
        threshold = (
            mission.flight_size * mission.minimum_aircraft_required
            if mission.use_flight_size
            and mission.flight_size
            and mission.minimum_aircraft_required is not None
            else None
        )
        if threshold and threshold > count:
            warnings.append(f"{mission.id}: fixed launch threshold {threshold} > {count} assigned")
        if mission.on_station and mission.on_station > count:
            warnings.append(f"{mission.id}: requested on_station exceeds assigned units")
        if mission.active and not count:
            warnings.append(f"{mission.id}: activation requested with no assigned units")
        rows.append(
            MissionPreview(
                id=mission.id,
                name=mission.name or mission.id,
                new_point_names=mission.new_point_names(),
                assignments=count,
                minimum_aircraft_if_fixed=threshold,
                after=mission.after,
                generate_flight=mission.flight_plan is not None,
                activate=mission.active,
            )
        )
    return PlanPreview(missions=rows, allow_reassignment=plan.allow_reassignment, warnings=warnings)


class MissionProgress(Contract):
    mission_guid: str
    name: str
    active: bool | None
    assigned: int | None = Field(
        description="Non-group members, or null for incomplete pages or unresolved groups."
    )
    group_guids: list[str]
    observed: int
    operating: int
    not_operating: int
    operating_unknown: int
    ready_timer_positive: int
    requested_on_station: int | None
    operating_in_area: int | None
    coverage_basis: Literal["unit_in_area", "polygon_estimate", "unknown"]
    complete: bool
    conditions: dict[str, int]
    flight_count: int | None
    notes: list[str]


class ExecutionReport(Contract):
    side_guid: str
    time_seconds: float | None
    mission: ObservedMission
    progress: MissionProgress
    units: list[ObservedUnit]
    missing_unit_guids: list[str]
    next_unit_offset: int | None
    truncated: list[str]
    unavailable: list[str]


def _inside(unit: ObservedUnit, area: list[list[float]] | None) -> bool | None:
    """Local approximation only; unwrap successive longitudes at the date line."""
    if unit.in_area is not None:
        return unit.in_area
    if unit.latitude is None or unit.longitude is None or not area or len(area) < 3:
        return None
    if any(len(pair) != 2 for pair in area):
        return None
    y, x = unit.latitude, unit.longitude
    last_y, last_x = area[-1]
    x = last_x + (x - last_x + 180) % 360 - 180
    inside = False
    for lat, lon in area:
        lon = last_x + (lon - last_x + 180) % 360 - 180
        if (lat > y) != (last_y > y) and x < (last_x - lon) * (y - lat) / (last_y - lat) + lon:
            inside = not inside
        last_y, last_x = lat, lon
    return inside


def progress(mission: ObservedMission, sample: ObservationResult) -> MissionProgress:
    ids = set(mission.assigned_unit_guids or [])
    entries = [u for u in sample.units if u.guid in ids]
    groups = [u.guid for u in entries if u.type.casefold() == "group"]
    members = [u for u in entries if u.type and u.type.casefold() != "group"]
    unresolved = set(groups).difference(u.group_guid for u in members if u.group_guid)
    complete = (
        mission.assignment_entries == len(entries) == len(members) + len(groups) and not unresolved
    )
    operating = [u for u in members if u.operating]
    stopped = sum(u.operating is False for u in members)
    unknown = len(members) - len(operating) - stopped
    locations = [_inside(u, mission.area) for u in operating]
    coverage: int | None = None
    basis: Literal["unit_in_area", "polygon_estimate", "unknown"] = "unknown"
    if complete and not unknown and None not in locations and (mission.area or locations):
        coverage = sum(value is True for value in locations)
        basis = "polygon_estimate" if any(u.in_area is None for u in operating) else "unit_in_area"
    notes: list[str] = []
    if mission.mission_class == "support":
        notes.append("Support follows a track. Area coverage does not measure time on station.")
    if groups:
        notes.append("Group containers are listed separately and excluded from member counts.")
    if not complete:
        notes.append("Partial member list. Counts cover observed units only.")
    if mission.active and complete and not operating and not unknown:
        notes.append("Active with no operating members at this sample.")
    if mission.flight_count == 0 and (mission.takeoff_time or mission.time_on_target):
        notes.append("Schedule observed but no flights listed.")
    if (
        mission.active
        and mission.on_station
        and coverage is not None
        and coverage < mission.on_station
    ):
        notes.append("Fewer units operating inside the area than requested; not proof of failure.")
    if (
        mission.use_flight_size
        and mission.flight_size
        and isinstance(mission.minimum_aircraft_required, int)
        and complete
        and len(members) < mission.flight_size * mission.minimum_aircraft_required
    ):
        notes.append("Assigned count below the configured fixed-flight minimum.")
    return MissionProgress(
        mission_guid=mission.guid,
        name=mission.name,
        active=mission.active,
        assigned=len(members) if complete else None,
        group_guids=groups,
        observed=len(members),
        operating=len(operating),
        not_operating=stopped,
        operating_unknown=unknown,
        ready_timer_positive=sum((u.ready_seconds or 0) > 0 for u in members),
        requested_on_station=mission.on_station,
        operating_in_area=coverage,
        coverage_basis=basis,
        complete=complete,
        flight_count=mission.flight_count,
        conditions=dict(Counter(u.condition or "unknown" for u in members)),
        notes=notes,
    )


def execution_report(sample: ObservationResult, guid: str) -> ExecutionReport:
    mission = next((m for m in sample.missions if m.guid == guid), None)
    if mission is None:
        raise BridgeError(
            ErrorCode.NOT_FOUND,
            "Mission unavailable on current player side",
            {"mission_guid": guid, "unavailable": sample.unavailable},
        )
    return ExecutionReport(
        side_guid=sample.side_guid,
        time_seconds=sample.time_seconds,
        mission=mission,
        progress=progress(mission, sample),
        units=sample.units,
        missing_unit_guids=sample.missing_unit_guids,
        next_unit_offset=sample.next_unit_offset,
        truncated=sample.truncated,
        unavailable=sample.unavailable,
    )


EventKind: TypeAlias = Literal[
    "new_contact",
    "contact_lost",
    "contact_changed",
    "mission_added",
    "mission_removed",
    "mission_status_changed",
    "unit_started",
    "unit_stopped",
    "unit_status_changed",
    "unit_damaged",
    "score_changed",
    "coverage_changed",
]
EventValue: TypeAlias = str | int | float | bool | list[str] | None
SignalKind: TypeAlias = Literal[
    "contact_entered", "coverage_below", "operating_below", "mission_completed"
]


class Change(Contract):
    type: EventKind | SignalKind
    guid: str
    name: str
    before: dict[str, EventValue] = Field(default_factory=dict)
    after: dict[str, EventValue] = Field(default_factory=dict)


class MissionSummary(MissionMetrics):
    mission_guid: str
    name: str
    mission_class: str
    active: bool | None
    requested_on_station: int | None
    assigned: int | None = Field(
        description="Individual members excluding groups; null if incomplete."
    )


class ContactSummary(Contract):
    complete: bool
    by_type: dict[str, int]
    by_posture: dict[str, int]


def mission_summaries(sample: ObservationResult) -> list[MissionSummary]:
    return [
        MissionSummary(
            mission_guid=m.guid,
            name=m.name,
            mission_class=m.mission_class,
            active=m.active,
            requested_on_station=m.on_station,
            assigned=m.summary.observed if m.summary.complete else None,
            **m.summary.model_dump(),
        )
        for m in sample.missions
        if m.summary is not None
    ]


class SituationDelta(Contract):
    cursor: str
    baseline: bool
    scenario_guid: str
    side_guid: str
    side_name: str
    from_seconds: float | None
    time_seconds: float | None
    score: int | None
    contacts_seen: int
    missions_seen: int
    units_seen: int
    groups_seen: int
    unit_status: list[UnitSnapshot] | None = Field(default=None, exclude_if=lambda v: v is None)
    mission_progress: list[MissionProgress]
    mission_summaries: list[MissionSummary] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    contact_summary: ContactSummary | None = Field(default=None, exclude_if=lambda v: v is None)
    changes: list[Change]
    change_count: int
    truncated: list[str]
    unavailable: list[str]
    missing_unit_guids: list[str]
    missing_mission_guids: list[str]
    omitted_unit_guids: list[str] = Field(
        default_factory=list,
        description="Known focused IDs outside this sample's page or byte budget, not missing units.",
    )


def compare(old: ObservationResult, new: ObservationResult) -> list[Change]:
    if (old.scenario_guid, old.side_guid, old.run_id) != (
        new.scenario_guid,
        new.side_guid,
        new.run_id,
    ) or (
        old.time_seconds is not None
        and new.time_seconds is not None
        and new.time_seconds < old.time_seconds
    ):
        raise BridgeError(
            ErrorCode.SCENARIO_CHANGED,
            "Observation belongs to another player, run or time. Start a new baseline.",
        )
    changes: list[Change] = []

    def changed(
        kind: EventKind,
        guid: str,
        name: str,
        before: dict[str, EventValue],
        after: dict[str, EventValue],
    ) -> None:
        keys = [
            k
            for k, v in after.items()
            if k in before
            and before[k] != v
            # No assigned mission has a real null GUID, unlike unknown sensor/status data.
            and (k == "mission_guid" or (v is not None and before[k] is not None))
        ]
        if keys:
            changes.append(
                Change(
                    type=kind,
                    guid=guid,
                    name=name,
                    before={k: before[k] for k in keys},
                    after={k: after[k] for k in keys},
                )
            )

    def complete(sample: ObservationResult, section: str) -> bool:
        return section not in sample.truncated and section not in sample.unavailable

    changed(
        "score_changed", new.side_guid, new.side_name, {"score": old.score}, {"score": new.score}
    )
    previous_contacts = {c.guid: c for c in old.contacts}
    current_contacts = {c.guid: c for c in new.contacts}
    for c in new.contacts:
        previous = previous_contacts.get(c.guid)
        if previous is not None:
            changed(
                "contact_changed",
                c.guid,
                c.name,
                previous.model_dump(exclude={"latitude", "longitude"}),
                c.model_dump(exclude={"latitude", "longitude"}),
            )
        elif complete(old, "contacts"):
            changes.append(
                Change(type="new_contact", guid=c.guid, name=c.name, after=c.model_dump())
            )
    if complete(new, "contacts"):
        for c in old.contacts:
            if c.guid not in current_contacts:
                changes.append(
                    Change(type="contact_lost", guid=c.guid, name=c.name, before=c.model_dump())
                )

    def settings(row: ObservedMission) -> dict[str, EventValue]:
        fields = row.model_dump(exclude={"area", "track", "summary"})
        if row.summary:
            fields["phase"] = row.summary.phase
        return fields

    previous_missions = {m.guid: m for m in old.missions}
    current_missions = {m.guid: m for m in new.missions}
    for m in new.missions:
        prior = previous_missions.get(m.guid)
        if prior is not None:
            changed(
                "mission_status_changed",
                m.guid,
                m.name,
                settings(prior),
                settings(m),
            )
            if prior.summary and m.summary:
                a, b = prior.summary, m.summary
            elif prior.assigned_unit_guids is not None and m.assigned_unit_guids is not None:
                a, b = progress(prior, old), progress(m, new)
            else:
                continue
            if a.complete and b.complete and not (a.operating_unknown or b.operating_unknown):
                changed(
                    "coverage_changed",
                    m.guid,
                    m.name,
                    {"operating": a.operating, "operating_in_area": a.operating_in_area},
                    {"operating": b.operating, "operating_in_area": b.operating_in_area},
                )
        elif complete(old, "missions"):
            changes.append(
                Change(
                    type="mission_added",
                    guid=m.guid,
                    name=m.name,
                    after={"active": m.active, "assignment_entries": m.assignment_entries},
                )
            )
    if complete(new, "missions"):
        for m in old.missions:
            if m.guid not in current_missions:
                changes.append(Change(type="mission_removed", guid=m.guid, name=m.name))
    previous_units = {u.guid: u for u in old.units}
    for u in new.units:
        prev = previous_units.get(u.guid)
        # Group containers can appear alongside all four aircraft of one flight.
        # The group must not produce a fifth start or damage notification.
        if prev is None or u.type.casefold() == "group":
            continue
        if prev.operating is not None and u.operating is not None and prev.operating != u.operating:
            changes.append(
                Change(
                    type="unit_started" if u.operating else "unit_stopped",
                    guid=u.guid,
                    name=u.name,
                    before={"operating": prev.operating},
                    after={"operating": u.operating},
                )
            )
        damage = (
            u.damage_percent is not None
            and prev.damage_percent is not None
            and u.damage_percent > prev.damage_percent
        ) or (
            u.damage_points is not None
            and prev.damage_points is not None
            and u.damage_points < prev.damage_points
        )
        keys = {
            "name",
            "type",
            "condition",
            "unit_state",
            "mission_guid",
            "fuel_state",
            "weapon_state",
            "fires",
            "flood",
            "in_area",
        }
        health = {"damage_percent", "damage_points"}
        if damage:
            changed(
                "unit_damaged",
                u.guid,
                u.name,
                prev.model_dump(include=health),
                u.model_dump(include=health),
            )
        else:
            keys.update(health)
        changed(
            "unit_status_changed",
            u.guid,
            u.name,
            prev.model_dump(include=keys),
            u.model_dump(include=keys),
        )
    return changes


class Observations:
    """Small immutable checkpoints per MCP server. Never mix filters or loaded runs."""

    def __init__(self) -> None:
        self._samples: OrderedDict[str, tuple[ObservationArgs, ObservationResult]] = OrderedDict()

    def resolve(
        self,
        cursor: str | None,
        missions: list[str] | None,
        units: list[str] | None,
        *,
        summary_only: bool | None = None,
    ) -> tuple[ObservationArgs, ObservationResult | None]:
        if cursor is None:
            return ObservationArgs(
                mission_guids=missions or [],
                unit_guids=units or [],
                summary_only=bool(summary_only),
            ), None
        if cursor not in self._samples:
            raise BridgeError(
                ErrorCode.INVALID_ARGUMENT,
                "Unknown or expired observation cursor. Omit it for a new baseline.",
            )
        scope, before = self._samples[cursor]
        if summary_only is not None and summary_only != scope.summary_only:
            raise BridgeError(
                ErrorCode.INVALID_ARGUMENT,
                "Different observation mode. Use a mission snapshot cursor for summaries "
                "or a situation delta cursor for individual units. Omit cursor for a new baseline.",
            )
        if (missions is not None and missions != scope.mission_guids) or (
            units is not None and units != scope.unit_guids
        ):
            raise BridgeError(
                ErrorCode.INVALID_ARGUMENT,
                "Cursor scope changed; omit filters or start a new baseline.",
            )
        return scope, before

    def record(
        self,
        scope: ObservationArgs,
        before: ObservationResult | None,
        sample: ObservationResult,
        *,
        changes: list[Change] | None = None,
        limit: int = 100,
        include_unit_status: bool = False,
    ) -> SituationDelta:
        if changes is None:
            changes = compare(before, sample) if before else []
        status = (
            [UnitSnapshot.from_observed(u) for u in sample.units] if include_unit_status else None
        )
        omitted: set[str] = set()
        if "units" in sample.truncated:
            omitted.update(scope.unit_guids)
            for mission in sample.missions:
                if mission.guid in scope.mission_guids:
                    omitted.update(mission.assigned_unit_guids or [])
            omitted.difference_update(u.guid for u in sample.units)
            omitted.difference_update(sample.missing_unit_guids)
        cursor = uuid4().hex
        self._samples[cursor] = scope, sample
        while len(self._samples) > 32:
            self._samples.popitem(last=False)
        contacts = None
        if scope.summary_only:
            contacts = ContactSummary(
                complete="contacts" not in sample.unavailable + sample.truncated,
                by_type=dict(Counter(c.type or "unknown" for c in sample.contacts)),
                by_posture=dict(Counter(c.posture or "unknown" for c in sample.contacts)),
            )
            groups = sample.summary_groups or 0
            units = sample.unit_count - groups
        else:
            groups = sum(u.type.casefold() == "group" for u in sample.units)
            units = len(sample.units) - groups
        truncated = list(sample.truncated)
        unavailable = list(sample.unavailable)
        if before:
            truncated.extend("baseline." + x for x in before.truncated)
            unavailable.extend("baseline." + x for x in before.unavailable)
        if len(changes) > limit:
            truncated.append("changes")
        return SituationDelta(
            cursor=cursor,
            baseline=before is None,
            scenario_guid=sample.scenario_guid,
            side_guid=sample.side_guid,
            side_name=sample.side_name,
            from_seconds=before.time_seconds if before else None,
            time_seconds=sample.time_seconds,
            score=sample.score,
            contacts_seen=len(sample.contacts),
            missions_seen=len(sample.missions),
            units_seen=units,
            groups_seen=groups,
            mission_summaries=mission_summaries(sample) if scope.summary_only else None,
            contact_summary=contacts,
            unit_status=status,
            omitted_unit_guids=sorted(omitted),
            changes=changes[:limit],
            change_count=len(changes),
            mission_progress=[
                progress(m, sample) for m in sample.missions if m.guid in scope.mission_guids
            ]
            if not scope.summary_only
            else [],
            truncated=truncated,
            unavailable=unavailable,
            missing_unit_guids=sample.missing_unit_guids,
            missing_mission_guids=sample.missing_mission_guids,
        )
