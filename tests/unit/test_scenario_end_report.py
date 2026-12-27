from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from lupa import LuaRuntime

from cmo_agent_bridge.bootstrap import prepare_bridge
from cmo_agent_bridge.mcp_runtime import McpRuntimeManager
from cmo_agent_bridge.mcp_server import create_mcp_server
from cmo_agent_bridge.runtime_bundle import (
    create_runtime_snapshot,
    render_dispatcher,
    render_end_capture_entrypoint,
)
from cmo_agent_bridge.scenario_end_report import read_scenario_end_report
from cmo_agent_bridge.state.session_store import SessionRecord, SessionStore
from cmo_agent_bridge.state.sqlite import StateDatabase


LINEAGE = UUID("11111111-1111-4111-8111-111111111111")
ACTIVATION = UUID("22222222-2222-4222-8222-222222222222")


def _session(root_key: str = "a" * 64) -> SessionRecord:
    return SessionRecord(
        root_key=root_key,
        scenario_lineage_id=LINEAGE,
        activation_id=ACTIVATION,
        build_number=1868,
        runtime_snapshot=create_runtime_snapshot(),
        process_pid=1234,
        process_create_time=123.0,
        validated_at_ms=1,
    )


def _capture(
    tmp_path: Path,
    *,
    native: bool = False,
    export_count: int = 1,
    score_failure: bool = False,
    lineage: UUID = LINEAGE,
    binding: bool = True,
    native_write: bool = True,
    setup_script: str = "",
    binding_runtime_tag: str | None = None,
) -> tuple[LuaRuntime, Path]:
    lua = LuaRuntime(unpack_returned_tuples=True)
    lua.execute("""
        scenario = { guid="11111111-1111-4111-8111-111111111111",
            Title="End test", CurrentTime="2026-09-05 12:00:00", HasStarted=true }
        side = { guid="SIDE-A", name="Blue", units={},
            losses={{type="Aircraft",dbid=42,name="F-16V",count=15}},
            expenditures={{type="Weapon",dbid=43,name="AMRAAM",count=41}} }
        function VP_GetScenario() return scenario end
        function VP_GetSides() return {side} end
        function ScenEdit_CurrentTime() return 1788609600 end
        function ScenEdit_GetScore() return 0 end
    """)
    globals_: Any = lua.globals()
    globals_.scenario.guid = str(lineage)
    if binding:
        globals_.CMO_AGENT_BRIDGE_END_BINDING = lua.table_from(
            {
                "lineage_id": str(LINEAGE),
                "activation_id": str(ACTIVATION),
                "runtime_tag": binding_runtime_tag or create_runtime_snapshot().runtime_tag,
            }
        )
    globals_.CMO_AGENT_BRIDGE_END_CAPTURE = lua.table_from(
        {
            "output_directory": tmp_path.as_posix(),
        }
    )
    if score_failure:
        lua.execute('function ScenEdit_GetScore() error("not readable") end')
    if native:
        lua.execute("io = nil")

        def export(_side: object, units: Any, options: Any) -> int:
            assert _side == "SIDE-A"
            assert len(units) == 0  # Terminal transport never needs a surviving unit.
            if native_write:
                (tmp_path / str(options.filename)).write_text(
                    json.dumps({"Comments": str(options.comment)}),
                    encoding="utf-8",
                )
            return export_count

        globals_.ScenEdit_ExportInst = export
    if setup_script:
        lua.execute(setup_script)
    lua.execute(render_dispatcher(create_runtime_snapshot()).decode("utf-8"))
    suffix = ".inst" if native else ".json"
    return lua, tmp_path / f"CMOAgentBridge_End_{ACTIVATION}{suffix}"


