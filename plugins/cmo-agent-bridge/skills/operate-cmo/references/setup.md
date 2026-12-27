# Setup and recovery

Use this reference when the plugin or Skill is installed but the MCP tools are absent,
`cmo_bridge_diagnose` reports incomplete setup, `cmo_bridge_status` times out, or either bridge event
must be mounted or repaired.

`v0.10.1` is a Preview GitHub pre-release. Start with a saved scenario copy and do not assume
compatibility with an unverified CMO build.

## Identify the failed layer

| Observation | Failed layer | Next action |
|---|---|---|
| No `cmo_*` tools are registered | Agent client could not initialize the stdio MCP server | Run the host bootstrap below, then restart the client and open a new task |
| `cmo_bridge_diagnose` reports `unconfigured` or `not_prepared` | MCP is running, but its game root or release-bound Lua runtime is not ready | Check the intended root's queue before preparing |
| Diagnose reports `ready`, but no binding exists | CMO may be paused or not polling the file bridge | Inspect `cmo_time_get_state`; handshake directly while running or use a paused 1x handshake pulse |
| A running handshake or paused handshake pulse times out | The polling event is inactive, unloaded, or broken | Repair the event; do not keep toggling time or resubmit mutations |
| `cmo_bridge_status` returns `ok: true` | Host and CMO are connected | Continue with the requested CMO workflow; this does not verify the end-event installation |

The plugin includes the MCP configuration and complete Skill. It does not install `uv` or edit a
scenario to add its command-polling and end-report events. Its stdio command downloads the pinned bridge wheel through
`uvx`; once initialized, `cmo_bridge_prepare` can deploy the release-bound runtime itself.

Do not launch `cmo-bridge serve` manually. It is a long-running stdio child owned by the Agent
client; a terminal process cannot hot-register tools in the current task.

## Prerequisites

- Windows with Command: Modern Operations installed.
- `uv` 0.11.26 or newer, with both `uv` and `uvx` on the Agent client's `PATH`.
- The `cmo-agent-bridge` plugin enabled, or both its stdio MCP server and complete `operate-cmo`
  Skill registered manually.
- A saved scenario copy in which the user can create the two bridge events described below.

MCP does not distribute Skills by itself. Codex and Claude plugins package both components; other
clients normally need the MCP entry and Skill installed separately.

## Gate upgrades and prepare on an idle bridge

Before upgrading the wheel/plugin, stopping the old MCP server for an upgrade, or calling
`cmo_bridge_prepare` / `cmo-bridge prepare`, stop new submissions and require the target root to
have no unfinished work:

1. Call `cmo_queue_status` or CLI `queue-status`. On first setup pass the intended absolute
   `game_root` to the status check. It does not save that root or require a matching deployment.
   The status, list and get reads do not start a queue worker. Require `queued=0`, `active=0`, and inspect
   `active_barriers` when `barrier_active=true`; terminal history counts do not block an upgrade.
2. Wait on the original request IDs until active work is terminal. Cancel only requests that remain
   queued and are no longer wanted.
3. Allow the current worker to finish and remove its pending journal. Never delete the journal
   manually; it is durable recovery evidence.

Prepare rechecks the nonterminal queue, pending journal, and effectful Host quarantine under the
bridge lock before changing the Lua runtime. It safely terminalizes legacy `status`/`read` publication
orphans because those requests cannot change a scenario; they do not form a mutation barrier. If
prepare returns `STATE_CONFLICT`, use its `pending_journal`, `nonterminal_queue_requests`, and Host
barrier details. No runtime files were changed: restart the current/old release, let its worker
recover, resolve any active or effectful quarantined work, and retry only after the gates are clear.
Never delete or invent a mutation journal, and never change releases during an in-flight mutation or
quarantine resolution.

## Verify a read-only setup

A saved file needs only `cmo_scenario_file_get`. Do not prepare, pulse or start CMO just to
read that file. For live use, inspect `cmo_bridge_diagnose` before preparing and again after
setup in the **same MCP session**. Check both `allow_mutations` and `allow_destructive`.

- `policy_source=configuration` describes the next runtime, not a running worker. Only
  `runtime` confirms the loaded values. Missing fields, null or `unavailable` are not evidence.
- For read-only operation require both flags false. If `policy_restart_required` is true,
  use the idle gate and restart the MCP server. Preparing again repairs outdated files but
  does not reload policy. Do not test a policy with a write. Clock and dialog controls are
  separate host actions; avoid them when time and UI must stay unchanged.
