# Conduct Live CMO Operations

Use this reference only in `LIVE_PLAYER` mode. It covers fair player-side command of a running
scenario. For exact tool contracts and maturity, also consult
[tool-catalog.md](tool-catalog.md). For a full campaign estimate, COA comparison, or multi-phase
plan, also consult [operational-planning.md](operational-planning.md).

## Contents

- [Preserve the player information boundary](#preserve-the-player-information-boundary)
- [Choose command depth](#choose-command-depth)
- [Protect the decision window](#protect-the-decision-window)
- [Build the operating picture](#build-the-operating-picture)
- [Issue bounded orders](#issue-bounded-orders)
- [Control batches and stop safely](#control-batches-and-stop-safely)
- [Build and activate a mission](#build-and-activate-a-mission)
- [Triage and engage contacts](#triage-and-engage-contacts)
- [Operate naval and submarine forces](#operate-naval-and-submarine-forces)
- [Manage air operations and logistics](#manage-air-operations-and-logistics)
- [Plan advanced synchronized air missions](#plan-advanced-synchronized-air-missions)
- [Use existing special actions](#use-existing-special-actions)
- [Run the engagement loop](#run-the-engagement-loop)
- [Close with a post-action review](#close-with-a-post-action-review)
- [Recover from errors](#recover-from-errors)

## Preserve the player information boundary

- Read adversaries only through the commanded side's `cmo_contact_list` and `cmo_contact_get`
  results. Do not query enemy units, true inventories, loadouts, missions, doctrine, or exact
  positions.
- Use `cmo_side_list` to resolve identities. Do not treat opponent unit, contact, or mission counts
  as intelligence.
- Treat `cmo_side_losses_get` as CMO's player-visible battle report. Normally read the commanded
  side and relevant participants only at post-action review, not as a routine live BDA shortcut.
- Treat a vanished contact as lost track unless BDA or another commanded-side observation confirms
  destruction.
- Keep contact GUIDs distinct from actual unit GUIDs. Use `actual_unit_guid` only when returned to
  the observer and required by a tool.
- Label consequential statements as observed fact, assumption, or estimate. Give estimates a
  confidence level and an observable disconfirmation condition.
- Respect the scenario briefing, user intent, side posture, target identity, doctrine, WRA, and
  weapon-control status. Score is an indicator, not the mission.

If omniscient information is requested or exposed, stop the live decision cycle and switch
explicitly to `UMPIRE`; do not continue under the claim of fair play.

## Choose command depth

### Direct execution

Use for a bounded explicit order, such as moving a named patrol zone, assigning identified
aircraft, changing one doctrine field, or ordering one unit to RTB. Confirm identity and
prerequisites, execute once, and read back the result. Do not create artificial COAs.

### Abbreviated estimate

Use for a new mission or consequential local adjustment. State:

1. objective and immediate constraint;
2. relevant friendly and contact picture;
3. recommended action and one meaningful alternative or abort condition;
4. support, reserve, sustainment, and verification.

### Full operational estimate

Use [operational-planning.md](operational-planning.md) for a battle, campaign, multi-domain
operation, complex strike package, unclear end state, or high-risk force commitment.

## Protect the decision window

Establish a running read window with `cmo_time_get_state` or verified time-control readback.
Do not duplicate that explicit UI probe before every small batch in one continuous, successful
window; the runtime performs its own pause preflight. User interaction, extended reasoning, an
uncertain time-control action, or a failed CMO call invalidates the observation. If CMO is paused,
never start or retry the read batch:
either use an explicitly stale prior snapshot or open the controlled 1x acquisition window below.
Host-only `cmo_message_log_read` and `cmo_scenario_end_report_get` do not need Lua polling. The former
can reveal scenario tasking or a message associated with the pause; the latter reads a matching
end-event snapshot. Neither makes the rest of a paused or ended Lua read batch callable.
For an unexpected stop in an established run, check the end-report tool before any release or
pulse. A matching snapshot establishes that run's end; missing capture does not establish that
the run is ongoing. Look for `dialog` on the watch, error details or time state. When a
notice is present, follow [Handle an unexpected stop](../SKILL.md#handle-an-unexpected-stop)
before any further clock command. A disabled main window can give `state="blocked"` and
unknown rate; this is not a normal pause. Only the specific notice may be acknowledged.
Use registered MCP tools for normal Agent work. A fallback `cmo-bridge invoke` follows the same
gate. A confirmed pause stops the call. If the UI check is slow, a read-only request can already
be waiting for Lua; a pause detected then cancels that wait without a retry.
Then choose the least intrusive procedure:

- **Routine order:** keep the observed state and compression. Submit and resolve the order normally.
  High compression alone is not a reason to slow down when the decision horizon safely exceeds
  Agent and bridge latency.
- **Moderate timing risk:** preserve the running compression, submit
  `cmo_scenario_time_compression_set(code=0)`, wait for its completed readback, act and verify at 1x, then restore
  the preserved rate explicitly. Do not pause merely to change one mission, assignment, doctrine
  field, or other bounded order.
- **Complex decision window:** use a pause for an initial global plan, a phase/objective transition,
  a multi-part deployment with dependencies, or an imminent irreversible event that could overtake
  extended planning. Collect a fresh decision snapshot immediately before pausing when practical,
  preserve the observed run state and rate, then call `cmo_time_set(state="paused")` and verify it.

Treat `rate_code=4` and `rate_code=5` as CMO's CPU-driven coarse one-second and five-second slice
modes, not fixed 30x and 150x multipliers. Do not translate a wall-clock sleep into assumed
scenario-time advance. Before entering either mode, choose the next scenario-time or
observable-event checkpoint before the next consequential decision horizon, and set a conservative
wall-clock interval for rereading scenario time. At that checkpoint, reassess before continuing or
reduce compression. Never begin an open-ended coarse run. A watch checks its limit **after**
sampling; it cannot stop CMO at a specified instant. If a single late sample would matter,
switch to a fixed rate (codes 0–3: 1x, 2x, 5x, 15x) before entering that window. Allow
for both the read and any follow-up action. No need to slow routine play with ample margin.

While deliberately paused, plan first and submit independent mutations in intended FIFO order. Use
`cmo_request_list` to collect every current non-terminal `queued` or `active` UUID, then pass that
complete set to `cmo_simulation_pulse(request_ids=[...])`. The pulse rejects an omitted non-terminal
request before releasing time because a 1x window would also advance that FIFO work. Use the pulse
only long enough to service the complete bounded set and return to a verified pause. Inspect each
terminal result locally before submitting a dependent step. A pulse timeout never cancels or
changes a request; query the same UUID and never resubmit it. If a full CMO-backed readback is
required before the next dependency, open the shortest controlled 1x read window and re-pause
before further analysis.

When the decision gate and required readback are satisfied, explicitly restore the state and rate
the Agent changed. If execution, binding, or final-pause verification fails, choose and report the
safest verified state rather than blindly resuming. A pulse advances some scenario time because the
Regular Time trigger cannot run at absolute zero time. See [tool-catalog.md](tool-catalog.md) for the
host UI tool contracts.

While already running, prefer `cmo_scenario_time_compression_set` for rate-only changes; it is an
ordinary queued mutation and cannot overtake earlier FIFO work. Retain its UUID and wait for
completion before relying on the new rate. Use host `cmo_time_set` for pause/resume, an immediate
UI transition justified by the decision horizon, or when Lua polling is unavailable. Never use a
queued Lua rate change to release a paused scenario. When gathering a pulse set, filter the queue
for non-terminal states and follow every page; the default recent-history page is not a complete
inventory of unfinished work.

For any error from `cmo_time_get_state`, `cmo_time_set`, or `cmo_simulation_pulse`:

1. Stop the current time-control sequence. Do not repeat the failed call or infer success, failure,
   the requested state, or the previous state; `action_may_have_applied=true` explicitly means the
   outcome may be ambiguous.
2. If the error reports `safety_pause_verified=true`, record `paused` as the verified final state
   and do not issue an additional `cmo_time_get_state`.
3. Otherwise, when the failure is recoverable, call `cmo_time_get_state` at most once and only if
   the next operational decision actually requires the final UI state. If no immediate decision
   depends on it, preserve the uncertainty and report it instead of probing reflexively.
4. If that single recovery read also fails, stop. Do not start a retry loop or issue another time
   mutation from an assumed state.

## Build the operating picture

Read only what can affect the next decision:

1. For an opening picture, use `cmo_situation_get` to sample the player's side, clock, score,
   forces, contacts, missions and reference points in one poll. Check `truncated` and `unavailable`.
2. Match `scenario.player_side_guid` to `player.guid`, using the exact returned name and GUID.
   For a narrow query or fallback use `cmo_scenario_get` and paged `cmo_side_list` (ignore case
   and surrounding braces only). If not uniquely resolved, stop player writes.
3. Call `cmo_scenario_context_get`. Read both the scenario description and current-side briefing,
   then record the assigned mission, desired end state, deadlines, ROE, constraints, known
   situation, and victory thresholds before choosing forces or missions. The tool deliberately
   exposes no other side's briefing. If it reports an unavailable saved snapshot, ask for the
   objective before autonomous command instead of inferring one from force composition.
4. Call `cmo_message_log_status`; in a normal opening, establish and retain a commanded-side
   forward cursor with `cmo_message_log_read(..., start="now")`. If the first handoff is already
   paused and an earlier message may explain it, use one explicit `start="recent"` recovery tail
   instead, assess its scenario-boundary warning, then retain its returned forward cursor.
5. Read relevant directed relationships from the commanded side to each other side with
   `cmo_side_posture_get`; never substitute the reverse relationship.
6. Read friendly missions, reference points, and assigned units.
7. Use `cmo_unit_catalog` to establish the friendly force index, then filter by the broad type,
   name, or GUIDs relevant to the decision.
8. Read `cmo_unit_overview` for those slices. Use its native CMO text for assessment only; retain
   catalog GUIDs and exact-tool results as the control plane.
9. For up to 20 candidates use `cmo_unit_operational_status_batch` with `include_readiness=true`
   when fuel or turnaround matters. If already checking changes, use the focused
   `cmo_situation_delta` with `include_unit_status=true` instead. Reuse a current sample.
   For shared capabilities, group comparable units by platform class and, for
   aircraft, known `loadout_dbid`. If the fit is still unclear, use `cmo_unit_loadout_get`
   or `cmo_unit_inventory_get` on one representative per group. Keep unknown fits separate.
   For a unit-specific decision, check that unit: damage, prior expenditure or a different
   configuration can change the answer. A sample never proves another unit's weapon counts,
   sensor state or component GUIDs.
10. Read commanded-side contacts, then fetch detail for contacts that could change the plan.
11. Read effective doctrine, WRA, EMCON, sensor state, and existing weapon allocations where
   engagement or exposure is possible.
12. Record the decision horizon, information gaps, latest useful decision time, and conservative
   default if an uncertainty remains unresolved.

Follow paging to completion when comparing the entire force, contact set, mission set, or reference
point set. For a large friendly side, default to catalog, filtered native overview, then narrow
exact reads; do not begin with legacy full `cmo_unit_list`. If that legacy projection is explicitly
needed, `page_size` is not a promise of that many matching output items. Continue with every
non-null `next_cursor` even when `items=[]` or the page is short, and stop only when
`next_cursor=null`. Run Lua-backed reads sequentially rather than with `Promise.all` or equivalent
fan-out. Do not call bridge status before every read; call it for health questions, failures, or
multi-step work that needs the exact runtime identity.

## Issue bounded orders

- Resolve GUIDs before mutation and send only fields that should change.
- Before diverting an assigned aircraft, compare its ordered `cmo_unit_get.course` with the
  remaining legs in `cmo_mission_flight_plan_list` for its mission. Even a Support flight may
  have a generated route. Match the flight and sequence, not just one shared waypoint.
  An empty course means no plotted points; null means unavailable. Send `course=[]` only to
  intentionally clear a unit route.
- A completed `cmo_unit_set` can show the requested points, yet CMO may rejoin the plan at
  an earlier leg. Avoid a trial diversion if the detour would cost too much fuel or time.
  After time advances check the remaining legs, desired heading and actual track separately
  from throttle or speed overrides. Allow for a turn or a passed point. If the old legs return,
  report that the diversion did not persist. Do not loop, clear the course or detach the
  aircraft to force it. Reassess mission geometry and timing within your authority.
- Before changing a contact posture, compare classification, age, uncertainty, emissions,
  detections, side posture, and ROE. Proximity alone does not establish hostility.
- Before a manual attack, read existing allocations and call
  `cmo_unit_engagement_options_get` with the exact observing side, attacker, and contact. Omit
  `weapon_dbid` to screen all immediately carried loadout/mount weapons in one call; add a weapon,
  mount, and quantity filter when testing the intended salvo.
- Before mission activation or launch, read damage, actual fuel, ready/airborne time, loadout,
  sensors, and weapons. Coarse fuel and weapon state strings are not sufficient.
- Prefer mission and doctrine control for sustained behavior. An active Patrol that is responsible
  for a contact and is configured and authorized by its mission options and effective doctrine/ROE
  to investigate or engage automatically owns investigation, target selection, and weapon
  employment; do not use any
  `cmo_unit_attack_contact` mode merely because it has not fired yet. Correct patrol/prosecution
  geometry, posture/identification, OPA/WWR checks, doctrine/ROE/WRA, EMCON, sensors, force levels,
  readiness, fuel, or loadout, then let CMO's mission AI execute. Direct attack is an exception for
  explicit user control or a time-critical threat outside that Patrol responsibility, not routine
  supervision. RTB, refuel, and other safety or sustainment actions remain available as required.
- A mutation call returns a queue receipt. Use `cmo_request_get` or `cmo_request_wait` to obtain its
  eventual CMO result; a wait timeout never cancels it, and only a still-`queued` request can be
  cancelled.
- For `cmo_doctrine_set`, compare the requested fields with the effective values in the completed
  result before relying on a change. `inherit` clears an override; expect the parent's value.
  If they differ, inspect the target and inheritance with `cmo_doctrine_get` before reissuing.
- Treat a completed launch, RTB, refuel, attack, cargo, or Special Action request as an accepted
  order whose simulated effect is still asynchronous. Let scenario time advance, then reread the
  affected state.

Before changing a loadout, check that the host has the required stores and there is time to
rearm. An aircraft's previous loadout is not proof of current availability. Avoid trial orders:
even an unavailable selection can restart the ready timer. In fair play omit
`time_to_ready_minutes` and keep `ignore_magazines=false`.

For `cmo_unit_loadout_set`, compare the completed result's `requested_loadout_dbid` with
`loadout_dbid`. If `verified=false`, keep the actual loadout and `ready_time_seconds` in your
plan. Do not retry unchanged or assume the requested stores will appear later. Even a matching
ID does not prove readiness; verify actual weapons and readiness before counting a sortie.

## Control batches and stop safely

For several **new** linked missions, prefer [one mission plan](mission-workflows.md) over
a chain of dependent creates. Preview and inspect it first. Count the entire plan as one
request and make it its own checkpoint. A completed plan can still be partial. Never replay
it to repair a failed step. For edits and unrelated orders use individual tools.

Use this sequence for every multi-unit or multi-mission write:

1. Submit at most eight independent mutations, checking each MCP result before continuing. Accept
   it only when `isError` is not true and the result is a well-formed receipt containing a non-null
   UUID `request_id`.
2. If any tool reports an error, returns no receipt, or returns a malformed/invalid request ID,
   stop the batch immediately. Do not append a placeholder ID and do not submit dependent work.
3. At the checkpoint, inspect the retained request IDs with `cmo_request_get`/`cmo_request_wait`,
   or a bounded filtered `cmo_request_list`. If queue inspection fails or returns malformed data,
   stop all new writes. Inspect the current batch's terminal results before the next batch; do
   not dump all historical request results.
4. Do not continue fan-out when a request tracked in the current batch becomes `rejected`, when a
   quarantine is explicitly unresolved, or while status reports a current Host safety barrier.
   Resolve the current condition first. Prior rejected requests and resolved quarantines are audit
   history. Treat the aggregate `quarantined` value as historical unless the explicit current
   barrier/unresolved fields say otherwise; never use historical terminal rows alone as a go/no-go
   signal.
5. Before `cmo_simulation_pulse`, derive `request_ids` from a fresh scan of all non-terminal pages, reject every null or
   non-UUID value locally, and require exact coverage of all `queued` and `active` requests. If
   completeness is uncertain, do not release time.
6. Yield control after every batch so a user interruption can be honored before another mutation
   is submitted. Never hide dozens of MCP calls inside one long Agent-side loop.

If the user says stop, terminate the local submission loop first; no later loop iteration may call
a mutation tool. Then pause CMO if UI control is available, list the queue, and cancel only requests
still reported as `queued`. An `active` request may already be in CMO's inbox: record its UUID and
state, but never claim it was cancelled or neutralized by pause, timeout, MCP shutdown, or task
termination.

## Verify progress during play

Take a `cmo_mission_snapshot` checkpoint for several missions, or `cmo_situation_delta` for
individual units, before acting or changing compression. For a detailed roster use
`cmo_mission_execution_get`. Compare again or use `cmo_watch` with event conditions
and a time budget. Keep its native log cursor separate. Reassess on return; avoid unbounded
polling or waiting for an exact second. See [scope and examples](mission-workflows.md).

## Build and activate a mission

1. State the objective, mission class, geometry, timing, supported force, support dependencies,
   reserve, abort gate, and success measure.
2. Resolve the side, candidate units, existing missions, relevant contacts, and reference points.
3. Reuse an existing mission only when purpose, geometry, assignments, doctrine, and timing can be
   safely adapted.
4. Create missing reference points in intended order. Use absolute points for fixed geography and
   relative fixed/rotating points for geometry that must follow an eligible anchor. Keep patrol
   and prosecution areas separate.
5. Check for an exact existing mission name before calling `cmo_mission_create`. Wait for the
   request to complete, validate the result, and retain its returned GUID. A newly created bridge
   mission is inactive.
6. While inactive, configure schedules, ordered zones, force grouping, minimum forces,
   on-station requirements, route profiles, and class-specific behavior. `flight_size` is aircraft
   per flight; the legacy `minimum_aircraft_required=N` field means `Flight_xN` complete flights.
   With `use_flight_size=true`, four-aircraft flights and value 4 require 16 available aircraft.
   `on_station` counts
   individual units; for fixed-size air operations use a multiple of `flight_size` (for example,
   8 means two four-aircraft flights). Configure Patrol subtype, patrol/prosecution zones, and
   engagement rules; configure exact target lists only for Strike.
7. Read effective doctrine and WRA. Apply deliberate mission-level overrides and EMCON only where
   the role requires them.
8. [Screen candidates in batches](#build-the-operating-picture) for readiness, fuel, damage,
   assignment and loadout ID. Request individual loadout or inventory details only where
   they could change the assignment. Assign forces without double-committing them.
9. Read the assembled mission and its assigned units. Activate only when all dependencies and the
   decision gate are satisfied.
10. Read the mission again and report CMO's actual state.

Use contact GUIDs for perceived strike targets where the tool accepts them. Do not convert a
contact into adversary ground truth merely to simplify target assignment.

## Triage and engage contacts

1. List observer-side contacts and fetch details for candidates relevant to the objective.
2. Compare age, uncertainty, classification, emissions, detection history, BDA, and current combat
   relationships. Top-level `age_seconds` is time known. For freshness check each
   `last_detections[].age_seconds`; an old track can have a recent update. A historical
   `detector_guid` can outlive the unit and may contain a marker such as a trailing `?`.
   Preserve it as reported. For orders use a current player roster ID, never a guessed
   or trimmed historical ID. A marker alone is not proof of a loss.
3. Distinguish the adversary's most likely behavior, dangerous plausible behavior, and collection
   needed to tell them apart.
4. Read side posture and effective doctrine. An empty WRA result does not establish permission,
   prohibition or inheritance. Change contact posture only when identification,
   authority, and requested ROE justify it.
5. Read the proposed attacker's current mission and effective doctrine. If it is executing an
   active Patrol whose subtype and responsibility area cover this contact and whose mission
   options and effective doctrine/ROE authorize automatic investigation or engagement, stop the
   direct-attack branch. Patrol AI should
   investigate and engage through the mission's geometry, posture, doctrine/ROE/WRA, EMCON, and
   assigned force. Do not use `auto`, `manual_target`, or `manual_weapon` to hurry it; absence of an
   immediate shot may be a valid identification, geometry, weapon, fuel, or readiness decision.
6. Only for an explicit direct-control exception, inspect weapons already assigned, then call
   `cmo_unit_engagement_options_get` for the exact attacker/contact pair. Use its observer-side
   horizontal/slant geometry, target domain, immediate loadout/mount quantities, and nominal
   database envelope to choose a weapon and quantity.
7. Interpret the screening result conservatively:

   - `known_no` means the requested inventory is unavailable or a known nominal boundary fails; do
     not submit the ordinary manual allocation.
   - `appears_possible` means only that immediate inventory and nominal domain/range checks passed.
     It is not a complete firing solution.
   - `indeterminate` or `range_status="unknown"` is an information gap, not proof of feasibility or
     infeasibility. Consider track uncertainty, altitude/aspect/speed, launch limits, mount
     arc/damage, directors or illumination, sensors, doctrine, WRA/ROE, weather, and target quality.
8. Issue one bounded attack order. The default manual-weapon preflight rejects known too-close,
   too-far, or no-domain choices before mutation. Use
   `allow_out_of_nominal_range=true` only for an explicitly intended preallocation while geometry
   is expected to close; it never bypasses missing ammunition or an unavailable selected mount.
9. Treat a completed attack result as assignment acceptance, not weapon release. Do not loop on
   `firing_at_contact_guids` or add another salvo merely because firing is not immediate.
10. Advance or observe time, then reread allocations, firing state, contact state, BDA, and friendly
   fuel and weapons.

## Operate naval and submarine forces

1. Read the unit, combat status, inventory, sensors, course, group or base context, and relevant
   contacts.
2. For surface forces, plan formation or course intent, throttle, hold position, sprint-and-drift,
   sensor state, EMCON, doctrine, and WRA together.
3. For submarines, also account for depth, speed, cavitation avoidance, sonar state, battery or fuel
   endurance, and the uncertainty of the datum.
4. Use patrol missions for persistent search or control, support missions for tracks, and strike
   missions for bounded attacks. Use direct commands for short corrections.
5. Reread damage, fuel, sensor state, mounts, magazines, course, and contacts after engagement or
   replenishment time.

Treat ASW contacts as probability areas. Do not chase a stale point without accounting for track
age, uncertainty, own noise, sensor geometry, and the datum created by weapons or launches.

## Manage air operations and logistics

### Air control and support

- Use AAW patrols for sustained local defence and support missions for AEW, tanker, EW, or
  reconnaissance tracks.
- Build geometry from warning and identification time, threat speed and release range, friendly
  response time and weapon reach, not from a visually neat box.
- Keep AEW and tanker tracks behind credible protection and retain a real reserve.
- Use a separate prosecution zone only when units should investigate beyond the patrol area.
- Once an active AAW/ASW/naval/land/SEAD/mixed Patrol is configured and authorized to investigate
  or engage automatically and owns an in-scope contact, command through its area, posture rules,
  doctrine/WRA, EMCON, staffing, and support. Do not pair its individual units to contacts or
  weapons as a normal battle rhythm; allow mission AI to investigate and engage.
- Parked aircraft normally keep onboard sensors off. Do not treat an inactive parked-sensor
  readback as a reason to force it on, and do not submit `cmo_unit_sensor_set(active=true)` merely
  to pre-arm a parked aircraft. Configure the intended mission/EMCON state and expect sensor
  activation and meaningful readback after launch unless the scenario explicitly models different
  parked behavior. Verify again after the aircraft is airborne.

### Refueling

- Build and protect tanker support missions with the current mission tools.
- Read tanker and receiver fuel, loadouts, readiness, distance, and mission assignments.
- Configure the receiver mission with `cmo_mission_air_refueling_update`: permitted tanker
  missions, tanker-usage mode, launch/follow/continue policy, tanker minimums, queue limit, fuel
  threshold, and maximum selection distance. Configure support-mission one-time or
  maximum-receiver limits where applicable.
- Read the mission again and distinguish requested policy from effective CMO readback.
- Use `cmo_unit_refuel` to request refueling, optionally selecting one tanker or a set of tanker
  missions, then obtain the final queue result.
- Check the whole flight before issuing another refuel order. Other members may already be
  joining the rendezvous. Verify actual transfer from receiver fuel over time, then confirm
  whether each aircraft continued, diverted, or returned.
  A completed queue result confirms order acceptance only. If CMO rejects the order, read
  `error.details.reason` and reassess the receiver and alternatives before a new order.
  A rejection is final for that request; do not poll for a transfer or repeat it unchanged.
- Mission policy does not prove tanker availability or successful transfer. Observe actual tanker
  launches, queueing, bingo state, losses, receiver fuel, and continuation.

### Cargo and replenishment

1. Read source and destination inventories before moving cargo.
2. For a cargo mission, configure it inactive, update assigned cargo, assign eligible carriers,
   read it back, then activate.
3. Treat cargo transfer and unload as non-idempotent. Reread both inventories before retrying.
4. Observe normal expenditure, rearming, and replenishment during live play. Never use
   `cmo_unit_magazine_adjust` or `cmo_unit_mount_reload_adjust` as logistics.

## Plan advanced synchronized air missions

Use the [operation planner and flight tools](tool-catalog.md#operation-planner-and-flight-tools)
alongside relative geometry, task pools, packages and refueling policy. Separate what CMO can
enforce from decisions still requiring player judgment.

### Design the package

1. Define objective, target or station time, acceptable timing tolerance, launch bases, recovery
   bases, threat windows, and abort criteria.
2. Build the desired force elements: main attack or patrol, fighter escort, SEAD, AEW, EW,
   tankers, reconnaissance, recovery support, and reserve.
3. Calculate readiness, route length, on-station time, fuel, weapons, tanker demand, launch
   sequence, recovery capacity, and second-sortie cost from actual CMO state.
4. Identify synchronization dependencies and the latest time at which each element can fail,
   substitute, or abort without breaking the objective.
5. Keep all missions inactive until dependencies and readback match the plan.

### Moving mission areas

- Create each corner or track point with `cmo_reference_point_add` using
  `relative_to_type`, `relative_to_guid`, `relative_bearing_deg`,
  `relative_distance_nm`, and `bearing_type`.
- Use `bearing_type="fixed"` for a true-bearing offset and `"rotating"` when geometry should turn
  with the anchor heading. Keep all points in one area anchored consistently unless the design
  intentionally mixes frames.
- Wait for every point creation needed by later geometry, then supply the returned RP GUIDs in
  order to the inactive mission and verify the mission geometry.
- Advance time and reread the RPs and mission after anchor movement. Test anchor loss and
  save/reload before relying on the area through a long operation.
- Use `cmo_reference_point_update` to re-anchor or adjust the offsets; use `clear_relative=true`
  only when intentionally converting away from the relative relationship.

### Task pools and packages

- Create the pool with `cmo_mission_create(category="task_pool", ...)` and wait for its GUID.
- Create each child with `category="package"` and that exact `parent_task_pool_guid`. Keep every
  child inactive while assembling geometry, targets, timing, doctrine, support, and assignments.
- Read the pool and children back; verify each package's parent and the pool's package GUID list.
- Use ordinary assignment for one task. When a unit should rotate between tasks, read the unit's
  existing mission queue, replace it in intended order only if authorized and verify the result.
  The scheduler decides actual reassignment; queue position is not an execution guarantee.
- Read `cmo_operation_get`; anchor H/L times with `cmo_operation_set`. Apply prerequisites,
  phase and priority per mission with `cmo_mission_planner_set`. Re-read the graph after a tick;
  CMO may recompute phase. Keep non-modeled decisions as explicit checkpoints.

### TOT and per-flight plans

- Set the inactive mission's geometry, targets, force size, assignments, doctrine, and support
  before generating flights.
- Call `cmo_mission_flight_plan_list` first. Do not regenerate an existing course to edit its
  waypoints. For an explicitly requested full rebuild, review [replacement behavior](tool-catalog.md#operation-planner-and-flight-tools).
- Call `cmo_mission_flight_plan_create` with exactly one schedule form, then wait for completion:
  `date_on_target` plus `time_on_target`, or `takeoff_date` plus `takeoff_time`. Dates use
  `YYYY/MM/DD`; times use `HH:MM:SS`.
- Call `cmo_mission_flight_plan_list` and inspect the mission timing, every returned flight GUID,
  and its waypoint course. Reconcile launch sequence and support timing across all package
  elements before activation.
- Stop on `flights_removed` and report removed IDs. If generation reports
  `no_new_flights`, the schedule may still have changed. Inspect assignment,
  readiness and mission settings. Never treat a stored time as an actual flight or loop on create.
- For an existing flight, re-list before indexed `cmo_mission_flight_waypoint_edit`; re-list again
  after every edit and check route order, timing and support before proceeding. Pass the
  listed `index` and matching waypoint GUID without adjusting for unnumbered rows.
  A row marked `-` in `description` is not itself an editable position. CMO can
  match an earlier point by type rather than number. If the bridge rejects an
  ambiguous selection, do not change the index or remove intervening points to
  force it. Leave the route intact and reassess the plan. For insert
  and delete, `completed` means the request was processed. Check `result.verified` and
  `detail`. On an unverified result compare the waypoint GUID sequence; do not retry the
  same edit or shift the index to see what happens. Refresh only requests recalculation.
- On an airborne flight, `verified` checks the plan only. Match the next waypoint using the
  sequence of remaining legs. CMO may treat an insertion immediately before that point as
  already passed. For a future route change, identify the intended segment still ahead before
  choosing a waypoint. After time advances, check that the new leg appears on the aircraft
  and that its actual movement is consistent with the plan. Do not assume an immediate turn.
- Observe actual launch, transit, station/target timing, abort, and recovery. A stored TOT is a
  plan, not evidence that all elements achieved it.

### Full tanker planning

- Create and protect the tanker support mission, set its track and on-station policy, assign
  suitable tankers, and configure support-specific one-time or receiver-limit fields.
- Configure every receiver mission with `cmo_mission_air_refueling_update`. Use GUIDs for the
  allowed tanker missions and set only deliberate policy fields.
- Read back all AAR fields, then calculate whether actual tanker numbers, fuel, offload,
  rendezvous geometry, queue demand, recovery, and reserve meet the package requirement.
- Build branches for delayed launch, missing tanker, tanker loss, queue saturation, receiver bingo,
  diversion, and abort. Verify behavior after time advances and after save/reload.

Use the resulting schedule as a baseline. Revisit it if a prerequisite fails, a flight does not
materialize, or actual availability changes.

## Use existing special actions

1. List actions only for the commanded side.
2. Read name, description, active state, and repeatability before execution.
3. Execute an existing active action only when the user requests it or it is an explicit,
   understood scenario step. Resolve its queue receipt.
4. Treat a completed request as accepted, then inspect scenario, missions, units, contacts, and
   score for effects.

Do not create or edit special actions in `LIVE_PLAYER`.

## Run the engagement loop

1. Assess the decision horizon and keep the current speed by default. Use temporary 1x for moderate
   timing risk; reserve a pause for a genuinely complex decision window.
2. Read new commanded-side native messages with the retained cursor, then read contacts, missions,
   assigned units, combat status, inventories, sensors, allocations, and other decision indicators
   relevant to the next action.
3. Compare observations with assumptions, adversary courses, objective, MOPs, and MOEs.
4. Submit one bounded set of orders, resolve required dependencies, and retain all request IDs.
5. Restore or raise compression as explicitly chosen for execution and let asynchronous effects
   develop. Do not automatically slow or pause again before a routine follow-up order.
6. Reread fuel, damage, readiness, weapons, sensors, allocations, mission coverage, contact
   uncertainty, BDA, and score when present.
7. Choose explicitly: continue, adjust locally, execute a branch, replenish, pause, disengage, or
   reframe.

Do not let a target of opportunity displace the objective without sufficient identification,
authority, expected gain, and a recovery path.

During continuing combat, use observer-side contact BDA and native messages as evidence, preserve
uncertainty, and avoid treating repeated BDA or sinking messages as duplicate platform losses.
Read the entire line: `HIT: Missed` can report near-miss blast effects. Distinguish a direct
hit, nearby detonation, reported damage and confirmed destruction.

## Close with a post-action review

Treat the simulation as ready for review when CMO ends, the user ends it, or the objective, desired
end state, or termination criteria are satisfied and no further operational orders are intended.
Use the data path appropriate to whether CMO itself has ended:

1. After natural or event-driven termination, call `cmo_scenario_end_report_get()` without a
   pulse or time release. It reads the independent `ScenEnded` capture for the current established
   session. Build 1868 natural expiry can defer the hook until the player clicks **OK** on the
   **Scenario End** notice. If that notice is present and no report exists, use
   `cmo_dialog_acknowledge` for an authorized `scenario_end` with `allowed_action="ok"`, or ask
   the player. Read again without releasing time or re-handshaking. Do not poll repeatedly while
   awaiting acknowledgement. If still unavailable, disclose the gap and retain prior readings only as dated, non-final
   evidence; neither paused UI state nor an empty message tail proves termination.
2. Preserve `finality=scenario_end_event_snapshot`: these are the aggregates when the capture
   action ran, not a guarantee that other end-event score/loss actions had finished. Use explicit
   Player Evaluation evidence when exact final totals are required. Unknown reasons, thresholds,
   or absent fields stay unknown. If reviewing before CMO itself ends, use `cmo_side_losses_get`
   for relevant sides and `cmo_score_get` while polling still works; a paused read requires the
   normal controlled 1x window. These player-visible aggregates remain `LIVE_PLAYER`.
3. Read the native-message tail and compare the available score and capture time with objective and end
   state achievement, own losses, opposing losses, weapon expenditure, force preservation, BDA,
   and any unresolved effects. In an unscored scenario, keep these as separate measures.
4. Assess the plan and execution: mission geometry and activation, allocation and reserve,
   sequencing and synchronization, support and logistics, survivability, weapon efficiency,
   decision timing, branches, and abort criteria. State what worked, what failed, why the evidence
   supports that judgment, and what a better plan would change.

The table is cumulative and has no event time, victim GUID, cause, attacker, or weapon. It proves
loss and expenditure totals reported by CMO, not who killed each platform. Do not read it
mid-battle; wait for the post-action review. Do not count `Contact ... has been lost` as destruction.

## Recover from errors

Before the handshake, read-timeout, or time-release recovery branches below, check the task's
known lifecycle: if this same run has ended or only its existing report is requested, use
`cmo_scenario_end_report_get` without a new handshake or time release. If the report is unavailable,
keep lifecycle unknown; do not interpret absence as running or as permission to pulse.

- Any `cmo_time_get_state`, `cmo_time_set`, or `cmo_simulation_pulse` error: apply the time-control
  recovery procedure in [Protect the decision window](#protect-the-decision-window). Never make a
  second recovery probe, and never probe at all when `safety_pause_verified=true`.
- MCP tools absent: enable the plugin and start a new agent task.
- `CMO_NOT_RUNNING`: start CMO and load the intended scenario.
- `BRIDGE_NOT_PREPARED`: use [setup.md](setup.md).
- `SCENARIO_NOT_ADVANCING`: an early pause check prevented publication, or
  `phase="awaiting_read"` means the pause was detected while a read was in flight.
  Neither case retries it. Inspect `details.dialog`; do not resubmit. Read the native log cursor when
  available. If CMO may have ended, check `cmo_scenario_end_report_get` before considering any
  time release. For a scenario still in play, use local queue/time tools while paused or preserve the selected rate, inspect
  non-terminal durable work, open one explicit 1x read window, complete the preselected reads
  without deliberation, and restore verified pause in cleanup.
- `BRIDGE_UNRESPONSIVE` or a non-time-control `cmo_bridge_status` handshake `REQUEST_TIMEOUT`: for a
  run still in play after applying the exception above, call
  `cmo_time_get_state`. If CMO is paused, list the durable queue, include every non-terminal request
  UUID in `cmo_simulation_pulse(handshake=true, request_ids=[...])`, and require it to restore the
  pause. If CMO is already running, do not change speed; repair the repeatable Regular Time polling
  event. Ask the user to operate time manually only when host UI control is unavailable or cannot
  verify state.
- Other Lua-backed synchronous read `REQUEST_TIMEOUT`: do not retry first. Apply the ended-run
  exception above; only for a run still in play, call
  `cmo_time_get_state`; treat an older time observation as stale. Read the native message-log
  cursor when available and inspect polling health. If paused, use an explicitly stale snapshot or
  the restrained 1x release/refresh/restore flow; if time already advances, repair the polling
  event. Errors returned by `cmo_time_get_state`, `cmo_time_set`, or `cmo_simulation_pulse` follow
  the bounded time-control recovery rule above instead.
- `SCENARIO_CHANGED`: accept the observed lineage only when the user intends to operate the newly
  loaded scenario.
- Mutation wait timeout: call `cmo_request_get` with the same request ID. Do not resubmit; the
  durable request remains queued or active and resumes when polling does.
- A current-batch request becomes `rejected`, or a quarantine is unresolved/currently blocking:
  stop dependent work and all further fan-out. Inspect the queue error, explicit current
  barrier/unresolved status, and current bridge binding; resolve the condition before any new
  mutation. Prior rejected rows and resolved quarantine rows are audit history, not proof that a
  current barrier still exists. Never carry the request into a different CMO process or scenario.
- Queue/list tool error or malformed receipt: fail closed. Preserve already accepted UUIDs, submit
  nothing else, and recover local queue inspection before deciding whether to pulse, cancel, or
  continue.
- MCP/client restart: query the original request ID; shutdown does not cancel active work.
- Other structured errors: report the code and actionable message without inventing state.