@pytest.mark.parametrize("native", [False, True])
def test_end_capture_and_host_read_without_polling(tmp_path: Path, native: bool) -> None:
    lua, path = _capture(tmp_path, native=native)
    result = read_scenario_end_report(tmp_path, _session())
    assert result.status == "available"
    assert result.requires_lua_poll is False
    assert result.live_scenario_identity_verified is False
    assert result.path == str(path)
    snapshot = result.snapshot
    assert snapshot is not None
    assert snapshot.lifecycle == "ended"
    assert snapshot.finality == "scenario_end_event_snapshot"
    assert snapshot.termination_reason is None
    assert snapshot.sides[0].losses[0].count == 15
    assert snapshot.sides[0].expenditures[0].count == 41
    assert snapshot.sides[0].score == 0
    assert snapshot.sides[0].losses_available
    before = path.read_bytes()
    lua.execute("function ScenEdit_GetScore() return 100 end")
    lua.execute(render_dispatcher(create_runtime_snapshot()).decode("utf-8"))
    assert path.read_bytes() == before  # Dedicated hook is one-shot for this activation.


def test_old_queue_delivery_cannot_rebind_a_newer_terminal_report(tmp_path: Path) -> None:
    snapshot = create_runtime_snapshot()
    code = render_dispatcher(snapshot).decode()
    identity = {
        name: getattr(snapshot, name)
        for name in (
            "protocol",
            "runtime_version",
            "runtime_tag",
            "release_id",
            "runtime_asset_sha256",
            "operation_manifest_sha256",
        )
    }
    lua = LuaRuntime(unpack_returned_tuples=True)
    g: Any = lua.globals()
    lua.execute("""
        io=nil
        scenario={guid='11111111-1111-4111-8111-111111111111',Title='Sample',
            CurrentTime='2000-01-01 00:00:00',TimeCompression=1,PlayerSide='TEST'}
        function VP_GetScenario() return scenario end
        function VP_GetSides() return {{guid='TEST',name='Test',losses={},expenditures={},
            units={{guid='DEMO'}}}} end
        function ScenEdit_CurrentTime() return 1 end
        function GetBuildNumber() return '1900.27' end
        function ScenEdit_GetScore() return 0 end
        function VP_SetTimeCompression(code) scenario.TimeCompression=1 end
        function ScenEdit_ExportInst(side,units,options) exported=options; return 1 end
    """)

    def send(op: str, prev: UUID | None, **args: object) -> dict[str, Any]:
        body = dict(
            identity,
            operation=op,
            expected_lineage_id=str(LINEAGE) if prev else None,
            expected_activation_id=str(prev) if prev else None,
            arguments=args,
        )
        g.CMO_AGENT_BRIDGE_DELIVERY = lua.table_from(
            dict(
                identity,
                delivery_kind="request",
                request_id=str(uuid4()),
                delivery_id=str(uuid4()),
                request_hash="a" * 64,
                body_json=json.dumps(body, separators=(",", ":")),
            )
        )
        assert lua.execute(code)
        return json.loads(g.exported.comment)

    old = uuid4()
    assert send("bridge.status", None, activation_candidate=str(old))["ok"]
    assert send("bridge.status", old, activation_candidate=str(ACTIVATION))["ok"]
    assert send("scenario.get", ACTIVATION)["ok"]
    assert send("scenario.time_compression.set", old, code=0)["ok"]
    g.CMO_AGENT_BRIDGE_END_CAPTURE = lua.table_from({})
    assert lua.execute(code)
    (tmp_path / g.exported.filename).write_text(json.dumps({"Comments": g.exported.comment}))
    assert read_scenario_end_report(tmp_path, _session()).status == "available"
    assert not (tmp_path / f"CMOAgentBridge_End_{old}.inst").exists()
    g.CMO_AGENT_BRIDGE_END_CAPTURE = None
    g.CMO_AGENT_BRIDGE_END_BINDING = None
    assert send("scenario.get", ACTIVATION)["error"]["code"] == "ACTIVATION_MISMATCH"
    assert g.CMO_AGENT_BRIDGE_END_BINDING is None


def test_zero_export_count_does_not_decide_whether_file_is_readable(tmp_path: Path) -> None:
    _capture(tmp_path, native=True, export_count=0)
    assert read_scenario_end_report(tmp_path, _session()).status == "available"


