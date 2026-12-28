from __future__ import annotations

import asyncio
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import JsonValue, ValidationError

from cmo_agent_bridge.application.models import InvocationOutcome
from cmo_agent_bridge.application.queue_models import QueuedOperationReceipt, QueuedOperationState
from cmo_agent_bridge.errors import BridgeError, ErrorCode
from cmo_agent_bridge.mcp_server import McpApplicationPort, create_mcp_server
from cmo_agent_bridge.mission_control import Observations, compare, execution_report, progress
from cmo_agent_bridge.operations.models import PlanApplyArgs
from cmo_agent_bridge.operations.observations import (
    ObservationArgs,
    ObservationResult,
    ObservedUnit,
    ObservedMission,
    ObservedContact,
    UnitReadiness,
    UnitStatusDetails,
)
from cmo_agent_bridge.watch import WatchCondition, WatchResult, watch, watch_scope


def _plan() -> dict[str, Any]:
    return {
        "side_guid": "B",
        "missions": [
            {
                "id": "CAP",
                "type": "patrol",
                "subtype": "aaw",
                "area": [[1, 1], [1, 2], [2, 1]],
                "flight_size": 4,
                "use_flight_size": True,
                "minimum_aircraft_required": 2,
                "on_station": 4,
                "assigned_units": ["A", "B"],
            },
            {
                "id": "relay",
                "type": "support",
                "reference_point_guids": ["R1", "R2"],
                "after": ["CAP"],
            },
        ],
    }


@pytest.mark.parametrize(
    "overrides",
    [
        {"id": "relay"},
        {"name": "RELAY"},
        {"after": ["missing"]},
        {"after": ["relay"]},
        {"subtype": "air"},
        {"area": [[90, 80], [12, 13], [110, 70]]},
        {"area": [[1, 1], [2, 2], [1, 1]]},
        {"reference_point_guids": ["A", "B", "C"]},
        {"on_station": 3},
        {"assigned_units": ["a", "A"]},
        {"assigned_units": [], "flight_plan": {"mode": "takeoff", "at": "2026/01/01 00:01:00"}},
        {"flight_plan": {"mode": "tot", "at": "2026/02/29 00:00:00"}},
        {"assigned_units": [str(i) for i in range(49)]},
        {"target_guids": ["X"]},
        {"destination_guid": "BASE"},
    ],
)
def test_invalid_plans_fail_before_queueing(overrides: dict[str, Any]) -> None:
    plan = _plan()
    plan["missions"][0].update(overrides)
    with pytest.raises(ValidationError):
        PlanApplyArgs.model_validate(plan)


def test_cross_mission_limits_and_shared_units() -> None:
    plan = _plan()
    for units in (["a"], [str(i) for i in range(47)]):
        plan["missions"][1]["assigned_units"] = units
        with pytest.raises(ValidationError):
            PlanApplyArgs.model_validate(plan)
    with pytest.raises(ValidationError):
        PlanApplyArgs.model_validate(
            {
                "side_guid": "B",
                "missions": [
                    {"id": str(i), "type": "support", "area": [[i, n] for n in range(17)]}
                    for i in range(3)
                ],
            }
        )


def _sample(**changes: Any) -> ObservationResult:
    unit = ObservedUnit(
        guid="U",
        name="One",
        type="Aircraft",
        mission_guid="M",
        operating=False,
        condition="Parked",
        unit_state="Unassigned",
        fuel_state=None,
        weapon_state="Ready",
        latitude=0.0,
        longitude=179.75,
        damage_points=10,
        damage_percent=0,
        fires="NoFire",
        flood="NoFlooding",
        ready_seconds=30,
        in_area=None,
    )
    mission = ObservedMission(
        guid="M",
        name="CAP",
        mission_class="patrol",
        active=False,
        assignment_entries=1,
        assigned_unit_guids=["U"],
        flight_size=2,
        use_flight_size=True,
        minimum_aircraft_required=1,
        on_station=2,
        area=[[-1, 179], [-1, -179], [1, -179], [1, 179]],
    )
    contact = ObservedContact(
        guid="C",
        name="Unknown",
        type="Air",
        classification="Unknown",
        posture="U",
        latitude=0,
        longitude=0,
    )
    return ObservationResult(
        scenario_guid="sc",
        side_guid="B",
        side_name="Blue",
        run_id="run-1",
        activation_id="act",
        time_seconds=101,
        score=0,
        units=[unit],
        unit_count=1,
        next_unit_offset=None,
        missions=[mission],
        contacts=[contact],
        missing_unit_guids=[],
        missing_mission_guids=[],
        unavailable=[],
        truncated=[],
    ).model_copy(update=changes)