- `PROCESS_IDENTITY_UNAVAILABLE` means the helper could not verify the actual process image
  and start time. Check the installation and interactive Windows session. Do not assume an
  elevation mismatch or recommend running the agent as administrator. A CMO startup failure
  in its own Temp folder is a separate game installation issue.

## Recover while the MCP tools are present

Call `cmo_bridge_diagnose` before any live CMO operation. This check is host-only: it does not wait
for CMO or require the polling event.

If this same run is known to have ended, or the request is only to read its existing report, use
`cmo_scenario_end_report_get` without a new handshake or time release. This exception applies to
the ready/prepare recovery paths below. An unavailable report leaves lifecycle unknown; it does
not establish that CMO is running or authorize a pulse.

- `ready`: for continued live operation only, use the running-status or paused-pulse path below.
- `unconfigured`: resolve the intended CMO installation and call `cmo_bridge_prepare` with its
  `game_root`.
- `not_prepared`: call `cmo_bridge_prepare`; omit `game_root` when the diagnostic already reports
  the intended saved root.
- `error`: repair the reported local configuration error, then diagnose again.

For a normal Steam installation, the Agent tool call uses these arguments:

```json
{
  "game_root": "D:\\Program Files (x86)\\Steam\\steamapps\\common\\Command - Modern Operations",
  "replace_saved_game_root": false
}
```

Do not silently replace a different saved root. Ask the user to confirm the intended installation,
then set `replace_saved_game_root` to `true`. A successful prepare hot-activates the ordinary tools
in the same MCP session; no restart or manual `serve` process is needed.