@pytest.mark.parametrize(
    "script",
    [
        'side.units={{guid="SURVIVING-UNIT"}}',
        """
        side.units=nil
        unit_reads=0
        setmetatable(side, {__index=function(_, key)
            if key == 'units' or key == 'Units' then
                unit_reads=unit_reads+1
                error('units unavailable')
            end
        end})
        function ScenEdit_GetUnit() error('must not query a unit') end
        """,
    ],
)
def test_native_end_export_never_reads_or_includes_a_unit(tmp_path: Path, script: str) -> None:
    lua, _ = _capture(tmp_path, native=True, export_count=0, setup_script=script)
    globals_: Any = lua.globals()
    assert globals_.unit_reads in (None, 0)
    result = read_scenario_end_report(tmp_path, _session())
    assert result.status == "available"


def test_unconfirmed_native_repeat_reuses_first_snapshot_without_reading_totals(
    tmp_path: Path,
) -> None:
    lua, path = _capture(tmp_path, native=True, export_count=0)
    before = path.read_bytes()
    lua.execute("""
        function ScenEdit_GetScore() error('must not recapture score') end
        function VP_GetSides() error('must not recapture sides') end
        function ScenEdit_CurrentTime() error('must not recapture time') end
    """)
    lua.execute(render_dispatcher(create_runtime_snapshot()).decode("utf-8"))
    assert path.read_bytes() == before
    result = read_scenario_end_report(tmp_path, _session())
    assert result.status == "available"
    assert result.snapshot is not None and result.snapshot.sides[0].score == 0


def test_frozen_native_snapshot_is_scoped_to_activation(tmp_path: Path) -> None:
    lua, original_path = _capture(tmp_path, native=True, export_count=0)
    original_bytes = original_path.read_bytes()
    new_activation = UUID("44444444-4444-4444-8444-444444444444")
    globals_: Any = lua.globals()
    globals_.CMO_AGENT_BRIDGE_END_BINDING.activation_id = str(new_activation)
    lua.execute("function ScenEdit_GetScore() return 100 end")
    lua.execute(render_dispatcher(create_runtime_snapshot()).decode("utf-8"))
    result = read_scenario_end_report(
        tmp_path, _session().model_copy(update={"activation_id": new_activation})
    )
    assert result.status == "available"
    assert result.snapshot is not None and result.snapshot.sides[0].score == 100
    assert original_path.read_bytes() == original_bytes


def test_native_end_export_without_a_side_remains_unavailable(tmp_path: Path) -> None:
    _, path = _capture(tmp_path, native=True, setup_script="function VP_GetSides() return {} end")
    assert not path.exists()
    result = read_scenario_end_report(tmp_path, _session())
    assert result.status == "unavailable"
    assert result.unavailable_reason == "no_end_capture"


@pytest.mark.parametrize("export_count", [0, 1])
def test_native_export_without_a_file_never_becomes_an_end_report(
    tmp_path: Path, export_count: int
) -> None:
    _, path = _capture(tmp_path, native=True, native_write=False, export_count=export_count)
    assert not path.exists()
    result = read_scenario_end_report(tmp_path, _session())
    assert result.status == "unavailable"
    assert result.snapshot is None
    assert result.unavailable_reason == "no_end_capture"


@pytest.mark.parametrize(
    "script",
    [
        "side.losses=nil",
        "side.expenditures=nil",
        "side.losses[1].count=-1",
        "side.losses=setmetatable({}, {__pairs=function() error('read failed') end})",
        "side.losses=nil; setmetatable(side, {__index=function() error('property failed') end})",
    ],
)
def test_loss_read_failure_or_absence_stays_unavailable_not_zero(
    tmp_path: Path, script: str
) -> None:
    _capture(tmp_path, setup_script=script)
    result = read_scenario_end_report(tmp_path, _session())
    assert result.status == "partial"
    assert result.snapshot is not None
    side = result.snapshot.sides[0]
    assert side.losses_available is False
    assert side.losses == [] and side.expenditures == []
    assert side.errors and side.errors[0].startswith("losses:")
    assert side.score == 0  # A separately successful zero score is preserved.