def test_coverage_distinguishes_in_area_from_operating_and_unknown() -> None:
    obs = _sample()
    mission = obs.missions[0]
    assert progress(mission, obs).operating_in_area == 0
    assert progress(mission, obs).ready_timer_positive == 1
    for operating, inside, lon, count, basis in (
        (None, True, 0, None, "unknown"),
        (True, None, 179.75, 1, "polygon_estimate"),
        (True, None, -179.75, 1, "polygon_estimate"),
        (True, None, 0, 0, "polygon_estimate"),
        (True, False, 179.75, 0, "unit_in_area"),
        (True, None, None, None, "unknown"),
    ):
        u = obs.units[0].model_copy(
            update={"operating": operating, "in_area": inside, "longitude": lon}
        )
        report = execution_report(_sample(units=[u]), "M")
        assert (report.progress.operating_in_area, report.progress.coverage_basis) == (count, basis)
    missing = progress(mission, _sample(units=[], missing_unit_guids=["U"]))
    assert not missing.complete and missing.operating_in_area is None
    with pytest.raises(BridgeError, match="Mission unavailable"):
        execution_report(obs, "OTHER")


def test_support_track_is_not_an_area_even_if_it_looks_like_one() -> None:
    base = _sample()
    patrol = base.missions[0]
    track = patrol.model_copy(
        update={"mission_class": "support", "track": patrol.area, "area": None, "active": True}
    )
    unit = base.units[0].model_copy(update={"operating": True})
    start = _sample(missions=[track], units=[unit])
    moved = unit.model_copy(update={"longitude": 177})
    shifted = track.model_copy(update={"track": [[0, 1], [0, 2]]})
    finish = _sample(missions=[shifted], units=[moved])
    report = execution_report(start, "M")
    assert report.mission.track == patrol.area
    assert report.progress.operating == 1 and report.progress.operating_in_area is None
    assert report.progress.coverage_basis == "unknown"
    assert not compare(start, finish)


def test_delta_changes_are_evidence_not_inferences_and_do_not_mask_each_other() -> None:
    old = _sample()
    unassigned = old.units[0].model_copy(update={"mission_guid": None})
    flying = old.units[0].model_copy(
        update={"operating": True, "condition": "Airborne", "damage_percent": 7}
    )
    assert compare(_sample(units=[unassigned]), old)[0].after == {"mission_guid": "M"}
    assert compare(old, _sample(units=[unassigned]))[0].after == {"mission_guid": None}
    new_contact = old.contacts[0].model_copy(update={"guid": "D"})
    now = _sample(
        time_seconds=102, score=1, activation_id="refreshed", units=[flying], contacts=[new_contact]
    )
    events = {c.type: c for c in compare(old, now)}
    assert set(events) == {
        "score_changed",
        "unit_started",
        "unit_status_changed",
        "unit_damaged",
        "new_contact",
        "contact_lost",
        "coverage_changed",
    }
    assert events["unit_damaged"].after == {"damage_percent": 7}
    assert events["unit_status_changed"].after == {"condition": "Airborne"}
    assert events["coverage_changed"].after == {"operating": 1, "operating_in_area": 1}
    assert "unit_damaged" not in {
        c.type for c in compare(now, old.model_copy(update={"time_seconds": 103.0}))
    }


@pytest.mark.parametrize(
    "key,value",
    [("scenario_guid", "other"), ("side_guid", "red"), ("run_id", "r2"), ("time_seconds", 100.0)],
)
def test_delta_rejects_rewind_and_wrong_run(key: str, value: object) -> None:
    with pytest.raises(BridgeError) as err:
        compare(_sample(), _sample(**{key: value}))
    assert err.value.code == ErrorCode.SCENARIO_CHANGED


def test_incomplete_lists_do_not_create_phantom_events() -> None:
    thin = _sample(missions=[], contacts=[], truncated=["missions"], unavailable=["contacts"])
    assert compare(_sample(), thin) == compare(thin, _sample()) == []
    assert {c.type for c in compare(_sample(), _sample(missions=[], contacts=[]))} == {
        "contact_lost",
        "mission_removed",
    }
    assert not compare(_sample(), _sample(score=None))


