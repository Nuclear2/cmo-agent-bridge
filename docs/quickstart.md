# 快速上手

本页用于把已经安装好的 bridge 跑通。完整安装和跨框架配置见
[installation.md](installation.md)。

`v0.10.1` 是 Preview / GitHub Pre-release。请在想定副本上完成首次验证。

## 1. 安装固定版本

```powershell
$wheel = "https://github.com/Nuclear2/cmo-agent-bridge/releases/download/v0.10.1/cmo_agent_bridge-0.10.1-py3-none-any.whl"
uv tool install --python 3.12 $wheel
uv tool update-shell
```

重开 PowerShell 后：

```powershell
cmo-bridge --help
```

### 只想先看开局？

如果已经安装了 CMO，读档不需要启动游戏、部署 Lua 或挂载事件。把下面的路径换成你的文件：

```powershell
$game = "D:\Program Files (x86)\Steam\steamapps\common\Command - Modern Operations"
$file = "D:\Scenarios\Example.scen"
cmo-bridge scenario-file $file --game-root $game --section overview
cmo-bridge scenario-file $file --game-root $game --section missions --limit 25
```

Agent 对应工具是 `cmo_scenario_file_get`，指定绝对路径 `scenario_path` 和可选的 `game_root`。
`all`（默认）或 `overview` 第一页带想定介绍和玩家方简报；`units`、`points`、`missions`
分别读取己方单位、参考点和任务。用从 0 开始的 `offset` 翻页，`limit` 默认 100、最大 500。
留意 `warnings`，特别是简报引用的 HTML 是否随想定一起复制了。

读档可以拟计划。要看当前接触、核对未保存的变化或真正下达指令，继续下面的步骤。

## 2. 部署 CMO 侧 Lua

```powershell
cmo-bridge prepare `
  --game-root "D:\Program Files (x86)\Steam\steamapps\common\Command - Modern Operations"