def test_explicit_empty_loss_collections_are_available(tmp_path: Path) -> None:
    _capture(tmp_path, setup_script="side.losses={}; side.expenditures={}")
    result = read_scenario_end_report(tmp_path, _session())
    assert result.status == "available"
    assert result.snapshot is not None
    assert result.snapshot.sides[0].losses_available is True
    assert result.snapshot.sides[0].losses == []
    assert result.snapshot.sides[0].expenditures == []


@pytest.mark.parametrize("score", ["nil", "math.huge", "-math.huge", "0/0", "1.5"])
def test_invalid_score_does_not_destroy_report_or_become_zero(tmp_path: Path, score: str) -> None:
    _capture(tmp_path, setup_script=f"function ScenEdit_GetScore() return {score} end")
    result = read_scenario_end_report(tmp_path, _session())
    assert result.status == "partial"
    assert result.snapshot is not None
    side = result.snapshot.sides[0]
    assert side.score is None
    assert side.losses_available is True and side.losses[0].count == 15
    assert side.errors == ["score unavailable"]


def test_unreadable_end_time_stays_null(tmp_path: Path) -> None:
    _capture(
        tmp_path,
        setup_script="scenario.CurrentTime=nil; function ScenEdit_CurrentTime() error('ended') end",
    )
    result = read_scenario_end_report(tmp_path, _session())
    assert result.status == "partial"
    assert result.snapshot is not None
    assert result.snapshot.scenario.current_time is None
    assert result.snapshot.scenario.current_time_seconds is None
    assert "current scenario time unavailable" in result.snapshot.errors


def test_side_enumeration_failure_is_partial_without_fabricated_sides(tmp_path: Path) -> None:
    _capture(tmp_path, setup_script="function VP_GetSides() error('unavailable') end")
    result = read_scenario_end_report(tmp_path, _session())
    assert result.status == "partial"
    assert result.snapshot is not None
    assert result.snapshot.sides == []
    assert "VP_GetSides failed" in result.snapshot.errors


def test_partial_score_failure_is_not_reported_as_zero(tmp_path: Path) -> None:
    _capture(tmp_path, score_failure=True)
    result = read_scenario_end_report(tmp_path, _session())
    assert result.status == "partial"
    assert result.snapshot is not None
    assert result.snapshot.sides[0].score is None
    assert result.snapshot.sides[0].errors == ["score unavailable"]


@pytest.mark.parametrize(
    "binding,lineage",
    [
        (False, LINEAGE),
        (True, UUID("33333333-3333-4333-8333-333333333333")),
    ],
)
def test_capture_requires_matching_handshake(tmp_path: Path, binding: bool, lineage: UUID) -> None:
    _, path = _capture(tmp_path, binding=binding, lineage=lineage)
    assert not path.exists()


def test_capture_requires_matching_runtime_binding(tmp_path: Path) -> None:
    _, path = _capture(tmp_path, binding_runtime_tag="another-runtime")
    assert not path.exists()


def test_missing_invalid_or_wrong_run_is_not_an_end_or_zero_loss_result(tmp_path: Path) -> None:
    assert read_scenario_end_report(tmp_path, None).unavailable_reason == "no_successful_handshake"
    assert read_scenario_end_report(tmp_path, _session()).unavailable_reason == "no_end_capture"
    _, path = _capture(tmp_path)
    path.write_bytes(b'{"complete":')
    result = read_scenario_end_report(tmp_path, _session())
    assert result.status == "unavailable" and result.snapshot is None
    assert result.unavailable_reason == "invalid_or_incomplete_capture"


def test_new_activation_does_not_select_old_report_by_timestamp(tmp_path: Path) -> None:
    _capture(tmp_path)
    new = _session().model_copy(
        update={"activation_id": UUID("44444444-4444-4444-8444-444444444444")}
    )
    assert read_scenario_end_report(tmp_path, new).unavailable_reason == "no_end_capture"


def test_mismatched_embedded_binding_is_unavailable(tmp_path: Path) -> None:
    _, path = _capture(tmp_path)
    data = json.loads(path.read_bytes())
    data["scenario_lineage_id"] = "33333333-3333-4333-8333-333333333333"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert read_scenario_end_report(tmp_path, _session()).status == "unavailable"