def test_checkpoints_have_fixed_filter_reusable_cursors_and_bounded_retention() -> None:
    cache = Observations()
    scope = ObservationArgs(mission_guids=["M"])
    old = _sample()
    first = cache.record(scope, None, old)
    assert first.baseline and not first.changes and first.mission_progress
    assert cache.resolve(first.cursor, None, None) == (scope, old)
    with pytest.raises(BridgeError, match="scope changed"):
        cache.resolve(first.cursor, [], None)
    for _ in range(32):
        d = cache.record(scope, old, _sample(score=1, contacts=[]), limit=1)
        assert d.change_count == 2 and len(d.changes) == 1 and "changes" in d.truncated
    with pytest.raises(BridgeError, match="expired"):
        cache.resolve(first.cursor, None, None)


def test_group_is_not_an_extra_aircraft_or_a_fifth_start() -> None:
    old = _sample()
    m = old.missions[0].model_copy(
        update={"assigned_unit_guids": ["U", "G"], "assignment_entries": 2}
    )
    member = old.units[0].model_copy(update={"group_guid": "G"})
    group = member.model_copy(update={"guid": "G", "type": "Group", "group_guid": None})
    before = _sample(missions=[m], units=[member, group])
    now = _sample(
        missions=[m],
        units=[u.model_copy(update={"operating": True, "in_area": True}) for u in before.units],
    )
    counts = progress(m, now)
    assert counts.complete and counts.assigned == counts.operating == counts.operating_in_area == 1
    assert counts.group_guids == ["G"]
    assert [e.guid for e in compare(before, now) if e.type == "unit_started"] == ["U"]
    lone = m.model_copy(update={"assigned_unit_guids": ["G"], "assignment_entries": 1})
    partial = progress(lone, _sample(units=[group]))
    assert partial.assigned is None and not partial.complete


class _Host:
    def __init__(self, *samples: ObservationResult | BridgeError) -> None:
        self.pending = list(samples)
        self.reads: list[ObservationArgs] = []
        self.writes: list[tuple[str, Mapping[str, JsonValue]]] = []
        self.pause_error = False
        self.pauses = 0
        self.end: SimpleNamespace | None = None
        self.log_calls: list[dict[str, Any]] = []
        self.pages: list[SimpleNamespace] = []

    async def execute(
        self, operation: str, arguments: Mapping[str, JsonValue]
    ) -> InvocationOutcome:
        assert operation == "observation.get"
        obs = await self.read(ObservationArgs.model_validate(arguments))
        return InvocationOutcome(
            protocol="cmo-agent-bridge/1",
            ok=True,
            request_id=None,
            result=obs.model_dump(mode="json"),
            error=None,
        )

    async def read(self, scope: ObservationArgs) -> ObservationResult:
        self.reads.append(scope)
        item = self.pending.pop(0)
        if isinstance(item, BridgeError):
            raise item
        return item

    async def submit(
        self, operation: str, arguments: Mapping[str, JsonValue]
    ) -> QueuedOperationReceipt:
        self.writes.append((operation, arguments))
        return QueuedOperationReceipt(
            request_id=uuid4(),
            operation=operation,
            sequence=1,
            state=QueuedOperationState.QUEUED,
            submitted_at_ms=1,
        )

    async def scenario_end_report_get(self) -> SimpleNamespace:
        return SimpleNamespace(snapshot=self.end)

    async def time_set(self, *, state: str) -> SimpleNamespace:
        self.pauses += 1
        assert state == "paused"
        if self.pause_error:
            raise BridgeError(ErrorCode.STATE_CONFLICT, "focus moved")
        return SimpleNamespace(after=SimpleNamespace(state=state, dialog=None))

    async def message_log_read(self, **kwargs: Any) -> SimpleNamespace:
        self.log_calls.append(kwargs)
        return self.pages.pop(0)

    def port(self) -> McpApplicationPort:
        return cast(McpApplicationPort, self)


def _data(result: object) -> dict[str, Any]:
    assert isinstance(result, tuple)
    body = cast(tuple[object, object], result)[1]
    assert isinstance(body, dict)
    return cast(dict[str, Any], body)


