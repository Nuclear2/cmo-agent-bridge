# Mission batches and monitoring

Use this for several **new** missions, or to verify how a running plan is unfolding.
For one edit use the focused tools in the [catalog](tool-catalog.md). All examples use
placeholders. Replace them with the current player's IDs. A file is a draft, never live proof.

## Draft, then submit once

Pass the same object to `cmo_plan_preview` and (only when authorized) `cmo_plan_apply`:

```json
{
  "scenario_guid": "SCENARIO",
  "side_guid": "PLAYER",
  "missions": [
    {
      "id": "first", "name": "Training CAP", "type": "patrol", "subtype": "aaw",
      "area": [[1,1],[1,2],[2,2],[2,1]], "assigned_units": ["A","B","C","D"],
      "flight_size": 4, "use_flight_size": true,
      "minimum_aircraft_required": 1, "on_station": 4
    },
    {
      "id": "next", "name": "Relay", "type": "support",
      "reference_point_guids": ["RP1","RP2"], "after": ["first"]
    }
  ]
}
```

- Preview needs no game. It checks syntax, duplicate names/assignments, cycles, fixed-flight
  thresholds and point names. It cannot check that a live object exists or that CMO will fly.
  Include the scenario GUID, confirm player identity and inspect current assignments. Only set
  `allow_reassignment` to move units intentionally. Preview is not an authorization token.
- Use 1–8 new missions per batch, at most 48 units and 48 new points total. For patrol (3+) or
  support (2+) use ordered [latitude, longitude] vertices without repeating the start, **or**
  existing RP GUIDs, not both. A strike needs a subtype; use player contact GUIDs for any
  initial targets. To defer targeting, keep it inactive until targets are assigned and checked.
  A ferry needs a friendly destination on the player's own side. Use the schema for exact enums.
- `after` names plan-local aliases (including forward references). CMO evaluates **all**
  predecessor completions. It neither activates an inactive mission by itself nor transfers units.
  This differs from a unit's multi-mission queue. Avoid a permanent patrol as a prerequisite
  unless its completion is defined. Set completion criteria with the planner tools.
- Missions start inactive; `active: true` requests activation after batch setup. A fixed flight
  size of four and minimum of one means four aircraft; `on_station` counts individual units.
  Optional `flight_plan: {"mode":"takeoff","at":"2026/05/23 10:30:00"}` (or `tot`) requests
  new flights after assignment. Use only for a timed plan; regular patrol need not generate one.

`cmo_plan_apply` returns **one** receipt. While paused it waits in the normal queue. Keep
the request ID, wait for it in an authorized running window or use a pulse covering all pending
IDs. One Lua callback does the batch; this does not mean one tick of elapsed time. Check
`operation.state`, `result.status`, `verified`, per-mission GUIDs and stages. Preflight can
reject before edits. On `partial`, **do not replay**: read `stopped_at`, `detail`, inspect
the mission and points (including the last attempted name), then correct just the remaining
work. Earlier edits, including some activations, may persist.

## Inspect actual execution

Use `cmo_mission_execution_get(mission_guid=...)` during a running window. Compare
`mission` settings and flight count with `progress`, readiness, conditions and `units`:

- `mission.assignment_entries` is the raw list length. CMO can return an airborne flight
  **and** its four aircraft. `progress` counts non-group members and lists group GUIDs
  separately. Check `complete`. Follow `next_unit_offset` (32 entries/page maximum). For
  multiple pages merge by GUID, excluding Group containers. Do not add partial pages if
  membership changed. Null is unknown. A missing member alone is not a loss.
- Active, assigned, operating, inside an area and actually on station are different.
  `coverage_basis` distinguishes CMO area tests from a local polygon estimate. Coverage
  is not proof of engagement, continuous presence or meeting the mission objective.
  If a mission appears stalled, examine timings, dependencies, actual loadouts and readiness,
  not just the acceptance of the initial command.

## Compare a checkpoint or wait for a change

1. While running, call `cmo_situation_delta()` **before** the action. This records score,
   contacts and the mission list. Use `mission_guids` (up to 8) for detailed progress and
   members, or `unit_guids` (up to 32) for particular units. A focused mission list cannot
   detect additions outside the selection. Use an unfiltered list for additions/removals.
   Use mission focus at launch, after reassignments and to assess coverage. For frequent
   checks on a few specific units, select their IDs directly. A unit-only watch will not
   discover newly assigned members. Change focus by starting a new baseline.
2. After the action, pass only `cursor` to `cmo_situation_delta` for one comparison,
   **or** use it with `cmo_watch` while CMO runs. A watch without a cursor establishes a
   fresh baseline. For messages, carry a separate `cmo_message_log_read.next_cursor` from
   before the action, using the exact player side and including unscoped lines.

Example `cmo_watch` input after a mission-focused baseline:

```json
{
  "cursor":"CHECKPOINT",
  "conditions":[{"type":"unit_started"},{"type":"coverage_changed"},
                {"type":"scenario_message","contains":"Exercise"}],
  "message_cursor":"NATIVE_CURSOR",
  "timeout_seconds":30, "max_simulation_seconds":300, "pause_on_match":false
}
```

- Conditions are OR. Use exact event types in the tool schema. Specify a consistent mission
  focus for coverage; select own members for unit events. `guid` narrows object events.
  `contains` matches a case-insensitive literal in player/unscoped log text, not a regex.
  Omit `message_cursor` unless conditions include `scenario_message`. Without a native
  cursor, logging starts at the first log read, not at the situation baseline.
- Keep three positions separate. `delta.cursor` is for state; `message_cursor` continues the
  watch **past every scanned entry**, including nonmatches. For a complete log, keep the
  `next_cursor` from your own `cmo_message_log_read` calls. If you need to replay just this
  watch, use `cmo_message_log_read(side_name=<player>, cursor=<log_replay_cursor>)` and page
  forward. It can include later entries too. Never move your full-log cursor to a filtered
  watch's end merely because the watch timed out.
- Check `filtered_message_count` even if `messages=[]`. For example, waiting for "destroyed"
  can skip five entries including a near miss. A message-only match returns `reason=matched`
  and nonempty `messages` with `matched=[]`: that last list holds only state changes.
- Read `reason`, `matched`, `messages`, `dialog`, `delta` and warnings. A message can cause a pause:
  inspect returned messages even for `paused` or `modal`. Check the end report before any
  resume. `end_report_available` without a baseline is only the last bound report. A blocked
  Scenario End dialog may require an acknowledgment before a report exists.
  Follow [the dialog procedure](../SKILL.md#handle-an-unexpected-stop) even if the log is empty.
  Popup pages are in the acknowledgment's `dialog.messages`, not the watch's native `messages`.
- Only use `pause_on_match` for an important decision; verify `pause_verified`. The watch
  never resumes, changes rate, or runs after return. Each comparison takes time. A short
  event can go unseen. Neither timeout nor simulation limit proves nothing happened.
  The simulation budget counts from the supplied checkpoint or first sample. A match can
  already be past the limit; check `simulation_overshoot_seconds` and reassess at the returned time.
- Continue with the latest `delta.cursor` and `message_cursor` if provided. Check
  `truncated`, `unavailable`, missing IDs and `change_count`. Narrow an incomplete watch
  or read the dedicated lists. A vanished track is not a confirmed kill. Only the last 32
  checkpoints on the same MCP server survive. For a changed focus, a reload, a different
  side, a rewind or an expired cursor, verify identity and take a new baseline.