@pytest.mark.parametrize(
    "field,value",
    [
        ("activation_id", "33333333-3333-4333-8333-333333333333"),
        ("runtime_tag", "another-runtime"),
        ("complete", False),
        ("source", "RegularTime"),
        ("finality", "final_totals_verified"),
    ],
)
def test_reader_rejects_conflicting_capture_contract(
    tmp_path: Path, field: str, value: object
) -> None:
    _, path = _capture(tmp_path)
    data = json.loads(path.read_bytes())
    data[field] = value
    path.write_text(json.dumps(data), encoding="utf-8")
    result = read_scenario_end_report(tmp_path, _session())
    assert result.status == "unavailable" and result.snapshot is None


@pytest.mark.parametrize("case", ["missing_complete", "inner_guid", "empty_side", "duplicate_side"])
def test_reader_rejects_incomplete_or_internally_conflicting_snapshot(
    tmp_path: Path, case: str
) -> None:
    _, path = _capture(tmp_path)
    data = json.loads(path.read_bytes())
    if case == "missing_complete":
        del data["complete"]
    elif case == "inner_guid":
        data["scenario"]["guid"] = "33333333-3333-4333-8333-333333333333"
    elif case == "empty_side":
        data["sides"][0]["side_guid"] = " "
    else:
        data["sides"].append({**data["sides"][0], "side_guid": " side-a "})
    path.write_text(json.dumps(data), encoding="utf-8")
    result = read_scenario_end_report(tmp_path, _session())
    assert result.status == "unavailable" and result.snapshot is None


@pytest.mark.parametrize("field,value", [("losses_available", False), ("score", None)])
def test_missing_side_data_is_partial_even_without_error_text(
    tmp_path: Path, field: str, value: object
) -> None:
    _, path = _capture(tmp_path)
    data = json.loads(path.read_bytes())
    data["sides"][0][field] = value
    data["sides"][0]["errors"] = []
    path.write_text(json.dumps(data), encoding="utf-8")
    assert read_scenario_end_report(tmp_path, _session()).status == "partial"


def test_interrupted_atomic_temporary_file_is_not_published(tmp_path: Path) -> None:
    _, path = _capture(tmp_path)
    path.rename(path.with_suffix(".json.tmp"))
    result = read_scenario_end_report(tmp_path, _session())
    assert result.status == "unavailable" and result.snapshot is None
    assert result.unavailable_reason == "no_end_capture"


@pytest.mark.parametrize("raw", [b'{"Comments":', b"{}", b'{"Comments":42}', b'{"Comments":"{"}'])
def test_truncated_or_invalid_native_container_is_unavailable(tmp_path: Path, raw: bytes) -> None:
    _, path = _capture(tmp_path, native=True)
    path.write_bytes(raw)
    result = read_scenario_end_report(tmp_path, _session())
    assert result.status == "unavailable" and result.snapshot is None
    assert result.unavailable_reason == "invalid_or_incomplete_capture"


def test_valid_native_capture_is_read_after_invalid_json_candidate(tmp_path: Path) -> None:
    _, native_path = _capture(tmp_path, native=True)
    native_path.with_suffix(".json").write_bytes(b'{"complete":')
    result = read_scenario_end_report(tmp_path, _session())
    assert result.status == "available"
    assert result.path == str(native_path)


@pytest.mark.parametrize("native", [False, True])
def test_oversized_inner_payload_is_unavailable(tmp_path: Path, native: bool) -> None:
    _, path = _capture(tmp_path, native=native)
    outer = json.loads(path.read_bytes())
    data = json.loads(outer["Comments"]) if native else outer
    data["scenario"]["title"] = "x" * 2_000_001
    payload = json.dumps(data)
    path.write_text(json.dumps({"Comments": payload}) if native else payload, encoding="utf-8")
    result = read_scenario_end_report(tmp_path, _session())
    assert result.status == "unavailable" and result.snapshot is None
    assert any("payload exceeds 2 MB" in warning for warning in result.warnings)