async def test_server_previews_without_runtime_and_submits_exactly_one_batch() -> None:
    host = _Host()
    server = create_mcp_server(host.port())
    preview = await server.call_tool("cmo_plan_preview", _plan())
    assert _data(preview)["missions"][0]["minimum_aircraft_if_fixed"] == 8
    assert _data(preview)["warnings"] and not host.writes and not host.reads
    receipt = await server.call_tool("cmo_plan_apply", _plan())
    assert _data(receipt)["state"] == "queued"
    assert host.writes == [
        ("plan.apply", PlanApplyArgs.model_validate(_plan()).model_dump(mode="json"))
    ]
    bad = _plan()
    bad["missions"][1]["after"] = ["relay"]
    with pytest.raises(ToolError, match="Circular"):
        await server.call_tool("cmo_plan_apply", bad)
    assert len(host.writes) == 1


def test_omitted_ids_are_distinct_from_failed_reads_and_deduplicated() -> None:
    observations = Observations()
    scope, _ = observations.resolve(None, ["M"], ["U", "other", "unreadable"])
    mission = (
        _sample()
        .missions[0]
        .model_copy(
            update={"assigned_unit_guids": ["U", "other", "member"], "assignment_entries": 3}
        )
    )
    sample = _sample(
        missions=[mission], missing_unit_guids=["unreadable"], truncated=["units"], unit_count=4
    )
    first = observations.record(scope, None, sample)
    assert first.omitted_unit_guids == ["member", "other"]
    assert first.missing_unit_guids == ["unreadable"]
    second = observations.record(scope, sample, _sample())
    assert second.omitted_unit_guids == [] and "baseline.units" in second.truncated


async def test_delta_projection_is_current_per_poll_and_does_not_change_watch_scope() -> None:
    baseline = _sample()
    ready = UnitReadiness(ready_time_seconds=12, airborne_time_seconds=None, fuels=[])
    details = UnitStatusDetails(
        speed=0.0, heading=90, altitude=0, mission_name="CAP", loadout_dbid=None, readiness=ready
    )
    row = baseline.units[0].model_copy(update={"status": details, "ready_seconds": 12})
    host = _Host(baseline, _sample(units=[row]), baseline, _sample(score=2))
    server = create_mcp_server(host.port())
    name = "cmo_situation_delta"
    first = _data(await server.call_tool(name, {"unit_guids": ["U"]}))
    assert "unit_status" not in first
    second = _data(
        await server.call_tool(name, {"cursor": first["cursor"], "include_unit_status": True})
    )
    snapshot = second["unit_status"][0]
    assert snapshot["unit_guid"] == "U" and "guid" not in snapshot
    assert snapshot["speed"] == 0 and snapshot["loadout_dbid"] is None
    assert snapshot["readiness"] == ready.model_dump() and snapshot["fuel_state"] == ""
    assert second["changes"] == []
    third = _data(await server.call_tool(name, {"cursor": second["cursor"]}))
    assert "unit_status" not in third and third["changes"] == []
    await server.call_tool(
        "cmo_watch", {"cursor": second["cursor"], "conditions": [{"type": "score_changed"}]}
    )
    assert [r.include_unit_status for r in host.reads] == [False, True, False, False]
    assert all(r.unit_guids == ["U"] for r in host.reads)


async def test_mcp_delta_watch_and_execution_share_one_scope_not_one_frozen_snapshot() -> None:
    host = _Host(_sample(), _sample(score=2), _sample())
    server = create_mcp_server(host.port())
    begin = await server.call_tool("cmo_situation_delta", {"mission_guids": ["M"]})
    cursor = _data(begin)["cursor"]
    out = await server.call_tool(
        "cmo_watch",
        {
            "cursor": cursor,
            "conditions": [{"type": "new_contact"}, {"type": "score_changed"}],
            "pause_on_match": True,
        },
    )
    assert _data(out)["reason"] == "matched" and _data(out)["pause_verified"] and host.pauses == 1
    assert _data(out)["matched"][0]["after"] == {"score": 2}
    detail = await server.call_tool(
        "cmo_mission_execution_get", {"mission_guid": "M", "unit_limit": 5}
    )
    assert _data(detail)["progress"]["not_operating"] == 1
    assert host.reads[0] == host.reads[1]
    assert not host.reads[-1].include_contacts and host.reads[-1].unit_limit == 5
    with pytest.raises(ToolError, match="expired"):
        await create_mcp_server(host.port()).call_tool("cmo_situation_delta", {"cursor": cursor})