After prepare, apply the ended-run/report-only exception above first. For a run still in play,
call `cmo_time_get_state`. Resolve any [pending notice](../SKILL.md#handle-an-unexpected-stop)
first. If CMO is running, call `cmo_bridge_status` without
changing compression. If a pulse is authorized, use `cmo_simulation_pulse(handshake=true)`
at a pause and verify `final_pause_verified` and `prior_rate_restored`. Either successful
handshake establishes the binding needed to enqueue ordinary writes, even during a pause.

On `SCENARIO_CHANGED`, confirm that the newly observed lineage is the user's intended scenario
and check pending work. Only then pass that exact `observed_lineage_id` as `accept_lineage_id`
to `cmo_bridge_status` (running) or the next authorized handshake pulse (paused). Never accept
a lineage just to clear an error. Reloading even the same file can reset Lua's session. Recheck
the player, objective and live GUIDs; do not automatically replay commands from a prior run.

## Recover when the MCP tools are absent

When a local shell is available, perform these host-side steps yourself. Ask the user only before
installing software, when the CMO root is ambiguous, when a saved root would be replaced, or when
permissions block the command.

### 1. Check and warm the pinned runner

```powershell
Get-Command uv, uvx
uv --version

$wheel = "https://github.com/Nuclear2/cmo-agent-bridge/releases/download/v0.10.1/cmo_agent_bridge-0.10.1-py3-none-any.whl"
uvx --python 3.12 --from $wheel cmo-bridge version
```

Require `uv 0.11.26` or newer. If it is missing or old, request permission before installing or
upgrading it. The first `uvx` call downloads an isolated Python 3.12 environment and can take tens
of seconds; the version probe also warms that cache before the Agent client starts the server.

### 2. Let the Agent client start MCP

Fully exit and restart the Agent client, then open a new Agent task. Verify that
`cmo_bridge_diagnose` exists. If it does, continue with the in-session recovery above.

If the tool is still absent, confirm that the plugin and MCP server are enabled and inspect the
client's MCP startup error. In Codex, the read-only checks are:

```powershell
codex plugin list
codex mcp get cmo-agent-bridge --json
```

If the tools are still absent, inspect the Agent client's MCP startup log. Do not start `serve`
manually; stdio tools must be registered by the client during task initialization.

## Mount the two bridge events in CMO

When the existing setup flow requires editor mounting and neither event exists, the user performs
this one-time setup before play. Guide them through both sets of objects and have them confirm the
links and properties there. A connection failure alone does not establish that events are missing;
keep the diagnostic and recovery paths above. First run prepare to deploy the
scripts; it does not create scenario events. Keep both events separate from gameplay logic,
with 100 percent probability and no conditions.
Prepare/diagnose expose `end_capture_lua_action`; prepare also reports `end_capture_trigger=ScenEnded`.

1. Open a saved copy of the scenario in the **Scenario Editor**, then open the event editor.
2. Create a **Regular Time** trigger with a one-second interval.
3. Create a **Lua Script** action containing exactly:

```lua
return ScenEdit_RunScript('CMOAgentBridge/inbox/request.lua')
```

4. Create or edit an event, link that trigger and action to it, and set the event **Active** and
   **Repeatable**.
5. Create a second event with a **Scenario Ends / ScenEnded** trigger and a separate **Lua Script**
   action containing exactly:

```lua
return ScenEdit_RunScript('CMOAgentBridge/on_scenario_ended.lua')
```

6. Link that second trigger and action only to the end-report event. Set it **Active**, but leave
   **Repeatable** unchecked: it records once when the scenario ends. Do not attach Points,
   EndScenario, or other gameplay actions, and do not manually execute the capture action mid-run.
7. Save a scenario copy if the setup should survive reload. Load that saved copy for normal play.

For an existing polling-only scenario, keep its first event unchanged. After a successful normal
connection, the Agent can add the second using the next section; the player can also mount it here
before play. Ordinary commands remain usable without it, but an already ended run cannot be
retroactively captured. Upgrading prepare alone does not add it. If the player confirms both events
are configured, skip the extra event inspection. No Special Action is required.

Regular Time triggers run only while scenario time advances. For the first status handshake, leave
a running scenario at its current compression. If CMO is paused, use
`cmo_simulation_pulse(handshake=true)` instead of asking the user to release time; it briefly runs at
1x and returns to a verified pause. After a valid binding exists, ordinary mutation tools write to
a local durable FIFO queue and return immediately even while CMO is paused. They remain pending
until polling resumes or a controlled pulse services them. Before any pulse, use
`cmo_request_list(states=["queued", "active"], limit=null)` or scan every page with the same filter,
not only the default bounded recent-history page,
and include every current `queued` or `active` UUID in `request_ids`; an incomplete set
is rejected before time is released. Use `cmo_request_get`,
`cmo_request_list`, `cmo_queue_status`, or `cmo_request_cancel` for still-queued work without
releasing time. A `cmo_request_wait` timeout does not cancel anything; only a request still in
`queued` can be cancelled.

Status and reads remain synchronous. Use the shortest justified 1x run window when a paused read is
necessary, then re-pause before extended analysis. If time is already advancing and a handshake or
read still times out, repair the polling event rather than changing speed repeatedly. Ask the user
to operate time manually only if `cmo_time_get_state` cannot identify or verify the CMO UI. MCP/client
shutdown does not cancel an active mutation, and restart recovery uses the original request ID. A
process/runtime/scenario mismatch rejects or quarantines the old request rather than executing it in
the new target.

The host UI state read and pause/run actions do not need Lua polling, but a pulse still needs the
mounted Regular Time event to complete a handshake or execute queued Lua work. Run the MCP server
and CMO in the same interactive Windows session with one unambiguous CMO main window. CMO need not
start in the foreground: the helper uses semantic UI Automation rather than global keyboard, mouse,
or coordinate input. CMO/WPF may nevertheless surface the window briefly during a button invoke;
restoring the prior foreground window is best-effort. A modal that disables the main
window blocks clock controls. A recognized notice can still be read and acknowledged with
`cmo_dialog_acknowledge` without the Lua event, keyboard shortcuts or a foreground switch.
For unknown dialogs, an inaccessible UI or ambiguous instances, ask the player.

## Ensure the end-capture event

This is a post-connection setup step, not a new connection test or recovery path. During an ordinary
live-play request, check once unless the user has already confirmed both events are mounted.
Combine the reads, queued writes and readback with the existing initial context/battlespace running
window. A paused handshake pulse still returns to pause as before; do not extend or repeat it for
this check. If the acquisition window has not opened yet, defer the check to that window. These
operations need polling and therefore advance simulation time; do not describe them as zero-time.
Skip installation for read-only/no-edit requests, already ended runs, or report-only tasks.

This narrowly permits the fixed bridge report hook in `LIVE_PLAYER`, without switching to author
mode. It does not permit reading unrelated gameplay scripts for intelligence, changing scoring or
gameplay events, or substituting arbitrary Lua. Use the current prepare/diagnose
`end_capture_lua_action`, normally exactly:

```lua
return ScenEdit_RunScript('CMOAgentBridge/on_scenario_ended.lua')
```

Use `cmo_end_capture_ensure()` **once**. This single queued operation checks and, only
if missing, builds the fixed hook inactive, links by returned IDs, enables it, and verifies
the result. It never replaces the polling event. Resolve the receipt with `cmo_request_wait`
or `cmo_request_get`; a completed request alone does not mean the hook is ready.

- Require `verified=true` with `status=existing` or `created`; keep the event GUID.
- If a hook is conflicting, disabled, partial, duplicated, or cannot be read back, report
  the returned detail and the gap in automatic postgame coverage. Do not keep creating
  events or modifying a scenario author's logic. Use the manual two-event procedure on a
  copy if the user wants repair. Ordinary polling is independent.
- A stopped clock can leave this operation queued. Inspect time state and the **same**
  request ID before planning another run window. Do not enqueue a second copy.
- If the tool is missing, check the plugin/runtime version. Do not substitute a sequence
  of arbitrary event-component writes in live player mode.


## Verify connection and end capture

After diagnose reports ready, use the running `cmo_bridge_status` or paused
`cmo_simulation_pulse(handshake=true)` path above. A successful result reports the CMO build,
runtime tag, and scenario lineage and establishes the mutation queue's session binding.

Test natural expiry and an authored end action separately on a disposable copy. After termination
call `cmo_scenario_end_report_get()` without resuming time. Match the report to the prior run.
On Build 1868 (natural expiry) and 1900.27 (natural expiry and explicit EndScenario), the
capture was unavailable until **OK** on the **Scenario End** notice. If authorized and
`dialog.type="scenario_end"` with `allowed_action="ok"`, use
`cmo_dialog_acknowledge(dialog_id=dialog.id)`; otherwise ask the user. Read once more.
Do not resume or re-handshake.
The result explicitly reports `binding_basis=last_successful_handshake` and
`live_scenario_identity_verified=false`: it is not a live loaded-scenario detector. Do not perform
a new post-end handshake to read the old report. A deliberate reload/change requires the normal
new-scenario binding workflow before subsequent operation.
The report's `finality=scenario_end_event_snapshot` does not guarantee that other end-event actions
have finished. Check **Player Evaluation → Scoring Log** if exact totals matter. In one
1900.27 test the snapshot and Evaluation both showed 7, while Scoring Log recorded 0 → 7 → 24
after another end event. Distinguish those values; do not infer unobserved awards. Test on
a disposable copy and do not insert a fake unit just to make capture succeed.

Use registered MCP tools for normal Agent operation. Direct CLI `invoke` is a smoke-test or recovery
fallback, not a way to bypass the MCP pause gate. It performs the same synchronous Lua polling: if
the host UI preflight verifies that CMO is paused, it returns `SCENARIO_NOT_ADVANCING` without
publishing the operation or waiting for or retrying Lua polling. Do not loop that command while
paused. Use the MCP time tools when available to open a controlled 1x window; if they are absent,
ask the user to release time at 1x for the bounded fallback call and re-pause afterward.

For a direct CLI smoke test, first verify that CMO is running, scenario time is advancing, and the
event is Active and Repeatable:

```powershell
uvx --python 3.12 --from $wheel cmo-bridge invoke bridge.status --args '{}'
```

If this times out while the UI is verified running, inspect the structured `phase`, `likely_causes`,
and `next_steps`. Check that CMO is running, the intended saved scenario is loaded, the event is
Active and Repeatable, the trigger and action are linked, and scenario time is advancing. A verified
pause should produce `SCENARIO_NOT_ADVANCING`, not a polling timeout. For a submitted mutation,
query its durable request ID rather than resubmitting it.

## Optional persistent CLI

The plugin does not require a global Python installation or persistent CLI. Users who want a
shorter diagnostic command may install the same release into uv's isolated tool environment:

```powershell
uv tool install --python 3.12 $wheel
uv tool update-shell
```

After restarting PowerShell, `cmo-bridge version`, `cmo-bridge prepare`, `cmo-bridge invoke`,
`cmo-bridge submit`, `cmo-bridge request-get`, `cmo-bridge request-wait`,
`cmo-bridge request-cancel`, `cmo-bridge queue-status`, and the host-only
`cmo-bridge scenario-end-report` are available directly. This does not
replace plugin installation, the two scenario events, MCP-first Agent operation, or the pause rules above.

CLI `submit` only persists the mutation and returns its queue receipt. It does not start a
background worker. CLI `request-wait` starts a worker in the foreground for that command, stops it
when the request completes or the local wait times out, and never cancels the durable request. The
worker serves the whole FIFO, so waiting on a later request executes earlier queued work first. If
no MCP server is running, call `request-wait` again to continue after a timeout. `request-get`,
`request-cancel`, and `queue-status` are local inspection/control commands and do not start a worker.

Use CLI `prepare` only as a fallback when the MCP tools are absent:

```powershell
cmo-bridge prepare `
  --game-root "D:\Program Files (x86)\Steam\steamapps\common\Command - Modern Operations"
```

If the chosen root differs from the saved root, add `--replace-saved-game-root` only after user
confirmation.