@pytest.mark.parametrize("padding,expected", [(2_100_000, "available"), (8_000_001, "unavailable")])
def test_native_container_budget_is_separate_from_payload_budget(
    tmp_path: Path, padding: int, expected: str
) -> None:
    _, path = _capture(tmp_path, native=True)
    outer = json.loads(path.read_bytes())
    outer["Units"] = "x" * padding
    path.write_text(json.dumps(outer), encoding="utf-8")
    result = read_scenario_end_report(tmp_path, _session())
    assert result.status == expected
    if expected == "unavailable":
        assert any("container exceeds 8 MB" in warning for warning in result.warnings)


@pytest.mark.parametrize("native", [False, True])
def test_end_capture_does_not_consume_command_delivery_or_response_cache(
    tmp_path: Path, native: bool
) -> None:
    lua, _ = _capture(
        tmp_path,
        native=native,
        setup_script="""
        CMO_AGENT_BRIDGE_DELIVERY = {sentinel="pending command"}
        CMO_AGENT_BRIDGE_RESPONSE_CACHE = {token="pending response",phase="claimed"}
        CMO_AGENT_BRIDGE_EXPORT_ANCHOR = {sentinel="ordinary response anchor"}
    """,
    )
    globals_: Any = lua.globals()
    assert globals_.CMO_AGENT_BRIDGE_DELIVERY.sentinel == "pending command"
    assert globals_.CMO_AGENT_BRIDGE_RESPONSE_CACHE.token == "pending response"
    assert globals_.CMO_AGENT_BRIDGE_RESPONSE_CACHE.phase == "claimed"
    assert globals_.CMO_AGENT_BRIDGE_EXPORT_ANCHOR.sentinel == "ordinary response anchor"


@pytest.mark.parametrize(
    "run_body,expected",
    [("error('failure')", False), ("return false", False), ("return true", True)],
)
def test_end_entrypoint_cleans_capture_flag_even_when_runtime_fails(
    run_body: str, expected: bool
) -> None:
    lua = LuaRuntime(unpack_returned_tuples=True)
    lua.execute(
        """
        CMO_AGENT_BRIDGE_DELIVERY = {sentinel="untouched"}
        function ScenEdit_RunScript(path)
            captured_path = path
            captured_directory = CMO_AGENT_BRIDGE_END_CAPTURE.output_directory
    """
        + run_body
        + "\nend"
    )
    directory = "C:/场景's reports"
    snapshot = create_runtime_snapshot()
    result = lua.execute(render_end_capture_entrypoint(snapshot, directory).decode("ascii"))
    globals_: Any = lua.globals()
    assert result is expected
    assert globals_.CMO_AGENT_BRIDGE_END_CAPTURE is None
    assert globals_.CMO_AGENT_BRIDGE_DELIVERY.sentinel == "untouched"
    assert globals_.captured_directory == directory
    assert (
        globals_.captured_path == f"CMOAgentBridge/versions/{snapshot.runtime_tag}/dispatcher.lua"
    )


async def test_registered_tool_reads_locally_after_end(tmp_path: Path) -> None:
    root = tmp_path / "CMO"
    root.mkdir()
    (root / "Command.exe").touch()
    (root / "Lua").mkdir()
    output = root / "ImportExport"
    output.mkdir()
    local = tmp_path / "LocalAppData"
    local.mkdir()
    prepared = await asyncio.to_thread(prepare_bridge, game_root=root, local_app_data=local)
    _capture(output)
    SessionStore(StateDatabase(prepared.paths.sqlite_file)).replace(
        _session(prepared.paths.root_key)
    )
    manager = McpRuntimeManager(game_root=root, local_app_data=local)
    server = create_mcp_server(manager)
    tools = await server.list_tools()
    tool = next(tool for tool in tools if tool.name == "cmo_scenario_end_report_get")
    assert tool.annotations is not None and tool.annotations.readOnlyHint
    assert tool.description is not None
    assert "clicks OK" in tool.description
    assert "cmo_time_get_state" in tool.description
    assert "cmo_dialog_acknowledge" in tool.description
    assert "without resuming or re-handshaking" in tool.description
    result = await server.call_tool(tool.name, {})
    assert "available" in str(result)
    # No CMO process or UI exists in this fixture; invoking either would fail.
    assert cast(Any, manager)._queue_lifecycle_started is False