async def _watch(
    host: _Host,
    *,
    start: ObservationResult | None = None,
    conditions: list[WatchCondition] | None = None,
    timeout: float = 1,
    message_cursor: str | None = None,
    pause: bool = False,
) -> WatchResult:
    cache = Observations()
    cursor = cache.record(ObservationArgs(), None, start).cursor if start else None
    return await watch(
        host.port(),
        cache,
        host.read,
        conditions=conditions or [WatchCondition(type="score_changed")],
        cursor=cursor,
        mission_guids=None,
        unit_guids=None,
        message_cursor=message_cursor,
        max_simulation_seconds=2,
        timeout_seconds=timeout,
        poll_interval_seconds=0,
        pause_on_match=pause,
    )


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (BridgeError(ErrorCode.SCENARIO_NOT_ADVANCING, "paused"), "paused"),
        (
            BridgeError(
                ErrorCode.SCENARIO_NOT_ADVANCING, "modal", {"observed_state": "unknown_modal"}
            ),
            "modal",
        ),
        (BridgeError(ErrorCode.SCENARIO_CHANGED, "moved"), "session_changed"),
        (BridgeError(ErrorCode.BRIDGE_UNRESPONSIVE, "missing"), "read_error"),
    ],
)
async def test_watch_does_not_retry_or_change_time_on_read_error(
    error: BridgeError, reason: str
) -> None:
    host = _Host(error)
    w = await _watch(host, pause=True)
    assert w.reason == reason and not w.pause_attempted and not w.samples
    assert len(host.reads) == 1 and not host.pauses and not host.writes


async def test_watch_reasons_preserve_only_comparable_deltas() -> None:
    t = await _watch(_Host(_sample(), _sample(time_seconds=105.0)))
    assert t.reason == "simulation_limit" and t.simulation_seconds == 4 and t.samples == 2
    assert t.simulation_overshoot_seconds == 2
    assert t.log_replay_cursor is None and t.filtered_message_count == 0
    changed = await _watch(_Host(_sample(side_guid="R")), start=_sample())
    assert changed.reason == "session_changed" and changed.delta is None
    short = await _watch(
        _Host(_sample(truncated=["contacts"])), conditions=[WatchCondition(type="contact_lost")]
    )
    assert short.reason == "scope_incomplete" and not short.matched
    still_valid = await _watch(_Host(_sample(score=1, truncated=["contacts"])), start=_sample())
    assert still_valid.reason == "matched" and not still_valid.pause_attempted
    missing = _Host(_sample(score=1))
    missing.pause_error = True
    hit = await _watch(missing, start=_sample(), pause=True)
    assert hit.reason == "matched" and hit.pause_attempted and hit.pause_verified is False


async def test_watch_returns_without_background_reader_at_timeout() -> None:
    host = _Host()
    cancelled = asyncio.Event()

    async def blocked(_: ObservationArgs) -> ObservationResult:
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
        raise AssertionError("unreachable")

    out = await watch(
        host.port(),
        Observations(),
        blocked,
        conditions=[WatchCondition(type="new_contact")],
        cursor=None,
        mission_guids=None,
        unit_guids=None,
        message_cursor=None,
        pause_on_match=True,
        timeout_seconds=0.01,
        max_simulation_seconds=5,
        poll_interval_seconds=1,
    )
    assert out.reason == "wall_timeout" and cancelled.is_set() and not host.pauses


async def test_watch_end_report_must_be_bound_to_the_observed_run() -> None:
    h = _Host()
    h.end = SimpleNamespace(
        scenario=SimpleNamespace(guid="sc", player_side_guid="B"), activation_id="act"
    )
    assert (await _watch(h)).reason == "end_report_available"
    assert (await _watch(h, start=_sample())).reason == "scenario_ended"
    assert (await _watch(h, start=_sample(activation_id="other"))).reason == "session_changed"
    assert not h.reads


def test_watch_scope_guards_and_auto_selection() -> None:
    with pytest.raises(ValidationError):
        WatchCondition(type="score_changed", contains="test")
    with pytest.raises(ValidationError):
        WatchCondition(type="scenario_ended", guid="C")
    for event in (WatchCondition(type="coverage_changed"), WatchCondition(type="unit_damaged")):
        with pytest.raises(BridgeError):
            watch_scope(Observations(), None, None, None, [event])
    scope, _ = watch_scope(
        Observations(),
        None,
        None,
        None,
        [
            WatchCondition(type="unit_started", guid="U"),
            WatchCondition(type="coverage_changed", guid="M"),
        ],
    )
    assert scope.unit_guids == ["U"] and scope.mission_guids == ["M"]
    with pytest.raises(BridgeError):
        watch_scope(Observations(), None, ["M"], None, [WatchCondition(type="mission_added")])


