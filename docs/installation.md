# 安装、升级与卸载

> `v0.11.1` 是 **Preview / GitHub Pre-release**，不是稳定正式版。请先备份想定，并优先在测试副本
> 上验证当前 CMO build、任务流程和写操作。

## 推荐方案：安装 Release wheel

### 前提

- Windows 10/11；
- Command: Modern Operations；
- PowerShell 7 或 Windows PowerShell 5.1；
- 可用的 Agent 框架或其他本地 MCP 客户端。

### 安装 uv

需要 `uv 0.11.26` 或更高版本。如果 `uv --version` 显示的版本已满足要求，可跳过本节。

```powershell
winget install --id astral-sh.uv -e
uv --version
```

已安装但版本较旧时，执行：

```powershell
winget upgrade --id astral-sh.uv -e
uv --version
```

若 `uv` 安装后当前终端仍找不到它，关闭并重新打开 PowerShell。其他官方安装方式见
[uv installation](https://docs.astral.sh/uv/getting-started/installation/)。

### 安装 v0.11.1 Preview

```powershell
$wheel = "https://github.com/Nuclear2/cmo-agent-bridge/releases/download/v0.11.1/cmo_agent_bridge-0.11.1-py3-none-any.whl"
uv tool install --python 3.12 $wheel
uv tool update-shell
```

`uv tool install` 会为 bridge 创建独立环境，不修改全局 Python，也不要求系统已经安装 Python
3.12。重新打开终端后检查：

```powershell
Get-Command cmo-bridge
cmo-bridge --help
```

如果 Agent 是桌面应用，也要完全退出并重开，使它继承更新后的 `PATH`。若仍找不到命令，取得
可执行文件的绝对路径并在 MCP 配置中使用该路径：

```powershell
(Get-Command cmo-bridge).Source
```

JSON 配置中的 Windows 反斜杠要写成 `\\`。

只需离线查看想定时，安装后即可使用 [scenario-file](quickstart.md) 或 `cmo_scenario_file_get`。
它会调用指定安装目录里的 CMO 组件读取文件，不需要运行中的 CMO、Lua 事件或会话。请使用可信的
本机安装目录。已有配置时可省略 `--game-root`，显式传入该参数不会更改默认目录。

## 部署 CMO 侧运行时

使用 plugin 时，推荐新建 Agent 任务并让它先调用 `cmo_bridge_diagnose`；若结果不是 `ready`，
再由它调用 `cmo_bridge_prepare`。准备成功后，同一 MCP 会话立即可用。下面的 CLI 命令用于手工
安装、自动化或 MCP 工具无法加载时的备用路径。

```powershell
cmo-bridge prepare `
  --game-root "D:\Program Files (x86)\Steam\steamapps\common\Command - Modern Operations"
```

如 CMO 安装在其他位置，请替换路径。命令会：

- 把版本绑定的 Lua dispatcher 部署到 `Lua\CMOAgentBridge\versions\...`；
- 创建 `Lua\CMOAgentBridge\inbox\request.lua` 和 `Lua\CMOAgentBridge\poll.lua`；
- 创建独立结束记录脚本 `Lua\CMOAgentBridge\on_scenario_ended.lua`；
- 把 game root 保存到 `%LOCALAPPDATA%\CMOAgentBridge\config.toml`；
- 在 JSON 输出的 `lua_action` 与 `end_capture_lua_action` 中给出两条 action 脚本，并以
  `end_capture_trigger=ScenEnded` 标明结束触发器。

如果之前保存的是另一个 CMO 安装目录，明确替换它：

```powershell
cmo-bridge prepare `
  --game-root "D:\Games\Command - Modern Operations" `
  --replace-saved-game-root
```

每次升级 bridge 后都要重新运行 `prepare`，确保主机 wheel 和 CMO 侧 Lua runtime 属于同一发布版。

## 只读检查与 Windows 权限

只分析存盘文件时，用 `cmo_scenario_file_get` 读取副本即可。即使 CMO 启动失败，也可以先走这条路径。
以下诊断字段和部署前查询从 0.11.0 起提供；旧版缺少字段时，不能据此判断权限。

1. 用 `cmo_bridge_diagnose` 确认目标目录和 `config_path`。要限制想定写入，在这份现有配置中确认
   `allow_mutations = false` 和 `allow_destructive = false`，不要覆盖其他设置。
2. 查看 `policy_source`。`configuration` 仅代表下一次载入的配置；`runtime` 才是本次 MCP 进程
   已加载的值；`unavailable` 表示无法确认。如果 `policy_restart_required=true`，先确认队列空闲，
   重启 MCP 服务，再核对一次。重新运行 `prepare` 不会替换已经加载的策略。
3. 需要连接实机时，可以在 Lua 尚未部署或版本不匹配时先查 `cmo_queue_status`。首次使用可传入
   绝对路径 `game_root`，不会切换保存的根目录。确认没有待执行项或屏障后才做 `cmo_bridge_prepare`。
   它会写入游戏侧桥接文件并启动工作进程，不会自动推进游戏。随后在同一会话再次诊断：
   确认来源是 `runtime`、两个开关都是 `false`，且无需重启。无需试写想定。
4. 这两个开关限制想定写操作。时控和弹窗确认是独立的主机操作；要保持时间不动，只读
   `cmo_time_get_state`，不要握手脉冲、释放时间或确认弹窗。

在同一个交互式 Windows 会话里运行游戏和 MCP 服务，优先使用普通用户权限。
如果 PowerShell 读不到实际进程路径，新版会用 Windows 受限查询接口读取映像路径与启动时间，
继续核对进程和窗口。出现 `PROCESS_IDENTITY_UNAVAILABLE` 或身份不匹配时，不会尝试点击。
检查两边的启动权限和目标目录，切勿用配置路径冒充实际路径。

如果 CMO 单独启动就因 `Temp/Process_*` 被拒绝访问，先解决游戏自己的目录权限问题。
咨询发行方是否支持安装到当前用户可写的独立游戏库或重定位临时目录。不要为排查这个错误
放宽整个 Program Files 的权限，也无需把 Agent 改成管理员运行。Steam 1900.27 的实测不能代替
Matrix 1900.23 上的验证。参见 [Issue #3](https://github.com/Nuclear2/cmo-agent-bridge/issues/3)。

## 在想定中挂载两个桥接事件

首次接入、两个事件都没有时，先运行 `prepare` 部署脚本，再由玩家在推演开始前、时间暂停时，
在 CMO 编辑器里分别创建两个 event。都设为已启用、概率 100%、无条件，不混入玩法动作。
已有命令轮询时只需补第二个，也可以交给成功连接后的 Agent 完成。

命令轮询 event：

1. 一个间隔为 1 秒的 **Regular Time** trigger；
2. 一个 **Lua Script** action：

```lua
return ScenEdit_RunScript('CMOAgentBridge/inbox/request.lua')
```

3. 一个已启用且可重复执行的 event，把这组 trigger/action 只关联到它。

结束记录 event：

1. 一个 **Scenario Ends / ScenEnded** trigger；
2. 一条独立 **Lua Script** action：

```lua
return ScenEdit_RunScript('CMOAgentBridge/on_scenario_ended.lua')
```

3. 一个已启用、**不可重复执行**的 event，把这第二组 trigger/action 关联到它；
4. 若要长期保留，由玩家另存想定副本，回到普通推演时加载这个版本。

不要把两个 trigger 合并到同一 event，不要手动执行结束记录 action。`prepare` 只部署脚本，不会
改写想定事件。玩家确认两个事件都配置好后，Agent 跳过额外检查；否则，Agent 在正常连接成功后，
在首次态势读取窗口内调用一次 `cmo_end_capture_ensure()`。它先检查，缺失时再建立独立事件、
关联组件并启用。等请求完成后应看到 `verified=true` 且状态为 `existing` 或 `created`。
这些操作仍依赖 Lua 轮询，会推进想定。只读任务、明确禁止修改或已经结束的想定不自动补挂，
也不会自动保存、覆盖原想定。若发现已有结束记录事件配置异常，Agent 会说明情况，而不是盲目重复创建。
原有的首次握手、暂停检查和连接恢复流程不变；连接失败不能直接当作事件不存在。
握手成功只说明命令轮询接通，不证明结束事件已经挂好。
只有命令轮询时仍能发命令，但无法自动记录结束快照；已经结束且没有记录的运行不能事后补采。

在测试副本分别验证自然到时和事件结束：结束后不恢复时间，调用 `cmo_scenario_end_report_get()`，
核对它属于此前握手场次。`finality=scenario_end_event_snapshot` 表示记录 action 当时的快照，
不保证其他结束动作都已完成。尤其有终局加分/损失动作时，同时查看 Player Evaluation 和
Scoring Log。Build 1900.27 已实测另存重载、单个空阵营、自然到时与事件结束；全场无存活单位
仍待实机验证。主机以有效文件确认报告可读，不从导出函数的返回数推断成功。
缺失报告返回 unavailable，不代表零损失、未结束或可安全继续推进。
以上两种结束方式，都在点完 **Scenario End → OK** 后才触发记录。
因此通知未确认时可能暂时没有文件；Agent 可在受托推演时确认识别到的终局提示，或请玩家点 OK
后再读，不要重新握手或释放时间。
读取按最后成功握手的 activation 匹配，不按最新文件时间猜场次，也不实时核验当前界面加载的想定。
结束后不要再握手取报告；换想定后按正常接入流程重新绑定。CLI 备用读取为
`cmo-bridge scenario-end-report`，同样不依赖 Lua 轮询。

### 普通推演模式

- 如果想定文件已经保存了两个桥接事件，普通推演可处理命令并在结束时记录报告；
- 如果想定没有事件，玩家无法仅靠尚未连接 CMO 的 MCP 或 CLI 临时补挂；
- 只有命令轮询事件时，Agent 可在连接成功后的首次态势读取窗口中补挂结束记录事件；
- 想定作者可在发布前预置并测试两个事件；玩家也可自行在编辑器补挂，按需另存。

Regular Time trigger 只在想定时间推进时执行。游戏暂停时，普通 mutation 会留在本地持久 FIFO
队列中。MCP server 提供三项 Windows 主机侧时间控制：

- `cmo_time_get_state()`：读取暂停/运行状态、当前倍率和待处理的通知；模态弹窗遮挡时可能返回
  `blocked`，此时倍率未知；
- `cmo_time_set(state, rate_code?)`：幂等地暂停、恢复或选择倍率；`rate_code` 0–3 对应 1x、2x、
  5x、15x，4–5 是一秒与五秒粗粒度火焰模式，实际速度取决于机器性能；
- `cmo_simulation_pulse(request_ids?, handshake?, accept_lineage_id?, timeout_seconds?)`：仅在想定已经
  暂停时，以 1x 短暂放行，等待队列中已列出的全部非终态请求和/或握手完成，然后自动重新
  暂停并恢复原倍率。

前两项的 UI 读取/操作不需要 Lua 轮询。pulse 也会在主机侧控制暂停和释放，但握手或队列请求
要完成，Regular Time 事件仍必须在释放窗口中正常轮询。调用 pulse 前先用 `cmo_request_list`
传 `states=["queued", "active"], limit=null`，或以同一筛选翻完所有页，将全部未完成 UUID 一并传入；
默认最近 50 条历史不保证完整。
遗漏任何非终态请求都会在时间释放前触发
`STATE_CONFLICT`。

首次连接时先读取时间状态：想定正在运行就直接调用 `cmo_bridge_status`，不要改变倍率；已经暂停则
调用 `cmo_simulation_pulse(handshake=true)`。正常推演中的普通指令也应保持当前速度，只有复杂规划
才暂停；中等时效风险可以临时降到 1x。pulse 超时不会取消或重新提交 durable request，并会尽力
复停。由于 Lua 事件仍需要时间推进，这不是零时间单步。

运行中仅调整倍率时，优先用 `cmo_scenario_time_compression_set(code=...)` 并等待其队列请求
`completed`；它不能越过先前的 FIFO 请求，也不能释放已暂停的想定。暂停、恢复或需要立即核验的
UI 状态切换仍使用 `cmo_time_set`。

时间工具需要 MCP server 与 CMO 位于同一交互式 Windows 会话，且只有一个可明确识别的 CMO
主窗口。它们使用语义 UI Automation，不发送全局键鼠输入；CMO 仍可能在按钮调用时短暂出现在
前台，bridge 只会尽力恢复原前台窗口。阻塞主窗口的 modal 对话框或无法验证的 UI 状态会导致
时间控制停止。用 `cmo_dialog_acknowledge(dialog_id=dialog.id)` 可在后台确认已识别的新消息和
终局通知。普通消息的完整各页在返回的 `dialog.messages` 里，关闭后仍保持暂停。
参考[弹窗处理](../README.md#突然停表时先看弹窗)。其余对话框由玩家处理。

mutation 工具返回 `QueuedOperationReceipt`。用其中的 `request_id` 调用 `cmo_request_get` 或
`cmo_request_wait` 取得最终结果；等待超时不会取消请求。`cmo_request_list` 和 `cmo_queue_status`
完全在本机读取队列状态，暂停时也可用；`cmo_request_cancel` 只能取消尚为 `queued` 的请求，不能
撤销已经 `active` 的请求。Agent 或 MCP 退出不会取消 active 请求，重启后会恢复；进程或想定
binding 不一致时，旧请求会被拒绝或隔离，不会跨想定执行。

## 安装 Agent 集成

### 只有 ChatGPT / Codex Desktop

没有可用的 `codex` CLI 时，下载 Release 脚本后再执行：

```powershell
$installer = Join-Path $env:TEMP "install-codex-desktop.ps1"
Invoke-WebRequest `
  -UseBasicParsing `
  -Uri "https://github.com/Nuclear2/cmo-agent-bridge/releases/download/v0.11.1/install-codex-desktop.ps1" `
  -OutFile $installer
powershell.exe -NoProfile -ExecutionPolicy Bypass -File $installer
```

不要用 `irm | iex` 直接执行网络内容。脚本只安装本地 Personal marketplace 与 plugin 源，不会安装
Codex CLI，也不会编辑 `config.toml` 或插件缓存。完全退出并重启 Desktop 后，在
**Plugins → Personal** 中打开 `cmo-agent-bridge` 并点击安装。此路径仍需要 `uv` / `uvx`。

### 有 Codex CLI

```powershell
codex plugin marketplace add Nuclear2/cmo-agent-bridge --ref stable
codex plugin add cmo-agent-bridge@cmo-tools
```

也可以注册 marketplace 后打开 `/plugins`，从 **CMO Tools** 安装。远程自建 marketplace 不会
自动出现在官方插件目录中，必须先完成第一条命令。
`stable` 分支只指向最后一个完整发布的 Release。Codex 启动时会自动检查该 Git marketplace；
要立即刷新，可运行 `codex plugin marketplace upgrade cmo-tools`，然后新建 Agent 任务。

### Claude Code

```powershell
claude plugin marketplace add Nuclear2/cmo-agent-bridge@stable
claude plugin install cmo-agent-bridge@cmo-tools --scope user
```

Claude Code 默认关闭第三方 marketplace 的自动更新。安装后在 `/plugin` → **Marketplaces** →
`cmo-tools` 中启用 auto-update，后续版本就会自动跟随 `stable`。

Codex 和 Claude plugin 都同时安装 MCP 配置与完整 `operate-cmo` Skill。

### OpenCode、Cursor、Qoder 与其他 MCP 客户端

这些框架需要完成两件事：注册下面的 stdio MCP server，并按“安装 operate-cmo skill”一节复制
完整 Skill。MCP 只提供工具，不会携带 Skill。

## 注册 MCP server

安装后的标准 `stdio` 启动命令是：

```powershell
cmo-bridge serve
```

不要在普通终端里等待它输出；它会等待 MCP 客户端通过 stdin 发送协议帧。按照所用框架配置：

- [Codex](frameworks/codex.md)
- [Claude Code](frameworks/claude-code.md)
- [OpenCode](frameworks/opencode.md)
- [Cursor](frameworks/cursor.md)
- [Qoder](frameworks/qoder.md)
- [通用 MCP 客户端](frameworks/generic-mcp.md)

plugin 不在 zip 中重复内嵌 wheel；它用固定版本的 `uvx` URL 启动同一个 Release wheel。持久安装
wheel 仍是运行 `prepare`、CLI 诊断和手工测试最直接的方式。

## 安装 operate-cmo skill

MCP server 提供工具，skill 提供如何评估、规划和安全使用这些工具的知识。若框架不使用本仓库的
plugin marketplace，可下载 Release 中的独立 Skill 包：

```powershell
$skillZip = Join-Path $env:TEMP "operate-cmo-skill-0.11.1.zip"
$skillRoot = Join-Path $env:TEMP "operate-cmo-skill-0.11.1"
Invoke-WebRequest `
  -UseBasicParsing `
  -Uri "https://github.com/Nuclear2/cmo-agent-bridge/releases/download/v0.11.1/operate-cmo-skill-0.11.1.zip" `
  -OutFile $skillZip
Expand-Archive -LiteralPath $skillZip -DestinationPath $skillRoot -Force
```

解压后的完整 Skill 目录是 `$skillRoot\operate-cmo\`，其中包含 `SKILL.md`、`agents/` 和
`references/`。把整个 `operate-cmo` 目录复制到对应 Agent 框架的 Skill 搜索路径。

如果机器上已安装 Git，也可从标签固定的源码取得：

```powershell
git clone --depth 1 --branch v0.11.1 https://github.com/Nuclear2/cmo-agent-bridge.git
cd cmo-agent-bridge
```

要复制的是：

```text
plugins/cmo-agent-bridge/skills/operate-cmo/
```

必须复制整个目录，不能只复制入口文件。各框架的目标目录见对应配置文档。

## 免安装运行：uvx

不想持久安装 CLI 时，可让 `uvx` 从 Release wheel 启动隔离环境：

```powershell
$wheel = "https://github.com/Nuclear2/cmo-agent-bridge/releases/download/v0.11.1/cmo_agent_bridge-0.11.1-py3-none-any.whl"
uvx --python 3.12 --from $wheel cmo-bridge --help
uvx --python 3.12 --from $wheel cmo-bridge prepare `
  --game-root "D:\Program Files (x86)\Steam\steamapps\common\Command - Modern Operations"
```

对应的 MCP 命令为：

```text
uvx --python 3.12 --from https://github.com/Nuclear2/cmo-agent-bridge/releases/download/v0.11.1/cmo_agent_bridge-0.11.1-py3-none-any.whl cmo-bridge serve
```

`uvx` 不创建持久 tool 安装，但会使用 `uv` 的下载缓存。它适合试用和固定版本的可移植配置；长期
使用推荐 `uv tool install`，启动配置更短，也更容易排查 PATH 和版本问题。

## 从源码开发

```powershell
git clone https://github.com/Nuclear2/cmo-agent-bridge.git
cd cmo-agent-bridge
uv sync --locked
uv run --locked cmo-bridge --help
```

源码开发运行不等同于最终用户安装；MCP 客户端若要从源码启动，必须把 `cwd` 指向这个正常克隆
的仓库根目录，并使用 `uv run --locked cmo-bridge serve`。

## 冒烟测试

下面是纯 CLI 测试，因此需要让 CMO、目标想定和轮询事件运行，且时间至少为 1x：

```powershell
cmo-bridge invoke bridge.status --args '{}'
cmo-bridge invoke scenario.get --args '{}'
```

`invoke` 会先核验 CMO 窗口的暂停状态。已验证暂停时，它会在发布 Lua 请求前返回
`SCENARIO_NOT_ADVANCING`，不会等待轮询或自动重试；先手动释放时间再做纯 CLI 测试，或改用 MCP
的受控 handshake pulse。若时间已经推进却仍然超时，再检查轮询 event 是否启用、可重复并正确关联。

成功时输出包含 `"ok": true`。若超时，依次检查：

1. `Command.exe` 是否正在运行；
2. CMO 是否打开了正确想定；
3. event 是否启用、可重复并关联了正确的 trigger/action；
4. 想定时间是否正在推进；
5. `prepare` 是否在当前 bridge 版本安装后重新执行；
6. Agent 是否启动了一个新的会话并加载了 MCP server。

CLI 适合诊断；Agent 的正常操作应通过 `cmo_*` MCP tools 完成。
MCP Agent 遇到已暂停的想定时可以自行调用 handshake pulse，不需要玩家为状态检查手动释放时间。

### 纯 CLI 队列命令

`cmo-bridge submit <operation> --args '<json>'` 只把 mutation 持久化到 SQLite 并返回回执；它
不会启动后台 worker，也不会等待 CMO。若没有 MCP server 正在运行，请用
`cmo-bridge request-wait <request-id> --timeout <seconds>`：该命令会在前台启动 worker，等待到请求
完成或本次等待超时，然后停止前台 worker。worker 服务整个 FIFO；如果等待的是较后的 request，
它会先执行排在前面的请求。等待超时不取消请求；之后再次运行 `request-wait`，或启动正常的 MCP
server，都会继续处理同一 durable request。

`request-get`、`request-cancel` 和 `queue-status` 只操作本地队列，不会启动 worker。仅执行
`submit` 后就退出，且没有 MCP server 或后续 `request-wait` 时，请求会安全地留在队列中，但不会
自行送达 CMO。

## 升级

### 升级与 prepare 的安全门槛

在升级 wheel/plugin、停止旧 MCP server 或运行新版 `cmo_bridge_prepare` / `cmo-bridge prepare`
之前，先停止提交新 mutation，并用当前版本把未完成工作收敛：

1. 调用 `cmo_queue_status`，或运行 `cmo-bridge queue-status`；要求 `queued=0` 且 `active=0`。
   若 `barrier_active=true`，检查 `active_barriers` 中的请求 ID、operation、operation class、
   `host_request_state`、`queue_state` 和来源；不要仅凭“quarantine”一词选择恢复命令。
   `completed`、`rejected`、`quarantined`、`cancelled` 的历史计数本身不妨碍升级。
2. 用原 `request_id` 等待 active 请求完成；不再需要的 queued 请求可以取消。不要用重新提交代替
   等待，也不要在请求 active 时关闭旧版本并直接升级。
3. 等待当前 worker 完成 pending journal 的最终收敛。pending journal 是恢复证据，不能手工删除。

`prepare` 会在持有 bridge lock 时再次检查队列、pending journal 和 Host 非终态证据。v0.7.3 起，
没有 queue row 或 journal 的旧版 `status`/`read` 孤立记录会通过专用 CAS 自动终结，因为它们不能
改变想定；不会伪造 mutation journal。若仍返回 `STATE_CONFLICT`，查看 `pending_journal`、
`nonterminal_queue_requests` 和 `host_quarantine_barriers`：Lua runtime 尚未改写。重新启动产生这些
状态的当前/旧版本，让 worker 恢复并完成，或取消仍为 queued 的请求；真正 effectful 且缺失 journal
的 Host 证据需要先调查，不能直接放行。不要手工删除或构造 journal。

升级后第一次提交 mutation 前，应完全结束或重载仍在使用旧发布版的 Agent 任务，而不只是另开一个
新任务。0.6.2 起 worker 会跳过 runtime snapshot 不属于自己的队首，但更早版本的已运行 worker
无法获得这一修复；因此从 0.6.1 或更早版本升级时，必须先退出旧客户端/会话，再启动新版本。

如果隔离请求所属的原想定仍可打开，应使用产生该请求的版本运行普通 `resolve-quarantine`，并依据
原想定中的实际结果选择 `applied` 或 `not_applied`。只有在请求来自旧 bridge release、原想定已经
永久废弃、当前加载的是全新想定，而且你明确确认旧操作应视为未执行时，才使用离线维护入口：

```powershell
$preview = cmo-bridge abandon-obsolete-quarantine `
  --game-root "D:\Program Files (x86)\Steam\steamapps\common\Command - Modern Operations" |
  ConvertFrom-Json

# 核对 request_id、operation、required_release_id 和 disposition=not_applied 后：
cmo-bridge abandon-obsolete-quarantine `
  --game-root "D:\Program Files (x86)\Steam\steamapps\common\Command - Modern Operations" `
  --confirmation-token $preview.confirmation_token
```

该命令不与 CMO 握手，也不会重放请求；它只把精确匹配的旧 release journal、ledger 与可能残留的
同一请求 ACTIVE queue 行一致地收敛为 `not_applied`。确认令牌 60 秒有效；当前 release 的 journal、
任何 queued 请求或其它 active 请求都会被拒绝。不要用手工删除 pending 文件或直接修改 SQLite
来代替它。

通过 marketplace 安装的用户可以持续跟随 `stable` 发布通道；已经打开的任务不会热替换 MCP
工具。Codex 会在客户端启动时检查，也可立即运行：

```powershell
codex plugin marketplace upgrade cmo-tools
```

Claude Code 需要先在 `/plugin` 中为第三方 marketplace `cmo-tools` 启用 auto-update，或手动运行：

```powershell
claude plugin marketplace update cmo-tools
claude plugin update cmo-agent-bridge@cmo-tools --scope user
```

随后运行 `/reload-plugins`、重启客户端或新建任务，并让 Agent 调用 `cmo_bridge_diagnose` 与所需的
`cmo_bridge_prepare`。只有 Desktop 本地安装脚本的用户需要重新运行目标 Release 的新版脚本。

独立安装 CLI/wheel 的用户查看目标 Release 的 wheel 文件名，然后执行：

```powershell
$wheel = "https://github.com/Nuclear2/cmo-agent-bridge/releases/download/v0.11.1/cmo_agent_bridge-0.11.1-py3-none-any.whl"
uv tool install --force --python 3.12 $wheel
cmo-bridge prepare `
  --game-root "D:\Program Files (x86)\Steam\steamapps\common\Command - Modern Operations"
```

随后更新 plugin/skill，重启 Agent 并新建会话。不要让旧 MCP 进程和新 Lua runtime 混用。

## 卸载

先从 Agent 框架中移除 `cmo` MCP server 或 marketplace plugin，然后：

```powershell
uv tool uninstall cmo-agent-bridge
```

bridge 的本机配置和状态位于 `%LOCALAPPDATA%\CMOAgentBridge`，CMO 侧文件位于
`<game-root>\Lua\CMOAgentBridge`。只有确认不再有想定或 Agent 使用它们后，才手工删除这些目录。
已经保存进想定的 event，需要由想定作者在编辑器中移除并重新保存；仅在当前运行中新增、未保存的
终局事件会随本次运行丢弃。