```

## 3. 在编辑器中挂载两个事件

首次接入、两个事件都没有时，由玩家在推演开始前于编辑器分别挂载以下两个 event，
都设为已启用、概率 100%、无条件。已有命令轮询时，也可让 Agent 连接后补挂第二个。

第一个是可重复的命令轮询 event：

- trigger：**Regular Time**，间隔 1 秒；
- action：**Lua Script**，内容为：

```lua
return ScenEdit_RunScript('CMOAgentBridge/inbox/request.lua')
```

第二个是**不可重复**的结束记录 event：

- trigger：**Scenario Ends / ScenEnded**；
- 独立 action：**Lua Script**，内容为：

```lua
return ScenEdit_RunScript('CMOAgentBridge/on_scenario_ended.lua')
```

把每组 trigger/action 分别关联到自己的 event。需要保留配置时，由玩家另存想定副本。
`prepare` 只部署脚本，不创建事件。只挂了轮询时，在正常推演的首次态势读取窗口内调用一次
`cmo_end_capture_ensure()`，用原请求 ID 查结果。只有 `verified=true` 且状态为 `existing`
或 `created`，才确认挂载完成。已确认两个事件齐全、只读、禁止改动、已结束的场次都跳过这一步。
遇到冲突先检查配置，不反复创建或自动保存。连接失败仍按安装文档检查轮询与时间状态。
不要合并两个 event，也不要手动运行结束记录 action。详见[安装文档](installation.md)。

暂停时 Regular Time 不触发；普通写操作可以先进入本地持久队列。使用 MCP 时，Agent 会先读取
主机侧时间状态：想定正在运行就直接握手，不改变当前倍率；想定已经暂停则用 handshake pulse 以
1x 短暂释放，握手完成后自动重新暂停并恢复原倍率。

## 4. CLI 冒烟测试

```powershell
cmo-bridge invoke bridge.status --args '{}'
cmo-bridge invoke scenario.get --args '{}'
```

成功输出包含：

```json
{
  "ok": true
}
```

返回超时时，确认 CMO 正在运行、打开的是已挂载事件的想定、event 已启用且可重复，以及想定时间
正在推进。

如果想定已经暂停，CLI 会先从 CMO 窗口核验时间状态，并在写入 Lua inbox 前返回
`SCENARIO_NOT_ADVANCING`；不要原样重试。需要纯 CLI 冒烟测试时先手动释放时间，使用 MCP 时则让
Agent 通过 `cmo_simulation_pulse(handshake=true)` 完成受控握手并恢复暂停。

纯 CLI 写操作使用 `cmo-bridge submit`；它只持久化请求，不启动 worker。没有 MCP server 时，随后
运行 `cmo-bridge request-wait <request-id>` 才会在前台启动 worker。等待超时不取消请求，再次
`request-wait` 会继续处理。

## 5. 连接 Agent

MCP server 的标准启动命令：

```text
cmo-bridge serve
```

按使用方式选择配置：

- 只有 ChatGPT / Codex Desktop：使用 [Codex Desktop 本地安装脚本](frameworks/codex.md#只有-chatgpt--codex-desktop)；
  不需要 Codex CLI，但仍需要 `uv` / `uvx`。
- 有 Codex CLI：注册 `stable` marketplace，再用 `codex plugin add` 或 `/plugins` 安装；后续发布会在
  客户端启动时自动刷新。
- Claude Code：安装 `stable` marketplace plugin；plugin 同时携带 MCP 与完整 Skill。第三方
  marketplace 默认不自动更新，需要在 `/plugin` 中为 `cmo-tools` 启用 auto-update。
- [OpenCode](frameworks/opencode.md)、[Cursor](frameworks/cursor.md)、[Qoder](frameworks/qoder.md) 和
  [通用 MCP](frameworks/generic-mcp.md)：既要注册 MCP，也要安装完整的 `operate-cmo` Skill。MCP
  server 本身不会分发 Skill。

重启 Agent 并新建会话，然后先要求它调用 `cmo_bridge_diagnose`；需要时由它在当前会话调用
`cmo_bridge_prepare`。接着调用 `cmo_time_get_state`，若有 `dialog` 先查看通知。
没有弹窗时，想定正在运行就直接调用 `cmo_bridge_status`；
想定已经暂停时调用 `cmo_simulation_pulse`，设置 `handshake=true`，由 Agent 自动短暂释放和复停。
CLI 只用于安装、诊断和人工测试；Agent 正常工作应调用 `cmo_*` tools。

## 6. 处理写操作回执

普通 mutation 工具会立即返回 `QueuedOperationReceipt`，不会在同一次调用中返回 CMO 的最终结果。
保存其中的 `request_id`，再调用：

- `cmo_request_get`：查看一个请求的当前状态和最终结果；
- `cmo_request_wait`：等待指定秒数；等待超时只结束这次等待，不会取消请求；
- `cmo_request_list` / `cmo_queue_status`：查看队列；
- `cmo_request_cancel`：只取消仍为 `queued` 的请求，不能撤销 `active` 请求。

独立修改可连续提交，并按 FIFO 顺序执行。需要上一步返回 GUID 的操作必须等上一步
`completed` 后再提交。CMO 暂停时 mutation 会持续保留；恢复时间后自动执行。读取和 status 仍是
同步 CMO 调用；handshake pulse 只负责连接状态检查。暂停期间若还要刷新其他态势，先用
`cmo_time_set(state="running", rate_code=0)` 以 1x 运行，完成读取后再暂停。需要让已排队操作在暂停
规划窗口内生效时，先用 `cmo_request_list(states=["queued", "active"], limit=null)` 取全量未完成请求，
或以相同筛选翻完所有页，再把全部 `queued`/`active` 的 `request_id`
传给 `cmo_simulation_pulse`。它会以 1x 放行，等待这些请求进入终态，然后尝试重新暂停并恢复原倍率；
遗漏任何非终态请求时，pulse 会在释放时间前拒绝执行。调用前还要确认
`cmo_queue_status.barrier_active=false`。已有未决隔离时 pulse 不释放时间；运行中出现未决隔离时
它会提前返回并尝试复停、恢复原倍率，不会一直等到 timeout。每次都要检查
`final_pause_verified` 和 `prior_rate_restored`；核验失败时由玩家确认 UI 状态。只有所有指定请求均为
`completed` 且所需握手成功时才算成功。MCP 客户端退出不会取消 `active` 请求，
重启后会继续恢复；如果
进程或想定 binding 已变化，旧请求会被拒绝或隔离，而不会跨想定执行。

### 同时创建几支任务

用同一份参数先调 `cmo_plan_preview`，确认后再调 `cmo_plan_apply`。预览不要求连接游戏。
同一计划内可以用别名引用前置任务，最多 8 支新任务共用一张回执。回执 `completed` 后还要看
`operation.result.verified`；若 `status=partial`，检查 `stopped_at` 和已生成的 GUID，
按实际结果补缺，别重新提交整份计划。

### 只想知道刚才发生了什么

在推演运行时，用 `cmo_situation_delta` 记下检查点。稍后传回 `cursor`，或者把它交给
`cmo_watch`，指定等待新接触、飞机出动、任务状态变化或消息等条件。观察工具不负责释放时间。
同一次调用有现实时间和想定时间上限，默认不暂停。用 `cmo_mission_execution_get` 单独核对
任务实际出动和区域活动；不要把编队本身再算成一架飞机。
[输入示例、观察范围和部分成功处理](../plugins/cmo-agent-bridge/skills/operate-cmo/references/mission-workflows.md)

## 7. 选择正确模式

- 默认 `LIVE_PLAYER`：只用己方状态和己方观察到的 contacts，适合公平推演；
- 用户明确要求制作想定时才切换 `SCENARIO_AUTHOR`；
- 明确的测试、注入或裁决使用 `UMPIRE`。

正常推演保持当前倍率，普通命令不需要暂停；如果 Agent 判断当前时间颗粒度足够，连 1x 都不必降。
有一定时效风险但无需重新规划全局时，可以临时降到 1x，完成后恢复原倍率。只有想定开局制定全局
计划、阶段转换、复杂协同部署或其他需要较长推理且态势可能失效的场景，才应先用
`cmo_time_set(state="paused")` 暂停，排入修改，再用 `cmo_simulation_pulse` 让全部非终态队列请求
生效并尝试复停；必须以返回的复停核验字段判断最终 UI 状态。
该 pulse 会短暂推进想定，不是零时间单步。不要因为 MCP 技术上可以读取全知信息，就把敌方真实
单位状态用于 `LIVE_PLAYER` 决策。

运行中只改倍率时，优先使用 `cmo_scenario_time_compression_set(code=...)`，等其队列请求
`completed` 后再依赖新倍率；暂停和恢复仍使用主机时间工具，Lua 不能释放暂停。

## 8. 读取结束记录

自然到时或事件结束后调用 `cmo_scenario_end_report_get()`，不要为读报告恢复时间。它读取匹配
最后成功握手场次的独立结束快照，不实时检查当前加载想定；缺失时明确返回 unavailable。结束后不要
为读报告再次握手；换想定则按正常接入流程重新绑定。其
`finality=scenario_end_event_snapshot` 不保证其他结束动作的加分/损失变更已经完成，因此精确
最终评价需要与 Player Evaluation 和 Scoring Log 一并核对。暂停本身不是结束证明。

如果画面停在 **Scenario End** 通知且报告暂不可用，先查看 `cmo_time_get_state`。
在受托推演中，若 `dialog.type="scenario_end"` 且 `allowed_action="ok"`，Agent 可以用
`cmo_dialog_acknowledge(dialog_id=dialog.id)` 确认通知，再读一次报告。否则请玩家点 **OK**。
Build 1900.27 的自然到时和事件结束测试都要先确认通知；不要为此释放时间、重新握手或循环重试。

## 一个安全的首次任务

向 Agent 发出：

```text
以 LIVE_PLAYER 模式连接当前想定，只调用只读工具：检查 bridge 状态，列出阵营，识别我方阵营，
然后基于我方 contacts 和 missions 给出态势摘要。不要进行任何修改。
```

确认只读链路稳定后，再尝试创建一个初始为 inactive 的任务；等待创建请求完成、取得任务 GUID，
读回校验后再决定是否提交激活请求。