def _page(text: str, cursor: str, *, more: bool = False) -> SimpleNamespace:
    item = SimpleNamespace(
        entry_id=cursor, scenario_time="1", side_name=None, text=text, truncated=False
    )
    return SimpleNamespace(next_cursor=cursor, warnings=[], items=[item], has_more=more)


async def test_watch_reads_forward_through_filtered_native_pages_without_extra_lua_reads() -> None:
    host = _Host(_sample())
    host.pages = [_page("first nonmatch", "p1", more=True), _page("Event: HIT", "p2")]
    w = await _watch(
        host,
        start=_sample(),
        message_cursor="p0",
        conditions=[WatchCondition(type="scenario_message", contains="hit")],
    )
    assert w.reason == "matched" and w.message_cursor == "p2"
    assert not w.matched and w.log_replay_cursor == "p0" and w.filtered_message_count == 1
    assert len(host.reads) == 1 and [d["cursor"] for d in host.log_calls] == ["p0", "p1"]
    assert all(d["side_name"] == "Blue" and d["include_unscoped"] for d in host.log_calls)
    assert len(w.messages) == 1 and w.messages[0].text == "Event: HIT"


async def test_filtered_watch_can_replay_every_skipped_record_after_timeout() -> None:
    class WaitingHost(_Host):
        async def read(self, scope: ObservationArgs) -> ObservationResult:
            if not self.pending:
                await asyncio.Event().wait()
            return await super().read(scope)

    host = WaitingHost(_sample())
    host.pages = [_page("HIT: Missed by 227ft", f"p{i}", more=i < 5) for i in range(1, 6)]
    w = await _watch(
        host,
        start=_sample(),
        message_cursor="p0",
        conditions=[WatchCondition(type="scenario_message", contains="destroyed")],
        timeout=0.1,
    )
    assert w.reason == "wall_timeout" and not w.messages and not w.matched
    assert w.log_replay_cursor == "p0" and w.message_cursor == "p5"
    assert w.filtered_message_count == 5 and "log_replay_cursor" in w.warnings[-1]
    assert not w.pause_attempted


async def test_filtered_watch_without_cursor_keeps_the_initial_start_now_position() -> None:
    host = _Host(_sample(), _sample(time_seconds=105.0))
    initial = _page("", "start")
    initial.items = []
    host.pages = [initial, _page("other", "after")]
    w = await _watch(host, conditions=[WatchCondition(type="scenario_message", contains="match")])
    assert w.reason == "simulation_limit" and not w.messages
    assert w.log_replay_cursor == "start" and w.message_cursor == "after"
    assert w.filtered_message_count == 1
    assert [d["cursor"] for d in host.log_calls] == [None, "start"]


async def test_watch_keeps_native_evidence_on_modal_without_attempting_pause() -> None:
    dialog = {
        "id": "4" * 64,
        "type": "scenario_end",
        "title": "Scenario End",
        "text": "The scenario has concluded.",
        "message_count": 1,
        "allowed_action": "ok",
    }
    host = _Host(
        BridgeError(
            ErrorCode.SCENARIO_NOT_ADVANCING,
            "modal",
            {"observed_state": "unknown_modal", "dialog": dialog},
        )
    )
    host.pages = [_page("The game paused", "p2")]
    w = await _watch(
        host,
        start=_sample(),
        message_cursor="p1",
        conditions=[WatchCondition(type="scenario_message")],
        pause=True,
    )
    assert w.reason == "modal" and not w.pause_attempted and w.messages[0].text == "The game paused"
    assert w.dialog and w.dialog.id == "4" * 64 and w.dialog.allowed_action == "ok"


def test_guid_filter_can_narrow_the_condition_without_changing_checkpoint_scope() -> None:
    cache = Observations()
    scope = ObservationArgs(mission_guids=["M"])
    p = cache.record(scope, None, _sample())
    selected, prev = watch_scope(
        cache, p.cursor, None, None, [WatchCondition(type="unit_started", guid="U")]
    )
    assert selected == scope and prev is not None
    plain = cache.record(ObservationArgs(), None, _sample())
    base, _ = watch_scope(
        cache, plain.cursor, None, None, [WatchCondition(type="mission_status_changed", guid="M")]
    )
    assert not base.mission_guids
