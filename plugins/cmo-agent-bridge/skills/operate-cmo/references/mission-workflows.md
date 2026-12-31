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
  `allow_reassignment` to move units intentionally. Moving the last aircraft off a flight
  can remove that flight from the old mission. Check both missions when the plan matters;
  reassignment back is not an undo. Preview is not an authorization token.
- Use 1–8 new missions per batch, at most 48 units and 48 new points total. For a patrol
  polygon (3+) or support track (2+) use ordered [latitude, longitude] points without repeating
  the start in `area`, **or**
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
IDs. One Lua callback does the batch, including assignment checks and any flight generation.
For several missions, many assignments or other queued work, budget the pulse for the **whole**
queue. If a longer 1x window is acceptable, use e.g. `timeout_seconds=30` instead of the 10 s
default. The pulse stops early on completion. If time is tight, keep the short bound and check
the same IDs after pausing. A timeout alone does not tell you whether the plan succeeded.

Check `operation.state`, `result.status`, `verified`, per-mission GUIDs and stages. Preflight can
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
  A Support mission follows an ordered track, even when it loops. In `cmo_mission_execution_get`,
  compare `mission.track` (when available) and the remaining unit course with successive
  positions. `operating_in_area=null` is expected for a track; do not treat it as zero or
  a reason to reassign units. An operating count can still change.
  If a mission appears stalled, examine timings, dependencies, actual loadouts and readiness.
  If operating count stays flat despite a higher `on_station` setting and available members,
  read `one_third_rule` via `cmo_mission_get`. Review the intended rotation before changing
  it; a verified setting does not guarantee that many launches. Check again after transit.

## Supervise several missions at once

While running, start with `cmo_mission_snapshot({})` for the player side, especially where
more than 32 members would need several detail polls. Each call samples one game time.
The first is a baseline; pass its `cursor` to the same tool for contact and mission changes.
Read the current rows even without changes. Use a separate detail baseline for unit events.

- `mission_summaries` counts individual members. Groups are separate. A member listed on
  two missions counts on both; top-level `units_seen` counts the member once. `assigned` is
  null for an incomplete roster. Do not add overlapping states: an aircraft can be operating,
  inside the area and returning at the same time. A positive timer need not mean Readying.
  A landed unit can retain an RTB state label. Confirm `operating` before counting it as returning.
- `operating_in_area` uses CMO area membership; null means no count. Support tracks do not
  define an area. `fuel_percent` groups units by remaining fraction (<25%, 25–<50%, ≥50%).
  Mixed fuel types or unusable readings are unknown. `weapon_states` are CMO labels, not
  ammo counts; "None" alone tells you nothing about remaining rounds. Use `attention` IDs
  (8 per mission, see `attention_omitted`) as leads for detail queries, not automatic orders.
- Check `contact_summary.complete`, `truncated` and `unavailable`. Global limits are 24 missions
  and 512 distinct member lookups including groups, also subject to a byte budget. Narrow with
  `mission_guids` (up to 8) on a fresh baseline; page a single huge roster with
  `cmo_mission_execution_get`. Missing evidence is not a loss or zero coverage.

Example `cmo_watch` input with the snapshot cursor and an actual mission GUID:

```json
{
  "cursor": "SNAPSHOT_CURSOR",
  "conditions": [
    {"type":"contact_entered","contact_type":"Air","posture":"H"},
    {"type":"coverage_below","consecutive_samples":2},
    {"type":"mission_completed","guid":"MISSION_GUID"}
  ],
  "max_simulation_seconds":7200, "timeout_seconds":45, "pause_on_match":false
}
```

- First match wins (OR). `contact_entered` matches a newly seen or reclassified track
  entering the filter, not an existing match at baseline. Provide type, posture or both
  (AND). Use the observed type, not a platform name; H hostile, U unfriendly, N neutral,
  F friendly, X unknown. Add `guid` to follow one track. Overlapping `contact_entered`
  rules return a single match per track in the sample.
- `coverage_below` counts operating members in an active patrol area against its positive
  `on_station` or an explicit `minimum`. `operating_below` needs `minimum` and counts all
  operating members of active missions, including non-patrol tasks. Both mean strictly less
  than a number of individuals, not flights. Use `guid` for one mission. The default is two
  consecutive samples at distinct game times for the same mission and threshold **within
  this call**. The incoming checkpoint does not count. Consider launch and transit time
  before deciding a shortfall warrants action. An incomplete count cannot trigger a pause.
