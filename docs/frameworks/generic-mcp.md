# 通用 MCP 客户端

任何支持本地 `stdio` transport 和 MCP tools 的客户端都可以启动 CMO Agent Bridge。

## 最小配置

常见 JSON 结构如下：

```json
{
  "mcpServers": {
    "cmo": {
      "type": "stdio",
      "command": "cmo-bridge",
      "args": ["serve"]
    }
  }
}
```

有些客户端省略 `type`，有些把命令写成数组。保持最终启动的进程等价于：

```text
cmo-bridge serve
```

该进程的 stdout 只用于 MCP 协议，不能被启动脚本的调试文字污染。若客户端不继承 PATH，使用
`(Get-Command cmo-bridge).Source` 返回的绝对路径。

## uvx 版本固定配置

客户端也可以不持久安装 wheel，直接启动：

```json
{
  "mcpServers": {
    "cmo": {
      "type": "stdio",
      "command": "uvx",
      "args": [
        "--python",
        "3.12",
        "--from",
        "https://github.com/Nuclear2/cmo-agent-bridge/releases/download/v0.10.0/cmo_agent_bridge-0.10.0-py3-none-any.whl",
        "cmo-bridge",
        "serve"
      ]
    }
  }
}
```

长期使用推荐先 `uv tool install`，再用更短的配置。无论哪种方案，都必须先运行一次
`cmo_bridge_diagnose` 与所需的 `cmo_bridge_prepare`，并在想定内挂载轮询事件。CLI `prepare`
只作为 MCP 工具无法加载时的备用入口。

连接想定时先调用 `cmo_time_get_state`。如果想定正在运行，直接调用 `cmo_bridge_status`；如果已经
暂停，调用 `cmo_simulation_pulse(handshake=true)`，由 Agent 以 1x 短暂释放、完成握手并自动复停。
客户端不需要为暂停状态设计额外的玩家确认流程。
如果本地队列已有未完成请求，先调用 `cmo_request_list`，并在 pulse 的 `request_ids` 中包含全部
`queued`/`active` UUID；不完整的列表会在释放时间前被拒绝。

## 客户端能力要求

- 支持 MCP `tools/list` 和 `tools/call`；
- 能启动本机进程并保持双向 stdio；
- MCP server 与 CMO 运行在同一交互式 Windows 会话；
- 工具超时建议至少 120 秒；
- server 启动超时建议至少 30 秒；
- 一次会话只启动一个 bridge server，避免相同工具重复注册。

## 安装 Skill

注册 MCP 只会提供 `cmo_*` 工具，不会告诉 Agent 如何评估态势、组织任务或校验操作。Agent Skills
不是 MCP 协议的一部分，因此必须另外安装完整的 `operate-cmo` Skill。

下载并解压独立 Skill 包：

```powershell
$skillZip = Join-Path $env:TEMP "operate-cmo-skill-0.10.0.zip"
$skillRoot = Join-Path $env:TEMP "operate-cmo-skill-0.10.0"
Invoke-WebRequest `
  -UseBasicParsing `
  -Uri "https://github.com/Nuclear2/cmo-agent-bridge/releases/download/v0.10.0/operate-cmo-skill-0.10.0.zip" `
  -OutFile $skillZip
Expand-Archive -LiteralPath $skillZip -DestinationPath $skillRoot -Force
```

把解压后的整个 `$skillRoot\operate-cmo\` 目录安装到客户端的 Skill 搜索路径；它已包含
`SKILL.md`、`agents/` 和 `references/`。如果客户端不支持 Agent Skills，可把这些说明作为
系统/项目指令导入，但不要声称客户端已经原生安装 Skill。
