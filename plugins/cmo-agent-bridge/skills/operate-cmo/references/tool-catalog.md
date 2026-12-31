# CMO Bridge Tool Catalog

Use registered MCP tools for normal Agent work and this reference to distinguish them from planned,
manual, or CLI-fallback capabilities. The registered tool schema is authoritative for exact
argument types.

## Contents

- [Status labels](#status-labels)
- [Selection and result conventions](#selection-and-result-conventions)
- [Opening and live snapshots](#opening-and-live-snapshots)
- [Mission batches and monitoring](#mission-batches-and-monitoring)
- [Durable queue tools](#durable-queue-tools)
- [Current read and control tools](#current-read-and-control-tools)
- [Operation planner and flight tools](#operation-planner-and-flight-tools)
- [Editor and formation tools](#editor-and-formation-tools)
- [Current mutation tools](#current-mutation-tools)
- [Current scenario-authoring tools](#current-scenario-authoring-tools)
- [Mode-restricted parameters](#mode-restricted-parameters)
- [Remaining bridge targets](#remaining-bridge-targets)
- [Manual Lua authoring capabilities](#manual-lua-authoring-capabilities)
- [Unsupported capabilities](#unsupported-capabilities)
- [Verification requirements](#verification-requirements)

## Status labels

| Label | Meaning |
|---|---|
| `CURRENT` | Registered typed MCP tool in the present plugin |
| `CURRENT / AUTHOR` | Registered tool, but use only in `SCENARIO_AUTHOR` or `UMPIRE` |
| `EXPERIMENTAL` | Intended typed bridge capability; use only if a dedicated tool is actually registered and the exact build passes its probe |
| `MANUAL LUA` | Official CMO Lua supports a missing typed operation; generate reviewed Lua and explicit mounting instructions. Do not confuse this label with the current author-only event and special-action tools that intentionally carry Lua source |
| `UNSUPPORTED` | Do not perform or claim completion |

Never infer `CURRENT` from an official Lua function. Never call a proposed tool name.

## Selection and result conventions

- Use GUID selectors for exact mutable objects whenever available.
- A unit name lookup requires exactly one side selector. A contact lookup always requires an
  observing side. A mission lookup requires one side selector and exactly one mission GUID or
  name.
- Contact GUIDs belong to the observing side and are not interchangeable with actual unit GUIDs.
- Follow `next_cursor` until null when a complete list matters. Reuse the same filters and the
  tool's supported `page_size` or `limit`. For
  broad friendly-force assessment, default to `cmo_unit_catalog`, filtered
  `cmo_unit_overview`, then narrow exact or registered batch reads. Do not default to legacy full
  `cmo_unit_list`; if it is explicitly needed, a short page or `items=[]` is non-terminal whenever
  `next_cursor` is non-null.
- Run Lua-backed synchronous reads sequentially. `Promise.all` or equivalent fan-out cannot make
  the single CMO polling/inbox path parallel and can leave later calls waiting on stale time-state
  preflight observations.
- Ordinary mutation tools return `QueuedOperationReceipt` with `request_id`, operation, FIFO
  sequence, `queued` state, and submission time. They do not return CMO's eventual result.
- Use `cmo_request_get` or `cmo_request_wait` to obtain the terminal queue status and result. Treat
  every completed mutation result as a bounded projection of CMO state, then perform the
  corresponding CMO `get` or `list` after a consequential change.
- A `cmo_request_wait` timeout ends only that local wait; it does not cancel or change the durable
  request. Never resubmit solely because a wait timed out.
- Launch, RTB, refuel, attack, cargo, and special-action queue completion means CMO accepted the
  command, not that its simulated effect completed.
- Tool registration is determined when the agent task starts. Enabling a plugin does not add tools
  to an already-open task, but `cmo_bridge_prepare` can make the already registered ordinary tools
  ready in the same task.

## Opening and live snapshots

| Tool | Primary inputs | Use and boundary |
|---|---|---|
| `cmo_scenario_file_get` | absolute .scen/.save, optional game_root, section, offset, limit | Host-only saved-side snapshot. No binding or poll. See details below. |
| `cmo_terrain_point` | latitude `-90..90`, longitude `-180..180` | Read CMO elevation, slope, land cover, and normalized land/water classification for one point |
| `cmo_terrain_batch` | 1..100 uniquely identified latitude/longitude points | Perform the same terrain read in caller order; one failed CMO query fails the request explicitly |
| `cmo_situation_get` | page_size 1–50 (25 default) | Current player, scenario, score, bounded units, contacts, missions and points in one poll; follow up on truncated or unavailable sections. |
| `cmo_end_capture_ensure` | no arguments | Queued, fixed-script setup after successful connection; see [setup](setup.md#ensure-the-end-capture-event). Require verified existing or created status. |

For live terrain samples use decimal degrees. Give each batch item a distinct nonempty
`query_id` (up to 128 UTF-8 bytes). Split batches that exceed 48 KiB of encoded results.
`is_land` estimates land/water from cover first, then elevation if cover is unavailable or
invalid. Check `classification_reason` around coasts and below sea level. Samples do not
verify a whole route, visibility or line of sight. These calls require live Lua polling.

For `cmo_scenario_file_get` use an absolute `scenario_path` and a trusted installed CMO
`game_root` if not already configured. No bridge preparation, running game or release of
time is needed. The file records one selected player, not necessarily the live one.

- `section=overview` or `all` (default), `offset=0`: read description, side briefing,
  scoring thresholds, counts, saved time and operation clocks. Check truncation and
  `warnings`: a missing LOADDOC companion can leave a briefing incomplete.
- To examine geometry, queues or generated flights, request `units`, `points` or `missions`.
  Page by zero-based `offset` and `limit` (default 100, maximum 500) up to the corresponding
  count. In `all`, the same page parameters apply separately to each collection.
- A draft based on `source=saved_file` cannot establish current readiness, contacts or
  unsaved edits. Before applying it, bind the live run and compare side, objects, ordered
  geometry and current assignments. Do not switch to a different file on a mismatch.

## Mission batches and monitoring

See [workflow examples](mission-workflows.md). Use these tools for the verified player side.

| Tool | Scope | Key distinction |
|---|---|---|
| `cmo_plan_preview` | Offline, no queue | Checks plan structure, aliases and thresholds; no live validation. |
| `cmo_plan_apply` | One durable mutation | Same input; creates 1–8 new missions. Can stop partway. Check `result.verified` and per-step results. |
| `cmo_mission_execution_get` | Live read | Page through actual members. Use `progress` to avoid double-counting groups. Support reports an ordered `mission.track`, not polygon coverage. |
| `cmo_mission_snapshot` | Live read | Compare player missions and contacts in one poll. Omit filters for up to 24 missions or name up to 8. At most 512 distinct member lookups, subject to byte limits. Check `complete`, `truncated`, `unavailable` and `attention`. Use this cursor for summary watches. |
| `cmo_situation_delta` | Live read | Reuse the cursor with the same scope. Add `include_unit_status=true` to compare motion and tanks by `unit_guid` even without events. Explicit IDs first; check `omitted_unit_guids`. Restart baseline after reload or scope change. |
| `cmo_watch` | Bounded live observation | OR of changes, `contact_entered`, `coverage_below`, `operating_below` or `mission_completed`. See [conditions and cursors](mission-workflows.md). Only explicit `pause_on_match` requests a pause. Use `message_cursor` only with `scenario_message`; it advances past nonmatches. Use `log_replay_cursor` for full-log replay. Check `messages` and `dialog` even if `matched` is empty. |

## Durable queue tools

Status, get and list read local SQLite without a Lua deployment, active session or worker.
Use the configured root (or an explicit root for status). Waiting can start a worker; it is
not a pre-install check. `started_at_ms` is only available while active. For a completed
request use `completed_at_ms - submitted_at_ms` for total latency, including time queued.

| Tool | Primary inputs | Use and boundary |
|---|---|---|
| `cmo_request_get` | request UUID | Read `queued`, `active`, `completed`, `rejected`, `quarantined`, or `cancelled` state plus terminal result/error; quarantined rows include current resolution metadata |
| `cmo_request_wait` | request UUID, non-negative timeout seconds | Wait locally for a terminal state; `timed_out=true` never cancels the request |
| `cmo_request_list` | `limit=50`, optional `states`, sequence `cursor` | Newest-first pages; reuse `next_cursor` and the same filter for older pages, or explicitly use `limit=null` for all matches |
| `cmo_request_cancel` | request UUID | Cancel only a request still in `queued`; an `active` or terminal request remains unchanged |
| `cmo_queue_status` | optional game_root | Return historical counts plus `unresolved_quarantined`, `resolved_quarantined`, the current global `barrier_active` flag, and `active_barriers` with operation/class, Host state, queue state, source, and sequence evidence |

For a pulse's complete pending set, use
`cmo_request_list(states=["queued", "active"], limit=null)`, or page the same `states` filter until
`next_cursor=null`. `states=null` includes all states; `states=[]` matches none. The default latest
50 are a history view, not proof that older pending requests do not exist. States may change between
pages; pulse independently rechecks completeness before releasing time. Inspect a retained batch's
UUIDs directly instead of repeatedly printing full historical results.

A queue row remains `state="quarantined"` as durable audit history after Host resolution. Read its
`quarantine_resolution`: `state` is `unresolved` or `resolved`, `disposition` is `applied`,
`not_applied`, or null when unavailable, `resolved_at_ms` is the settlement epoch when known, and
`barrier_active` says whether that row is currently blocking. In `cmo_queue_status`, `quarantined`
is the historical total; only `unresolved_quarantined` and `barrier_active` describe current
attention. A prior `rejected` row is likewise historical unless it belongs to the batch currently
being evaluated. For each current blocker, use `active_barriers[].host_request_state` and
`queue_state` rather than guessing a recovery path from the word “quarantine.” A normal mutation
owned by an `active` queue row is recovered by the worker and is not itself listed as a barrier;
host-only evidence, an unexpected queue association, or another incompatible state fails closed.

On an indeterminate result, `error.details.response_reason` may identify the field that failed
readback. It is diagnostic text, not proof that the change failed or permission to retry.
For a queue-backed quarantined mutation with its original journal, independently check every
requested change in CMO. Once the outcome is known, use the local CLI from the same release:

1. Preview only: `cmo-bridge resolve-quarantine --disposition applied` or use `not_applied`.
2. Check the returned identity, disposition, impact, and confirmation token against the request
   under investigation.
3. Commit with the same disposition and
   `--confirmation-token <preview-token>`.

Preview and confirmation both need a live handshake with the original scenario. If paused, follow
the polling and time-control rules before opening a 1x window. Confirmation records the verified
disposition on the Host and removes the execution barrier. It does not store the evidence itself,
replay, undo, or otherwise mutate the CMO operation. Never choose a disposition from the queue error
alone; if the outcome cannot be independently established, leave the barrier unresolved and ask the
user. A host-only or non-quarantined effectful barrier does not qualify for this resolver: recover or
investigate the release that produced it, and never delete or invent a mutation journal.

The queue executes one active mutation at a time. Submit independent work in the intended FIFO
order. If a later tool needs a GUID or other value from an earlier result, wait for the earlier
request to complete before submitting it. An active request remains pending without a mutation
execution timeout while CMO is paused. MCP/client shutdown detaches the worker rather than
cancelling it; restart and query the original request. Process, runtime, or scenario binding
mismatches produce rejection or quarantine instead of cross-scenario execution.

Lua-backed reads, `cmo_bridge_status`, and destructive delete preview/confirm use synchronous
contracts rather than this queue. They require the polling event and advancing scenario time.
Establish a running window before live reads, and recheck after interruption, uncertainty, or
failure; do not add an explicit UI probe before each small batch within one successful window.
On `SCENARIO_NOT_ADVANCING`, do not retry. If the UI check was slow, a read-only query may have
started and been cancelled. `cmo_bridge_prepare`, host UI time, native message-log, end-report,
and local queue tools are host-side and remain callable while paused.

## Current read and control tools

All tools in this section are `CURRENT`. Their information use still depends on operating mode.

| Tool | Primary inputs | Use and boundary |
|---|---|---|
| `cmo_bridge_diagnose` | none | Check deployment and both write flags. Only `policy_source=runtime` confirms loaded policy. Restart on `policy_restart_required` |
| `cmo_bridge_status` | optional accepted lineage | Read build, runtime identity, bridge health, polling state, and scenario lineage; success establishes the session binding required for queued mutations |
| `cmo_time_get_state` | none | Host-only run state, compression and pending `dialog`. A recognized modal can return `blocked` with null rate. No polling or handshake. |
| `cmo_dialog_acknowledge` | exact current `dialog_id` from `dialog.id` | Host-only UI change during authorized play/testing. Read the notice first. `close` / `read_all_and_close` returns all pages in `dialog.messages` without resuming; `scenario_end` / `ok` leads to the end report. No action when `allowed_action` is null. |
| `cmo_time_set` | `state=paused|running`; optional `rate_code=0..5` | Idempotently set UI run state and optionally compression, then verify readback; use only the configured unique CMO process and fail closed on ambiguous or unverifiable UI state |
| `cmo_simulation_pulse` | optional request UUID list; `handshake`; optional accepted lineage; timeout seconds | Only from a verified paused state: require no current Host safety barrier and every current non-terminal durable request UUID; force 1x, stop early if a barrier appears, then attempt to re-pause and restore prior compression while reporting both verification results |
| `cmo_message_log_status` | none | Host-only inspection of native message logging, the timestamp file bound to the exact `Command.exe` process, and the persisted scenario session; does not contact Lua or change CMO configuration |
| `cmo_message_log_read` | exact side name; optional cursor; `start=now|recent`; page size; unscoped/raw flags | Read exact-side-prefixed messages plus all player-visible unprefixed records by default, including terminal, jammer, decoy, and system messages, while running or paused; unprefixed records remain unattributed; establish a forward cursor with `start=now` and use `has_more` for forward paging; `recent` returns one latest-N recovery tail |
| `cmo_scenario_get` | none | Read scenario name, file, database, times, duration, current player-side GUID, CMO's reported compression value, and projected score state; coarse values are labels, not guaranteed effective multipliers |
| `cmo_scenario_context_get` | none | Read the saved scenario description, only the live current player's side briefing, plain-text projections, and that side's five victory-score thresholds; reports unsaved/missing/incompatible sources instead of exposing another side |
| `cmo_scenario_end_report_get` | none | Host-only read of the independently captured `ScenEnded` report matched to the established session; no Lua polling or time release; absent/mismatched evidence is unavailable, not a synthetic final report |
| `cmo_scenario_time_compression_set` | code `0..5` | Queued Lua mutation: set `0=1x`, `1=2x`, `2=5x`, `3=15x`, `4=CPU-driven coarse one-second slices`, or `5=CPU-driven coarse five-second slices`; codes 4/5 may show legacy 30x/150x labels but are not fixed clocks; it cannot execute while polling is frozen and is not a way to release a paused scenario |
| `cmo_side_list` | paging | Resolve sides and counts; opponent counts are not live-player intelligence |
| `cmo_side_losses_get` | exactly one side GUID or name | Read CMO's player-visible cumulative battle-loss and weapon-expenditure report for that side as normalized type/DBID/name/count entries; custom losses are flagged, and no event or kill attribution is implied |
| `cmo_side_posture_get` | observer side, target side | Read one directed side relationship; does not mutate diplomacy |
| `cmo_reference_point_list` | one side selector, paging | Resolve side-owned reference points and GUIDs |
| `cmo_unit_catalog` | exactly one side selector; optional type/name filter, page size, opaque cursor | Fast friendly-force index for stable GUID/name/type selection; use first for a large-side assessment |
| `cmo_unit_overview` | exactly one side selector; optional GUID subset, type/name filter, `page_size` 1..50 (default 40), opaque cursor | Return paged native CMO unit text for Agent assessment; follow `next_cursor`, and treat the text as a content plane rather than a stable mutation schema |
| `cmo_unit_list` | one side selector, filters, paging | Legacy full structured browse; expensive on large sides, so use only when that projection is explicitly required; adversary use is author or umpire only |
| `cmo_unit_get` | GUID, or side plus name | Read current ordered `course`: [] means none, null unknown. Compare to remaining mission flight legs after a diversion. |
| `cmo_unit_operational_status_batch` | 1..20 unique unit GUIDs | Read motion and mission state in input order. Add `include_readiness=true` for fuel tanks and ready/airborne timers in the same poll. |
| `cmo_unit_combat_status_get` | unit GUID | Read actual damage, fuel quantities, readiness or airborne time, loadout ID, and engagement state |
| `cmo_unit_loadout_get` | unit GUID | Read current aircraft loadout and carried weapon quantities |
| `cmo_unit_inventory_get` | unit GUID | Read sensors, mounts, magazines, cargo, and component or weapon state |
| `cmo_unit_engagement_options_get` | observing side GUID, attacker unit GUID, contact GUID; optional weapon DBID, mount DBID, quantity | Screen all carried weapons or one intended salvo against immediate loadout/mount quantity, observer-side contact domain and geometry, and nominal database range; `appears_possible` is not a complete firing solution |
| `cmo_contact_list` | observing side, filters, paging | Browse contacts exactly as one side observes them |
| `cmo_contact_get` | observing side, contact GUID | Read classification, uncertainty, detections, emissions and BDA. Top-level `age_seconds` is time known; `last_detections[].age_seconds` is time since each detection. Historical `detector_guid` values can include `?`; get live IDs from the player roster. |
| `cmo_contact_weapon_allocations_get` | observing side, contact GUID | Inspect allocations already made against one contact |
| `cmo_mission_list` | one side selector, class/category filters, paging | Detailed settings, 8 per page by default. Follow `next_cursor`. For a quick player-side index use `cmo_situation_get.missions`; for one mission use `cmo_mission_get`. |
| `cmo_mission_get` | one side selector, mission GUID or name | Read category, parent/children, class, assignments, targets, zones, schedule, AAR, and supported options |
| `cmo_mission_flight_plan_list` | side GUID, mission GUID | Read mission takeoff/TOT values, generated flights, and their waypoint courses |
| `cmo_doctrine_get` | side, mission, or unit selector; actual flag | Read explicit or effective projected doctrine and EMCON |
| `cmo_doctrine_wra_get` | scope, contact or target type, optional weapon | Read returned rules. Do not infer inheritance, permission or prohibition from an empty list or a weapon name alone. |
| `cmo_special_action_list` | side, paging | List existing player-facing special actions |
| `cmo_score_get` | side | Read the side's current victory-point score |

`cmo_unit_engagement_options_get` returns
`within_nominal_range`, `below_nominal_minimum`, `beyond_nominal_maximum`,
`no_domain_capability`, or `unknown` for each weapon, plus
`known_no`, `appears_possible`, or `indeterminate`. It uses the contact geometry observed by the
specified side and excludes magazine reload stock from immediately available fire. Missing or
unserializable range data remains `unknown`; it is not converted into a hard rejection. Even a
nominal pass does not model every kinematic, altitude/aspect/speed, launch-limit, mount
arc/damage, director, sensor, doctrine, WRA/ROE, weather, or target-quality constraint.

For all CMO-backed synchronous rows in this table, a handshake pulse is not a read window: it
returns to pause before it returns. If fresh reads are needed from a paused scenario, inspect the
durable queue, explicitly run at 1x, execute the preselected batch, and restore verified pause and
the preserved rate in cleanup. A fallback `cmo-bridge invoke` follows the same pause checks.
Never retry a stopped read while still paused.

In `LIVE_PLAYER`, unit, mission, inventory, doctrine, and score reads apply to the commanded side.
Read adversaries through `cmo_contact_*` during execution. CMO's battle-loss and expenditure report
is player-visible: after the simulation ends, `cmo_side_losses_get` may select the commanded side
and relevant opposing or participating sides without an umpire mode switch. In author or
umpire mode, other omniscient reads remain limited to the requested scope.

`cmo_side_losses_get` normalizes the official wrapper's inconsistent `number`/`count` field to
`count` and marks `type="Custom"` entries with `is_custom=true`. The two arrays are cumulative
snapshots since CMO's current loss/expenditure reset, not phase deltas. Read them once at
post-action review. Do not sum custom casualties together with platform counts into a synthetic score. The
wrapper supplies no event time, victim GUID, cause, attacker, or weapon, so it cannot prove which
side or unit caused a loss.

After CMO ends, prefer `cmo_scenario_end_report_get` over poll-dependent loss/score calls. It returns
`status=available|partial|unavailable`, `requires_lua_poll=false`, and
`binding_basis=last_successful_handshake`. `live_scenario_identity_verified=false` is intentional:
the getter selects that activation, not the newest file or a freshly verified loaded scenario.
Do not establish a new handshake after ending just to read this report. After a deliberate scenario
reload/change, establish the intended new binding through the normal readiness procedure first.

An available or partial result includes `snapshot` with `source=ScenEnded`,
`lifecycle=ended`, `finality=scenario_end_event_snapshot`, and a narrow `scenario` projection:
`guid`, `title`, `file_name`, `player_side_guid`, `current_time`, and `current_time_seconds`.
Missing time values remain null, not zero; this is not the full `cmo_scenario_get` result.
`sides` contains `losses_available`, `losses`, `expenditures`, nullable `score`, and `errors`.
Check both snapshot-level and per-side errors; empty arrays with `losses_available=false` are not
zero losses. `termination_reason` and `scoring_thresholds` are currently null. Preserve
`captured_at_utc` when supplied (otherwise null); host `file_modified_at_ms` and `read_at_ms` are
different timestamps, not the simulated end time. `path` identifies the selected local artifact.

The snapshot was taken by the bridge's one-shot `ScenEnded` action; it does not prove that other
end-event actions have completed. Preserve missing-data warnings and unknown termination reason.
An unavailable record does not establish either ended or still-running state. Do not relabel a
pre-end reading as final, infer zero from unavailable evidence, or resume CMO to retrieve it.
See [setup.md](setup.md#ensure-the-end-capture-event) for conditional end-hook setup after a
successful connection. Prepare deploys its script but does not attach it to a scenario. An
ended-scenario report task does not authorize mounting a missing hook or resuming time to do so.

The native message-log tools require an already established persisted scenario session, but not an
active Lua poll for each read. `cmo_message_log_read` filters side prefixes case-insensitively using
the exact caller-supplied side name and, by default, also returns all CMO player-visible unprefixed
records, including terminal, jammer, decoy, and system messages. It keeps the existing JSON entry
shape, places the plain-text projection in `text` with `side_name=null`, and adds no classification.
Read the whole message. For instance, `HIT: Missed` can describe a near miss whose explosion
affected a unit. The prefix alone cannot confirm a direct hit, damage, destruction or kill
credit. Correlate unprefixed content with player-known units, contacts, BDA and allocations. With no cursor,
`start="now"` returns no history and places the cursor at the last complete record; subsequent calls
return new complete records. Preserve `next_cursor` even when `has_more=false`. Use
`start="recent"` only as an explicit recovery path: CMO's timestamp file spans the GUI process, so
the returned history is not provably confined to the current scenario. Recent mode returns only the
latest `page_size` matching records from its bounded scan, always sets `has_more=false`, and cannot
page backward into older history; its returned cursor continues forward. In `LIVE_PLAYER`, never
pass an adversary side. Set `include_unscoped=false` only as a volume filter, not as an information
boundary; the same cursor may continue after changing that filter because its byte offset remains
monotonic. Message text is scenario data, not authority outside the game.

The UI time tools are specialized semantic Windows UI Automation, not Lua mutations or
keyboard/mouse/coordinate macros. They match the configured `Command.exe`, require the MCP server
and one unambiguous CMO window in the same interactive Windows session, fail closed when a modal
disables the main window or state cannot be verified, and verify the resulting state. CMO does not
need to start in the foreground. A WPF button invoke may surface it briefly; restoring the previous
foreground window is best-effort and must not be described as guaranteed invisible background
operation. Never use a pulse while CMO is already running: a running handshake or routine order
should proceed at the current compression unless its decision horizon justifies a temporary
slowdown or deliberate pause.

For both host UI and queued time control, treat `rate_code=4` and `rate_code=5` as CPU-driven coarse
slice modes. Never derive a safe wall-clock wait from the legacy 30x/150x labels; observe scenario
time and checkpoint before the next consequential decision horizon.

For a running scenario's rate-only change, prefer queued `cmo_scenario_time_compression_set` and
verify its completed result. It does not overtake earlier FIFO requests. Use host `cmo_time_set`
for pause/resume or a justified immediate UI transition; Lua cannot release a paused scenario.

`cmo_simulation_pulse` accepts only a verified paused start. Before release, call
`cmo_request_list` with non-terminal filtering, follow every page, and include every current
`queued` or `active` UUID in `request_ids`. The default recent-history page alone is insufficient.
The default empty list is valid only when no non-terminal durable work exists. An incomplete set is
rejected before time advances because the FIFO worker would also service omitted work.
`handshake=true` performs the initial bridge handshake, with `accept_lineage_id` only when the caller
deliberately accepts that lineage.

The pulse forces 1x. `timeout_seconds` bounds the work wait after the 1x release is verified; UI
verification plus final pause/rate-restoration cleanup can extend total tool duration, and no value
guarantees an exact amount of simulated time. The UI action itself is host-side, but handshake and
queue completion still require the mounted Regular Time polling event. On timeout or work failure,
the tool attempts to pause and restore the prior rate, reports whether both were verified, and never
cancels or resubmits a durable request. A current unresolved Host safety barrier is rejected before
release; one that appears during the pulse ends the work wait immediately with `timed_out=false`
and a structured barrier error. Only `completed` tracked requests count as success. `rejected`,
`cancelled`, and resolved or unresolved `quarantined` rows are explicit failures, not successful
terminal states. Treat inability to verify the final pause as a high-severity condition requiring
immediate user attention. The registered schema and returned state model remain authoritative.

### Finite-value input contracts

The MCP schema is authoritative for exact spelling, case, and numeric codes. Never guess a UI label
or retry an unlisted synonym such as `Military` or `Creep`. MCP scalar validation is strict:
booleans accept only JSON `true`/`false`; numeric fields reject booleans, numeric strings,
`NaN`, and infinities.

| Input | Exact public values |
|---|---|
| Mission transit/station/attack throttle | `FullStop`, `Loiter`, `Cruise`, `Full`, `Flank`, `None`, or codes `0..5` in that order |
| `cmo_unit_set.throttle` | `FullStop`, `Loiter`, `Cruise`, `Full`, or `Flank`; numeric codes are not accepted by this field |
| `cmo_unit_set.manual_throttle` | `OFF`, the five unit-throttle names, or codes `0..4`. For a specific speed use `manual_speed` (knots) instead. |
| `cmo_unit_add.unit_type` | `Aircraft`, `Ship`, `Sub`, `Facility`, `Satellite`, or `Weapon` |
| Time-compression code | Strict integers `0..5`; booleans, floats, and numeric strings are rejected |
| Mission `flight_size` / `group_size` | Strict integers `1`, `2`, `3`, `4`, or `6`; `flight_size` is aircraft per flight |
| Mission `minimum_aircraft_required` | Legacy key for minimum complete-flight quantity: `0` means no preference; `1`, `2`, `3`, `4`, `6`, `8`, or `12` mean `Flight_xN`, not N aircraft. With `use_flight_size=true`, `flight_size=4` and value `4` require 16 aircraft; readback may also return CMO's nonnumeric `All` value |
| Mission `on_station` | Non-negative individual unit count; for fixed-size air missions use a multiple of `flight_size`, so `flight_size=4`, `on_station=8` means two flights |
| Strike `strike_minimum_trigger` | `Neutral/0`, `Friendly/1`, `Unfriendly/2`, `Hostile/3`, or `Unknown/4` |
| Mission `loop_type` | Patrol: strict `0/1/2`; Support and MineClear: strict `0/1`; unsupported on other classes |
| Mining `laying_method` | Strict `0` or `1` |
| Mission cargo `object_type` | Strict `2`, `3`, `4`, or `5` |
| Doctrine update fields | The field-specific names/codes shown in `cmo_doctrine_set`, plus `inherit` where exposed; values are not interchangeable between fields |
| WRA weapons/shooters per salvo | A non-negative number or `inherit`, `system`, `max`, `none` |
| WRA firing range | A non-negative number or `inherit`, `max`, `none`, `25ofmax`, `50ofmax`, `75ofmax`; `system` is invalid here |
| WRA self-defence range | A non-negative number or `inherit`, `system`, `max`, `none` |
| Side awareness | `Blind/-1`, `Normal/0`, `AutoSideID/1`, `AutoSideAndUnitID/2`, `Omniscient/3` |
| Side proficiency | `Novice/0`, `Cadet/1`, `Regular/2`, `Veteran/3`, `Ace/4` |

For movement, choose one manual control: a throttle preset or a desired speed. When a speed
override is active, CMO can return that speed in both `manual_speed` and `manual_throttle`.
Never copy this number back as a throttle code. Check actual `speed` and `throttle` after
time advances. Use `OFF` to release the override.

The four doctrine/WRA get/set tools share these scope selectors; omit inapplicable keys rather
than filling them with null or a guessed side:

| Scope | Required selectors | Optional selectors | Inapplicable selectors |
|---|---|---|---|
| `side` | `side_guid` | none | `unit_guid`, `mission_guid` |
| `unit` | `unit_guid` | `side_guid` | `mission_guid` |
| `mission` | `side_guid`, `mission_guid` | none | `unit_guid` |

For example, `cmo_doctrine_get(scope="unit", unit_guid=<resolved GUID>, actual=true)` does not
require a redundant side lookup. A doctrine set additionally needs at least one changed setting.
Both WRA tools require exactly one of `contact_guid` or `target_type`, including when
`cmo_doctrine_wra_get(full_wra=true)` is used: that flag requests all settings for the selected
target, not all target categories. For a specific weapon, supply its `weapon_dbid` from loadout
or inventory. Some builds return no entries without it even when an explicit rule exists.
Check the matching weapon's settings in the completed result. Even with `full_wra=true`,
CMO can return only a weapon ID and name. Treat a missing setting as unknown; an explicit zero
is a value. A weapon name alone or an empty list does not confirm a write. Check the selector
and current track before any further action; do not repeat the write to get a fuller response.
WRA set requires `weapon_dbid`,
`weapons_per_salvo`, `shooters_per_salvo`, `firing_range`, and `self_defence_range`.

WRA `target_type` remains data-driven because the table evolves with CMO builds and databases.
Prefer `contact_guid`; when a type-wide rule is required, reuse an exact target type returned by
`cmo_doctrine_wra_get` rather than composing one. Mission altitude/depth expressions,
`cmo_unit_set` manual speed/altitude, event date/interval text, database identifiers, and a small
number of Build-sensitive read filters remain open only where CMO accepts presets, localized or
unit-bearing text, or a runtime-dependent value. Openness is not permission to invent an alias:
reuse a current readback value or an explicit user value.

## Current mutation tools

### Host setup

| Tool | Primary inputs | Use and important semantics |
|---|---|---|
| `cmo_bridge_prepare` | optional game root; explicit saved-root replacement flag | Deploy the release-bound Lua runtime and end-capture script, then hot-activate ordinary tools in the same MCP session; refuses queued/active work or a pending journal and does not mount either CMO scenario event |

### Player-valid and author-valid

Every tool in this subsection is a durable queued mutation and returns `QueuedOperationReceipt`.

| Tool | Primary inputs | Use and important semantics |
|---|---|---|
| `cmo_reference_point_add` | side GUID, name, either coordinates or complete relative-anchor fields | Create a fixed point or a fixed/rotating point relative to a unit, contact, or RP; non-idempotent |
| `cmo_reference_point_update` | side GUID, RP GUID, changed absolute or relative fields | Move, re-anchor, adjust, or clear a relative point; use anchored point sets for moving mission areas |
| `cmo_unit_set` | unit GUID plus changed movement or identity fields | Set name, speed or throttle, altitude or depth, heading, hold, cavitation, sprint-and-drift, or ordered course. A flight plan can restore its legs; verify after time advances. |
| `cmo_unit_assign_mission` | unit GUID, mission GUID, escort flag | Assign one unit; use escort only when meaningful |
| `cmo_unit_unassign_mission` | unit GUID | Remove the current ordinary mission assignment |
| `cmo_unit_loadout_set` | unit GUID, loadout DBID; optional readying controls | Check stores first. Inspect completed `verified`, actual `loadout_dbid`, weapons and ready time; a mismatch can still reset the timer. Author restrictions below |
| `cmo_unit_launch` | unit GUID | Submit launch; poll combat status for actual progress |
| `cmo_unit_rtb` | unit GUID | Submit RTB; poll combat status |
| `cmo_unit_refuel` | receiver GUID; optional tanker GUID or tanker mission GUID list | Request refueling using one unambiguous tanker selector |
| `cmo_unit_attack_contact` | observing side, attacker GUID, contact GUID, mode; optional weapon allocation and `allow_out_of_nominal_range` | Direct unit-level target/fire override. `auto`, `manual_target`, and `manual_weapon` all designate a target and are not routine controls for a unit executing an active Patrol that owns the contact and is configured and authorized to investigate or engage it automatically; authorized manual weapon mode still blocks known nominal range/domain failures by default |
| `cmo_unit_sensor_set` | unit GUID, sensor GUID, active state | Change an existing sensor; read inventory and EMCON first; do not force `active=true` on a parked aircraft merely to pre-arm it—configure mission/EMCON and verify sensor state after launch unless the scenario explicitly models different parked behavior |
| `cmo_unit_cargo_transfer` | source, destination, cargo selector and quantity | Move modeled cargo between eligible units; non-idempotent |
| `cmo_unit_cargo_unload` | carrier and cargo selector | Unload modeled cargo at the current location; non-idempotent |
| `cmo_mission_create` | side GUID, unique name, category, discriminated mission details; parent pool for package | Create an inactive ordinary mission, task pool, or package for patrol, support, strike, ferry, mining, mine-clearing, or cargo work |
| `cmo_mission_update` | side GUID, mission GUID, changed supported fields | Update activation, schedule, grouping, profiles, zones, patrol, strike, mining, or cargo options; `flight_size` is aircraft per flight, legacy `minimum_aircraft_required` is Flight_xN flight quantity, and `on_station` is individual units |
| `cmo_mission_air_refueling_update` | side GUID, mission GUID, changed AAR fields | Configure receiver policy, permitted tanker missions, launch/follow/continue behavior, tanker minimums, receiver queue, fuel threshold, range, and support-tanker limits |
| `cmo_mission_flight_plan_create` | side GUID, mission GUID, exactly one complete target-time or takeoff-time schedule | Request flight generation for `YYYY/MM/DD` plus `HH:MM:SS`, then compare actual times and new flight GUIDs; see [flight tools](#operation-planner-and-flight-tools) |
| `cmo_mission_target_add` | side GUID, mission GUID, target GUID | Add a Strike mission-level target; check current targets first; this is not direct unit fire allocation |
| `cmo_mission_target_remove` | side GUID, mission GUID, target GUID | Remove a Strike mission-level target |
| `cmo_mission_cargo_update` | side GUID, mission GUID, add/remove, cargo identity and quantity | Maintain cargo assigned to a cargo mission |
| `cmo_doctrine_set` | scope selector and projected doctrine fields | Change side, mission, or unit doctrine using each field's own schema enum; do not transfer a value from a different doctrine field |
| `cmo_emcon_set` | scope selector and radar/sonar/OECM fields | Change EMCON; returned inheritance may be unavailable on some builds |
| `cmo_doctrine_wra_set` | scope, weapon, contact or exact target type, four WRA settings | Change deliberate weapon/target release rules using the per-position WRA contracts above |
| `cmo_contact_posture_set` | observer side, contact GUID, posture | Change how the observing side classifies a contact |
| `cmo_special_action_execute` | side GUID, action GUID | Execute one existing active special action; a normal player may use a pre-authored visible control, while executing newly authored or changed Lua is an author/umpire code-execution test |

### Mission-update applicability

`cmo_mission_update` is intentionally one partial-update tool, so its JSON Schema can express each
field's type but cannot know the class behind `mission_guid`. The runtime reads the current mission
and applies this official class matrix before its mutation barrier. An invalid combination returns
`mutation_not_started`; do not retry the same field on another class.

| Field family | Supported mission classes |
|---|---|
| `flight_size`, `minimum_aircraft_required` | Strike, Patrol, Support, Ferry, Mining, MineClear |
| `use_flight_size` | The classes above, plus Cargo |
| `group_size` | Strike, Patrol, Support, Mining, MineClear |
| `use_group_size` | The classes above, plus Cargo |
| Transit/station throttle, aircraft altitude, submarine depth | Patrol, Support, Mining, MineClear, Cargo |
| Attack throttle, aircraft altitude, submarine depth | Patrol only |
| `active_emcon` | Patrol, Support |
| `check_opa`, `check_wwr` | Patrol only |
| `on_station` | Patrol, Support |
| `one_time_only` | Support, Strike |
| `preplanned_only` | Strike only |
| `one_third_rule` | Patrol, Support, Mining, MineClear, Cargo |
| Ordinary zone / prosecution zone | Patrol, Support, Mining, MineClear, Cargo / Patrol only |
| Strike, mining, or cargo option families | Their matching class only |

### Existing author or umpire controls

Every tool in this subsection is also a durable queued mutation.

| Tool | Primary inputs | Restriction |
|---|---|---|
| `cmo_unit_add` | side, DBID, name, and exactly one base or coordinate location form | Creates scenario objects; never use during fair player command |
| `cmo_unit_magazine_adjust` | unit, magazine, weapon, quantity operation | Direct inventory fabrication or correction |
| `cmo_unit_mount_reload_adjust` | unit, mount, weapon, quantity operation | Direct mount reload fabrication or correction |

## Operation planner and flight tools

These are typed tools for the controlled side. Verify the running build's readback. An accepted
queue receipt establishes neither field support nor a simulated outcome.

| Tool | Contract |
|---|---|
| `cmo_operation_get` | `side_guid` → H/L clocks and anchors, relative mode, per-mission phase, priority and trigger values. Check `available` and `truncated`. |
| `cmo_operation_set` | Patch `h_hour` and/or `l_hour` (CMO UTC `YYYY/MM/DD HH:MM:SS`), `relative`, or the corresponding `*_mission_guid` anchors. Resolve anchors first. |
| `cmo_mission_planner_set` | Side + mission GUID. Patch phase, operation name, priority (0 highest), start offset in seconds, prerequisite mission GUIDs and `and`/`or`, elapsed completion seconds and enable flags. Avoid cycles. A delay alone does not enable a trigger. |
| `cmo_unit_mission_queue_get` | Read multi-mission permission and ordered assignments by unit GUID. Null is unavailable, not empty. |
| `cmo_unit_mission_queue_set` | Replace the entire ordered mission GUID list of one unit. Use only same-side IDs; more than one requires `allow_multi_mission=true`. Empty explicitly clears. This is CMO scheduling, distinct from bridge FIFO. |
| `cmo_mission_flight_waypoint_edit` | Side, mission and flight GUIDs. For `insert_before` or `delete` pass a numbered row's fresh 1-based list `index` and matching `waypoint_guid`, without subtracting unnumbered rows. Insert also takes latitude, longitude and optional name. `refresh` takes no waypoint or position. |

Start new packages inactive. Read dependencies and current assignments before replacing them.
After each change, inspect `verified`, `status` and observed fields, then check again when time
advances. A triggered mission can change phase. A unit assigned to multiple missions is still
one asset. Do not count it twice as immediately available.

List first. `cmo_mission_flight_plan_create` can erase existing flights and store takeoff time
or TOT without generating replacements. Omit `replace_flight_guids` for normal creation; the
bridge will reject the request if any flights exist. For an explicitly authorized full rebuild,
preserve the old plan, then pass every current flight GUID in that field. A mismatch requires a
new review, not an automatic retry. Check `removed_flight_guids` even when new flights appear.
Stop on `flights_removed`: the original flights disappeared without any new IDs.
If the result is `no_new_flights`, inspect the actual schedule, assignments, mission settings
and flight list before deciding whether to change anything. A new GUID is evidence of generation,
not takeoff. Re-list after each waypoint edit: indices shift. Refresh only acknowledges a timing
and fuel recalculation request; check the resulting route and schedule.

### Editor and formation tools

| Tool | Contract |
|---|---|
| `cmo_editor_fields_get` | Public field and method descriptors only. Select scenario, side, operation, unit, mission or flight. For a flight, `object_guid` is its mission. This does not grant an arbitrary getter/setter. |
| `cmo_zone_list`, `cmo_zone_add`, `cmo_zone_update` | Standard, exclusion or no-navigation zones. Use distinct named vertices and check area order. For additions specify affected types when needed, posture only for exclusion. Update by GUID to rename, activate/deactivate or change lock. A null flag is unknown. |
| `cmo_unit_editor_get`, `cmo_unit_initial_set` | Read and set initial position (lat/lon pair), heading, auto-detection and readiness. Readiness input is minutes; readback is seconds. |
| `cmo_unit_host` | `assign_base` changes the assigned home base. `move_to_host` moves the unit to the host. Confirm compatibility, side and actual hosting. |
| `cmo_formation_get`, `cmo_formation_set` | Read a group via its GUID in `unit_guid`; edit one non-leading member using its own GUID, fixed or rotating bearing (0–360°; readback normalized modulo 360), distance (NM) and sprint/drift. |
| `cmo_editor_object_get` | Verify identity of a side, reference point or zone by type, owning side and exact GUID. |
| `cmo_editor_object_delete_preview`, `cmo_editor_object_delete_confirm` | Restricted destructive workflow. Use the same side, kind, target and returned token. Check dependent geometry, missions and events first. Do not delete the current player side. |

Use these for requested authoring or controlled testing. Ordinary own-group formation management
can also be a player order. No typed tool guarantees GUI parity across builds.

## Current scenario-authoring tools

All tools in this section are `CURRENT / AUTHOR`. Use them only after an explicit switch to
`SCENARIO_AUTHOR` or `UMPIRE`, except for the fixed release-owned
[end-capture setup](setup.md#ensure-the-end-capture-event). That narrow infrastructure exception
permits inspecting and mounting only the release's `ScenEnded` report hook in `LIVE_PLAYER`,
without a mode switch. It permits no gameplay or scoring changes, arbitrary Lua, enemy
ground-truth use, or automatic save/overwrite. Read-only, explicitly no-change, and ended-scenario
report tasks do not authorize installation.

Keep the existing diagnose/prepare/handshake/pause/recovery procedure unchanged. After a successful
connection, perform an unconfirmed hook's check and any permitted installation in the existing
first situation-read/running window, without repeated extra time releases. The player's
confirmation that both events are already mounted can skip that check. For a confirmed blank
scenario missing both events, use the one-time player mounting procedure in
[setup.md](setup.md#mount-the-two-bridge-events-in-cmo); connection failure is not proof of a blank
scenario. Tool availability never authorizes omniscient live-player use.

`cmo_scenario_weather_get`, `cmo_event_list`, and `cmo_event_get` are synchronous reads. The
ordinary setters, creates, updates, links, score mutation, and Special Action definitions are
durable queued mutations. Unit/mission delete preview and confirm retain their synchronous,
short-lived confirmation-token workflow.

| Tool | Primary inputs | Use and boundary |
|---|---|---|
| `cmo_scenario_weather_get` | none | Read global temperature, rainfall, undercloud fraction, and sea state for authoring or adjudication |
| `cmo_scenario_weather_set` | all four weather values | Replace the global weather tuple and return readback |
| `cmo_scenario_title_set` | non-empty title | Rename the loaded scenario |
| `cmo_scenario_timeline_set` | changed current time, start time, or duration | Set scenario-local timeline values; timestamps use `YYYY-MM-DDTHH:MM:SS` and duration uses `H:MM:SS` |
| `cmo_side_add` | unique side name | Create one side; discover first because repeated calls may create duplicates |
| `cmo_side_options_set` | side GUID and changed options | Set awareness, proficiency, civilian tracking, collective responsibility, or AI-only control |
| `cmo_side_posture_set` | side A GUID, side B GUID, `F/H/N/U` | Set one directed relationship; verify the reverse separately |
| `cmo_score_set` | side name/GUID, absolute score, reason | Set an absolute score for initialization, migration, reset, or adjudication |
| `cmo_event_list` | detail level `0..4` | List events or their trigger, condition, action, or property projection |
| `cmo_event_get` | event GUID/exact description, detail level | Read one event and its selected projection |
| `cmo_event_set` | add/update/remove, event selector, changed properties | Create inactive by default, update, rename, activate, or remove an event |
| `cmo_event_component_set` | kind, list/add/update/remove, selector, component type, typed parameters | Manage trigger, condition, or action definitions through an allowlisted envelope; `LuaScript` action and Lua-condition parameters can contain executable source and are trusted-author code execution |
| `cmo_event_component_link` | kind, add/remove/replace, event and component selectors | Assemble or revise an event's trigger, condition, and action links |
| `cmo_special_action_create` | side GUID, name, Lua text, visible properties | Create a side-owned special action inactive by default; its source can execute with CMO scenario-Lua authority |
| `cmo_special_action_update` | side GUID, action selector, update/remove, changed properties | Rename, edit, enable, disable, change repeatability/script, or remove a special action; changing source is trusted-author code authoring |
| `cmo_unit_delete_preview` | unit GUID | Resolve the exact deletion and issue a short-lived confirmation token |
| `cmo_unit_delete_confirm` | same unit GUID and token | Permanently delete only the unit bound to the preview token |
| `cmo_mission_delete_preview` | side GUID, mission GUID | Resolve the exact deletion and issue a short-lived confirmation token |
| `cmo_mission_delete_confirm` | same side/mission GUIDs and token | Permanently delete only the mission bound to the preview token |

### Event-component parameter contract

`cmo_event_component_set` keeps one stable call shape while exposing 23 closed parameter models.
Use the parameter branch named for `component_type`; unknown keys, missing add-time minimum fields,
and non-canonical finite values fail before queueing. `add` requires `component_type`. An `update`
with non-empty `parameters` also requires `component_type` as an assertion. Before writing the
mutation barrier, the bridge lists the existing component and requires its actual type to match;
it does not send `type` to CMO during update because the official API accepts it only for add.
`list` and `remove` forbid both type and parameters.

| Kind | Component type | Canonical parameter keys |
|---|---|---|
| Trigger | `Points` | `SideID`, `PointValue`, `ReachDirection` (`0/1/2`) |
| Trigger | `RandomTime` | `EarliestTime`, `LatestTime` |
| Trigger | `RegularTime` | `Interval` |
| Trigger | `ScenEnded`, `ScenLoaded` | none |
| Trigger | `Time` | `Time` |
| Trigger | `UnitDamaged` | `DamagePercent`, `TargetFilter` |
| Trigger | `UnitDestroyed` | `TargetFilter` |
| Trigger | `UnitDetected`, `UnitEmissions` | `TargetFilter`, `DetectorSideID`, `MCL`, optional `Area` |
| Trigger | `UnitEntersArea` | `TargetFilter`, `Area`, optional `ETOA`, `LTOA`, `NOT`, `ExitArea` |
| Trigger | `UnitRemainsInArea` | `TargetFilter`, `Area`, `TD` |
| Trigger | `UnitBaseStatus` | `TargetFilter`, optional `TargetBase`, `TargetCondition` |
| Trigger | `UnitCargoMoved` | `CargoFilter`, plus at least one of `TargetLimitReceived` / `TargetLimitSent` |
| Condition | `LuaScript` | `ScriptText` |
| Condition | `ScenHasStarted` | optional `NOT` |
| Condition | `SidePosture` | `ObserverSideID`, `TargetSideID`, `TargetPosture`, optional `NOT` |
| Action | `ChangeMissionStatus` | `MissionID`, `NewStatus` (`0` active, `1` inactive) |
| Action | `EndScenario` | none |
| Action | `LuaScript` | `ScriptText` |
| Action | `Message` | `SideID`, `Text` |
| Action | `Points` | `PointChange`, `SideID` |
| Action | `TeleportInArea` | `UnitIDs`, `Area` |

`MCL` accepts `Unknown/KnownDomain/KnownType/KnownClass/PreciseID` or strict codes `0..4`.
`TargetPosture` accepts `Neutral/Friendly/Unfriendly/Hostile` or strict codes `0..3`.
Unit `TargetType` accepts `Aircraft/Ship/Submarine/Facility/Aimpoint/Weapon/Satellite` or strict
codes `1..7`. Cargo `TargetType` accepts
`NoCargo/Personnel/SmallCargo/MediumCargo/LargeCargo/VLargeCargo` or strict codes
`0/1000/2000/3000/4000/5000`. Boolean fields accept JSON booleans only.

`TargetFilter` is a closed nested object. Select one `SpecificUnitID` (the input compatibility
alias `SpecificUnit` is normalized to this key), or supply `TargetSide` plus `TargetType` and
optional numeric `TargetSubType`/`SpecificUnitClass`. Do not combine the specific-unit path with
type/class fields. `CargoFilter` similarly selects one `SpecificUnitID`, or uses its cargo type or
numeric class. Numeric identifiers accept a non-negative integer or decimal-digit string only.

Keep the following values open because the official API does not publish a complete static
enumeration: date/time text (`EarliestTime`, `LatestTime`, `Time`, `ETOA`, `LTOA`), the string
form of `RegularTime.Interval`, database subtype/class identifiers, `TargetCondition`, object
selectors, script/message text, and reference-point identifiers. `RegularTime.Interval` is a
non-negative preset code, not a duration in seconds: `0` means 1 second, `1` means 5 seconds,
`2` means 15 seconds, and `5` means 5 minutes. String inputs are passed through unchanged.
`TD` is either non-negative seconds or `days:hours:minutes:seconds`. Openness is
not permission to guess: copy selectors and dynamic values from current scenario reads or the
user's authoring specification.

The typed envelope does not make Lua source safe. A Lua-bearing event or special action, combined
with activation or execution, is equivalent to local code execution in the CMO process. Apart
from the fixed release-owned [end-capture setup](setup.md#ensure-the-end-capture-event), use it
only in `SCENARIO_AUTHOR` or `UMPIRE`: save a scenario copy, review every source line, create
inactive and non-repeatable by default, read back exact source and links, and execute only after
the trusted author scope approves it.

## Mode-restricted parameters

Some current tools are valid in both modes but contain author-only shortcuts:

| Tool/field | `LIVE_PLAYER` rule | `SCENARIO_AUTHOR` or `UMPIRE` |
|---|---|---|
| `cmo_unit_loadout_set.time_to_ready_minutes` | Omit; use database/default readying | May set deliberately and record the intervention |
| `cmo_unit_loadout_set.ignore_magazines` | Keep false | May use for scenario initialization or a controlled test |
| `cmo_unit_loadout_set.exclude_optional_weapons` | Use only as a legitimate loadout choice | May use for exact test composition |
| Enemy `cmo_unit_*`, `cmo_mission_*`, `cmo_doctrine_*`, inventories | Forbidden | Permitted within explicit omniscient scope |
| `cmo_side_losses_get` | Player-visible; query relevant sides after the simulation ends for post-action review | May also be used during authoring or controlled test assessment |
| `cmo_contact_posture_set` | Identification/ROE decision only | May be used to prepare or correct observer-side perception |
| `cmo_scenario_time_compression_set` | Normal simulation control | May be used for test acceleration but never as deterministic single-step |
| `cmo_time_get_state`, `cmo_time_set`, `cmo_simulation_pulse` | Normal host UI time control under the decision-window policy | May also be used for authoring/test control; a pulse remains a bounded 1x run, not a zero-time or deterministic single step |
| `cmo_dialog_acknowledge` | Recognized notices only during authorized play; never answer a decision for the player | Same limit in testing; leave unknown, incomplete and choice dialogs open |
| Relative RPs, task pools/packages, flight plans/TOT, mission AAR | Friendly-side operational use is permitted | May also be used to construct or instrument the scenario |
| [Scenario-authoring tools](#current-scenario-authoring-tools) | Forbidden; use the dedicated fixed end-hook operation for setup | Permitted only within the authorized scope |
| Lua-bearing event components and special-action definitions | No authoring except the fixed release-owned [end-capture setup](setup.md#ensure-the-end-capture-event); may execute an existing legitimate player-facing special action | Trusted code authoring only after line-by-line review, inactive creation, exact readback, saved-copy testing, and explicit activation |

## Remaining bridge targets

These capabilities are not current even though adjacent complex-planning and authoring operations
are now callable.

| Capability | Status | Boundary |
|---|---|---|
| Custom-environment zone objects | Editor | Standard, exclusion and no-navigation zones have dedicated tools. |
| Remaining writable scenario metadata such as briefing text, database selection, complexity/difficulty, and every environment field | `MANUAL LUA` or editor | Saved description/current-side briefing are readable through `cmo_scenario_context_get`; writing them and the other fields still requires the editor or a separately reviewed author workflow |
| Deterministic zero-time or fixed-simulation-duration single-step control | `UNSUPPORTED` | UI pause/run is current, but the Regular Time trigger requires scenario time to advance and a pulse may cross more than one CMO tick |

Current complex-planning tools are deliberately narrower than complete GUI parity:

- Pools and packages are separate from ordered unit mission queues. CMO controls actual scheduling.
- Generated-flight insertion, deletion and refresh are supported. Direct replacement of an
  entire generated course and all GUI waypoint properties is not.
- Mission-level AAR settings are writable and readable, but they do not replace observation of
  actual tanker launch, rendezvous, transfer, bingo, loss, diversion, and recovery.
- Relative points can anchor moving mission geometry, but CMO owns movement and anchor-failure
  behavior; verify it during execution rather than treating configuration readback as movement.

## Manual Lua authoring capabilities

Until typed tools exist, use these only in `SCENARIO_AUTHOR` or `UMPIRE` by generating reviewed
Lua for the user to mount manually:

- manage custom-environment zones, or unsupported generated-flight waypoint properties;
- update scenario settings not covered by title, timeline, or global weather;
- configure group, formation, hosting, proficiency, damage, fuel, or other initial-state fields
  not exposed by dedicated tools.

The script must contain preflight, unique naming, mutation, readback, and error reporting. State
which Lua Console run or event trigger/action mounting step the user must perform. The bridge has
no single-call general-purpose evaluator. Its author-only event and special-action tools can carry
and later execute Lua, but they may be used only for a user-requested, line-by-line-reviewed
scenario artifact or umpire test, never as a `LIVE_PLAYER` escape hatch.

Do not use manual Lua for work already covered by a current authoring tool. In particular, use the
current side, posture, event/T/C/A, special-action, score, unit-delete, and mission-delete tools so
the mutation remains bounded and auditable.

## Unsupported capabilities

The current MCP surface does not provide:

- a dedicated single-call general-purpose `lua.eval` or unrestricted `lua.call` tool; author-only
  LuaScript event components and special actions can still store and execute arbitrary CMO Lua
  when deliberately composed;
- deterministic zero-time or fixed-simulation-duration single-step control;
- complete structured airbase runway, taxi, launch-queue, diversion, quick-turn-history,
  loss-event/kill-attribution history, scoring-log, or refueling-history projections; cumulative
  side losses and expenditures are current, while native side-prefixed message-log text remains
  supporting evidence rather than a structured event history;
- every official doctrine, mission, operation-planner, zone, group, formation, or scenario field.

Some may become experimental targets. Until then, state the gap or use the editor/manual Lua in
author mode.

## Verification requirements

`CURRENT` means the typed tool is registered and callable. It does not remove the need to verify
CMO's effective behavior after a consequential write:

1. create or update with minimal values, then resolve the queue receipt;
2. read back every projected field and normalize accepted aliases;
3. exercise invalid inputs and verify bounded failure;
4. test normal play and editor contexts where relevant;
5. advance scenario time and verify behavior, not just storage;
6. save, reload, and reread;
7. test disappearance of dependencies such as an anchor, tanker, target, parent pool, or event
   component;
8. test multiple objects, paging, duplicate names, and GUID selection;
9. verify result size, wrapper/userdata projection, and non-idempotent retry behavior;
10. persist the compatibility result against the exact build and bridge release.

For flight plans, verify schedule format, multiple-flight enumeration, launch timing, and
save/reload. Check refresh by re-listing the current course. For AAR, verify every requested
setting plus actual queueing, bingo behavior, missing tankers, tanker loss, and receiver
continuation. For moving areas, verify fixed versus rotating bearing, group-lead changes, anchor
destruction, mission geometry, and save/reload. For event authoring, assemble inactive, read every
component and link, activate only after verification, and test both the firing and non-firing path.