- `mission_completed` requires a GUID. It can match the first fresh sample if the planner
  already reports Completed. Inactive, on hold and no flights are not completion. The
  planner phase is independent of the mission switch: a flying mission can show OnHold;
  Completed suppresses both shortfall rules even if `active=true`. Check actual trigger
  readback in `cmo_operation_get`; CMO can ignore a direct phase assignment.
- Mission thresholds and completion need a snapshot cursor or no cursor. Without one, name
  up to eight missions in the conditions or omit the patrol GUID to watch all. Do not mix
  individual unit events with summary rules. Use a new baseline when changing scope.
- Inspect `reason`, `matched`, `delta`, warnings and actual elapsed simulation time. For
  `scope_incomplete` narrow the selection or check missing inputs. A wall limit (at most
  90 seconds) can return before the simulation limit. If continuing, use `delta.cursor`
  with the **remaining** simulation budget. Do not silently restart a two-hour deadline.


## Compare a checkpoint or wait for a change

1. While running, call `cmo_situation_delta()` **before** the action. This records score,
   contacts and the mission list. Use `mission_guids` (up to 8) for detailed progress and
   members, or `unit_guids` (up to 32) for particular units. Explicit IDs take priority in
   input order. Additional mission members share the same 32 places, including groups;
   overlap counts once. A focused mission list cannot
   detect additions outside the selection. Use an unfiltered list for additions/removals.
   Use mission focus at launch, after reassignments and to assess coverage. For frequent
   checks on a few specific units, select their IDs directly. A unit-only watch will not
   discover newly assigned members. Change focus by starting a new baseline.
2. After the action, pass `cursor` to `cmo_situation_delta` for one comparison,
   **or** use it with `cmo_watch` while CMO runs. A watch without a cursor establishes a
   fresh baseline. For messages, carry a separate `cmo_message_log_read.next_cursor` from
   before the action, using the exact player side and including unscoped lines.

For a recovery check, start with `{"unit_guids":["LEAD","TANKER"],"include_unit_status":true}`
and follow with `{"cursor":"CHECKPOINT","include_unit_status":true}`. Use actual GUIDs.
`unit_status` contains the current rows, including unchanged units, from the same sample as
`changes`. Match rows by `unit_guid`, not array index. The flag applies only to this call.
Omit it for changes alone. With no unit or mission focus there are no unit rows.

- `changes` tracks discrete events. An aircraft can move and burn fuel while `changes=[]`.
  Retain the preceding rows and compare at distinct `time_seconds`; a watch is not a fuel alarm.
- `omitted_unit_guids` are known IDs beyond this sample's size limit. Query them in a narrower
  scope. `missing_unit_guids` are attempted but unavailable. Neither establishes a loss.
  Check `truncated` and `unavailable` too: an entire mission roster may be unavailable.
  `progress.complete` covers that mission, not every explicit unit in a mixed request.

If you only need a snapshot, `cmo_unit_operational_status_batch` takes up to 20 unit GUIDs
in input order. Set `include_readiness=true` for sample time and the same `readiness` fields.
Empty state labels mean unreported (common on groups and facilities). Read
`ready_time_seconds` with the unit's condition and `airborne_time_seconds` with its operating
state. In `readiness.fuels` the main and external tanks can share a type. Sum current and
capacity separately within each type; do not average tank percentages. An empty list means
no readings, not empty tanks. Use individual combat status for engagement details.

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
  `contact_changed` tracks identity labels, type, classification and posture, not motion
  or damage reports. For observed damage use `cmo_contact_get` and native messages.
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
  already be past the limit. `simulation_overshoot_seconds` ends at the **last sample**,
  not when CMO subsequently stops. `pause_elapsed_seconds` is wall time spent requesting
  and verifying pause; never multiply it by `pause_rate_code` to infer the stop time.
  Read newer player messages without resuming. If the gap matters, refresh at 1x when
  resuming before relying on old contacts or coverage. A log timestamp is not a clock.
- Continue with the latest `delta.cursor` and `message_cursor` if provided. Check
  `truncated`, `unavailable`, missing IDs and `change_count`. Narrow an incomplete watch
  or read the dedicated lists. A vanished track is not a confirmed kill. Only the last 32
  checkpoints on the same MCP server survive. For a changed focus, a reload, a different
  side, a rewind or an expired cursor, verify identity and take a new baseline.
