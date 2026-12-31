# Changelog

本项目遵循 [Semantic Versioning](https://semver.org/)。

## [Unreleased]

## [0.13.0] - 2026-12-31 (Preview)

- 新增 `cmo_mission_snapshot`。在一次 Lua 轮询内汇总玩家方多项任务，区分单位和编队，
  提供出动、在区、返航、整备、损伤、燃油分布、武器状态和需要跟进的单位 ID。
  可以重复使用检查点对照任务和接触变化，无需分批拉取所有成员详情。
- `cmo_watch` 支持等待接触首次符合类型和立场、巡逻区持续缺员、任务出动数
  低于指定值，或某项任务在规划器中标为完成。缺员按同一任务的不同想定时刻计数，
  名单不完整不按零处理。仍默认不暂停。
- 区分任务开关与规划器阶段。即使 CMO 仍将已完成的任务标为激活，也不会再报缺员。
- 监视命中时若指定自动暂停，直接使用会检查当前状态和核对结果的暂停命令，
  减少一次独立的 Windows 时控查询。普通时控调用仍返回操作前、后的状态。
  监视结果单列暂停核验耗时和倍速档位，提醒高倍速下采样时间与停表时间可能不同。
- 更新操作指南和 MCP 工具说明，区分任务总览、单机明细和通知游标。
  单位、任务、接触等 9 个需要选择阵营的工具在字段旁注明了 GUID 和名称二选一。

## [0.12.0] - 2026-12-28 (Preview)

### 状态和任务查询

- 批量状态查询可选带回逐油箱余量、整备和升空计时。跟踪任务或指定单位时，
  态势检查点也能在同一轮返回当前单位状态，省去重复查单机的等待。
- 同时跟踪指定单位和任务时，先按点名顺序取样，剩余名额才分给其他任务成员。
  超出取样上限的已知单位单列在 `omitted_unit_guids`，与读取失败的单位区分。
- 开局按批次检查候选单位状态，按机型和已知挂载抽查共性能力。实际余弹、损伤和
  传感器状态仍须按单个单位判断。
- 任务列表先筛选、排序、分页，再展开本页详情。MCP 的 `cmo_mission_list` 默认
  每页从 100 条改为 8 条，仍可指定页长。按 `next_cursor` 继续，直到它为空。
- 支援任务的执行报告用 `mission.track` 保留有序航线，不再把三个以上的支援点
  连成区域并误报进出。观察时如有参考点无法解析，不会跨过缺失点拼接航线或区域。

### 任务修改和执行

- 修复打击任务的触发条件以“名称: 编号”回读时，修改已生效却被隔离的问题。
  最低编队数按完整枚举名识别，避免把 12 个编队误读成 1 个。
- 修复任务高度等数值由游戏按单精度存储时，写入成功却因极小的舍入差异被隔离的问题。
  返回值仍是游戏实测值。若写入结果确实无法确定，队列回执会保留游戏提供的原因。
- 修复飞行计划插入或删除航点可能偏一位的问题。调用方仍传列表行号和 GUID，
  插件根据 CMO 的实际编号和类型码核对首个匹配点。未编号或无法唯一定位时不会写入。
  未通过核验时，`detail` 现在区分 CMO 返回的信息、
  重新读取失败、航点数未变和修改结果不符，便于判断下一步。
- 更新改航指引：已分配飞行计划的飞机可能恢复计划航线。推演继续后核对实际航点和航向，
  避免把写入回执当成持续改航的证据。
- 更换挂载时，CMO 可能重置整备时间却保留原挂载。现在在游戏接受命令且能读回
  同一架飞机的挂载时，回执会给出请求和实际编号、`verified`、武器及剩余整备时间。
  编号不符不再阻塞后续命令；没有可靠读回时仍保留隔离。
- 修复加油条令的长选项名称在部分 CMO 版本中被静默忽略的问题。仍可传名称、
  数字或 `inherit`，写入回执显示游戏实际生效的条令。
- 修复游戏以武器信息加嵌套 `WRA` 表返回规则时读到空列表的问题。写入优先使用
  游戏返回的完整规则，不完整时才补读。查询特定武器时建议传入 `weapon_dbid`。
  如果只返回武器身份信息，不能据此推断交战设置或认定写入成功。
- CMO 明确拒绝加油或未分配攻击指令时，请求以 `rejected` 结束，后续命令可继续执行。
  加油失败保留游戏原文。Lua 异常或无法确认的返回值仍按结果未知处理。

### 时控、通知与队列

- 时控优先在游戏时间工具栏中定位控件，动作完成时直接使用核验读数。窗口响应慢时，
  普通只读查询可以与暂停检查并行；暂停或弹窗先被识别时，撤回等待中的查询。
  握手、写入和隔离处置不参与这项并行优化。
- 修复读操作完成时，后台暂停检查进程恰好退出可能导致继续等待的问题。
  时间控制助手已退出时也会保留原来的取消或超时信号。
- 合并通知中相邻两页文字相同时，可通过文档标识或首尾翻页按钮的状态变化确认进度。
  逐页保留重复内容；读完后用通知自己的关闭按钮，不连带恢复时间。无法核实翻页时
  仍会留下窗口供玩家检查。
- 修复后台写入尚未结束时，同一 MCP 客户端紧接着读取会误报根目录锁冲突的问题。
  两者仍共用一个游戏收件箱。需要依赖写入结果时，先等待该请求完成。
- 高倍速轮询短暂占用收件箱时，Windows 替换文件可能返回“拒绝访问”。
  现在仅重试这一步，不重发游戏命令；持续拒绝仍报告原始错误。

[Steam 版实机验证](docs/validation-0.12.0.md)

## [0.11.1] - 2026-12-27 (Preview)

- 修复关闭 CMO 消息后偶发的时控失败。Windows 有时会把同一进程的临时窗口当作主窗，
  导致读不到播放键、无法恢复倍率。现在按游戏进程和 `MainForm` 定位，再核对播放或暂停键
  和倍率框。操作后和异常复停时也会核对原窗口。

[Steam 版实机验证](docs/validation-0.11.1.md)

## [0.11.0] - 2026-12-27 (Preview)

- 新增只读地形工具 `cmo_terrain_point` 和 `cmo_terrain_batch`。一次最多取 100 个点，
  按输入顺序返回海拔、坡度、覆盖类型和海陆判断。感谢 [@keymaster4225](https://github.com/keymaster4225)
  贡献[实现和测试](https://github.com/Nuclear2/cmo-agent-bridge/pull/2)。
- Windows 读不到进程路径时，改用受限查询核对映像和启动时间。诊断会区分已保存与实际
  生效的写入开关，并提示何时需要重启。感谢 [@gcfgcw4c7v-lab](https://github.com/gcfgcw4c7v-lab)
  提供 [Matrix 版的复现细节](https://github.com/Nuclear2/cmo-agent-bridge/issues/3)。
- 部署前即可检查本地队列；同一会话再次准备时会复查并修复失效的部署。
- `cmo_unit_get` 能独立读取当前航线。`cmo_watch` 返回日志回读起点、过滤数量和超出模拟时间
  预算的秒数。补充近失、接触年龄、空 WRA 和队列时间戳的判读说明。

[Steam 版实测与适用范围](docs/validation-0.11.0.md) · [地形采样示例](docs/spatial-queries.md)

## [0.10.1] - 2026-12-27 (Preview)

- 新增 `cmo_dialog_acknowledge`。在 `cmo_watch`、`cmo_time_get_state` 或暂停错误中查看
  游戏提示，按当前 ID 确认新消息或终局通知。多页消息按顺序返回，关闭时不恢复时间。
- 普通只读 MCP 请求在等候期间也会检查意外暂停。已发出的写命令不受影响。
- 任务监控按需读取字段，同一次采样共享任务和参考点清单；在 `cmo_watch` 的输入说明中
  标明 `message_cursor` 需配合 `scenario_message` 条件使用。
- 修复离线读取漏掉编队长机的问题。先解析单位引用，再按阵营筛选、去重及分页。

[Sea of Fire 实测与适用范围](docs/validation-0.10.1.md)

## [0.10.0] - 2026-12-27 (Preview)

新增 5 个 MCP 工具，把任务批量创建、执行检查和有时限的观察放在同一版。
[Steam Build 1900.27 实机验证和限制](docs/validation-0.10.0.md)

### Added

- `cmo_plan_preview` 离线校验草案；`cmo_plan_apply` 一次提交最多 8 支新任务。支持自动创建参考点、
  本地别名、前置任务、编队与分配、可选起飞时间或 TOT、最后统一请求激活。按步骤返回实际 GUID 和结果；
  **不保证回滚**，部分成功时应按回读结果修正。
- `cmo_mission_execution_get` 比较任务设置与实际执行。分别报告编队、成员、出动和区内活动，
  标示数据不完整、未知和区域估计。
- `cmo_situation_delta` 以同局、同阵营和同一观察范围的游标比较接触、任务、单位和得分。
- `cmo_watch` 在一次调用内按条件采样，兼读原生日志和终局报告。遇暂停或模态窗口返回原因；
  只有显式请求时才在匹配后尝试暂停。

### Changed

- Skill 补充按任务规划、观察和处理部分成功的流程。沿用现有轮询与终局事件，升级后需准备匹配版本的运行时。
- 仅对长时间未完成的只读观察补查一次暂停或弹窗，不重发原命令。

## [0.9.0] - 2026-12-27 (Preview)

新增 21 个 MCP 工具。Steam Build 1900.27 实机结果、计分差异和未验证范围见
[验证记录](docs/validation-0.9.0.md)。

### Added

- `cmo_scenario_file_get` / CLI `scenario-file`：指定本机 `.scen` 或 `.save`，按保存时选择的
  玩家方读取简报、计分阈值、兵力、参考点、任务、依赖、航线和时间信息。无需启动游戏或安装 Lua 事件。
- `cmo_situation_get`：一次轮询取得玩家方、想定时间、分数及四类列表的概览，分别标明截断和不可用。
- `cmo_end_capture_ensure`：连接后检查或补挂专用终局事件，按组件 ID 关联并读回核验。
- 支持 H/L 时间和锚点、任务阶段、优先级、前置任务和时间条件、单位多任务队列。
  支持按 ID 和序号增删已生成航线的航点，并请求 CMO 刷新航线。
- 支持查询公开包装器字段、普通区／禁航区／排除区、单位初始状态、归属基地、实际驻场和编队站位。
  编辑器删除扩展到参考点、区域和非玩家阵营，沿用权限设置和预览／确认机制。

### Changed

- 按离线查看、现场推演和结束复盘选择数据源。Skill 入口精简，具体操作移到按需读取的参考文档。
- 连续读取在同一进程、版本和有效会话下复用握手。每次仍读新状态，暂停时仍执行时间检查。
- 创建飞行计划默认不覆盖已有 flight。经授权完全重建时，`replace_flight_guids` 必须与当时的
  全部 flight ID 相符。返回实际时刻及新增、消失的 ID；没有新增时不再宣称生成成功。

### Fixed

- 正确识别带产品版本的 Build 字符串。延迟到达的旧命令不再改变终局快照归属；
  重载后旧请求被拒绝，执行前拒绝的写操作附上未开始执行的证据。
- MCP 握手的服务器版本使用 Bridge 自身版本，避免把 Python MCP SDK 版本误认成插件版本。
- Desktop 安装脚本兼容 Windows PowerShell 5.1 的解压接口，缩短临时路径，避免复制深层 Skill 文件时超长。
- CMO 返回空值但仍修改计划时刻时，使用任务回读判断结果。航点接口处理 Lua 数组与
  编辑方法不同的索引起点；编队方位支持负角度和跨北方向的读回。

## [0.8.0] - 2026-09-05 (Preview)

已在 Build 1868 完成本机时间控制与自然终局冒烟。
自然终局记录需先确认 CMO 的 Scenario End 通知；事件强制结束、真实全灭和保存重载尚待实机覆盖。

### Added

- 新增独立 `ScenEnded` 记录入口与宿主工具 `cmo_scenario_end_report_get`（CLI：
  `scenario-end-report`）。结束后可读取最后成功握手场次的结束事件快照，无需再次推进时间。
  快照包含场次身份、采集时刻、各阵营战损、消耗和得分；缺失数据标为 partial/unavailable，
  不将未知得分当作 0，不承诺先于/晚于想定作者的其它结束动作。
- `prepare` 同时部署终局脚本并输出两个事件的 Lua action。README、快速开始和 Skill 指导
  玩家在无事件的白板想定中一次性挂好 Regular Time 命令事件与独立 ScenEnded 记录事件。
  已有命令轮询时，Agent 在连接成功后的首次态势读取窗口内检查、补挂终局事件；玩家确认
  已挂好则跳过检查。保留原有连接诊断、握手和恢复流程，不额外反复释放时间，不自动保存想定。

### Fixed

- 时间状态读取移除重复控件扫描，时间修改复用已核验的动作结果。倍率控件搜索优先限定在
  目标控件及同进程弹出窗口；超时保留阶段、耗时、关联 ID 及操作可能生效的证据。
- 单位条令/WRA 支持仅以单位 GUID 定位；MCP schema 明示 scope 条件必填、互斥关系，
  `full_wra` 不再容易被误解为可省略目标。WRA 仍要求接触目标或目标类别二选一。
- 修正倍率控件比较使用错误 UIA 类型的问题；回归测试通过本机反射核验方法签名。
- RegularTime 的 `Interval=0` 可正常通过校验；schema 和说明明确其为 1 秒预设编码，
  不是零秒，五分钟示例也改用预设编码 5。

### Changed

- 公共 `cmo_request_list` 默认最近 50 项，全部公开列表均按新到旧排列；支持 `states`、
  `cursor`/`next_cursor` 和显式 `limit=null` 全量查询，筛选和限制在 SQL 执行。内部 FIFO 和
  pulse 的完整待执行检查不变。Skill 明确 pulse 必须使用完整 queued/active 集合。
- 运行中的单纯改速优先使用已有 Lua 工具；减少重复显式 UI 状态查询，仍保留同步读取的暂停
  检查和错误恢复。未增加高倍速自动检查点或常驻 UI 进程。

## [0.7.3] - 2026-08-13 (Preview)

这一版修复了只读/状态请求在主机发布边界发生异常后，可能留下无法解除的全局 mutation barrier
的问题，并让升级准备流程能够安全收敛旧版本遗留的同类记录。

### Fixed

- `status`/`read` 请求即使在 inbox 原子发布、回读或 idle 恢复边界发生不确定失败，也会使用独立的
  non-effectful resolution 记录安全终结；记录保留失败阶段、异常类型和可用的 Win32 错误码，且不会
  伪造只属于 mutation 的 pending journal。
- QueueService、QueueWorker 与 `prepare` 现在遵循同一套 Host barrier 策略：只有处于合法 Host-only
  状态的 `status`/`read` 可以放行；mutation、destructive、reconcile、异常 queue 关联与动态分类
  继续 fail-closed。worker 在持有 RootLock、完成恢复之后、领取下一个请求之前会再次核验屏障。
  因此孤立的 `bridge.status` 不再封锁作战写入，真正可能改变想定的未决证据仍然不能绕过。
- `prepare` 会在改写 Lua runtime 前，以 SQLite CAS 自动终结没有 queue row 或 journal 的旧版
  `status`/`read` 孤立记录；若存在 pending journal、关联 queue row、effectful Host 非终态或异常
  状态，则整体拒绝并返回具体 blocker，不会部分迁移或覆盖 inbox。
- `cmo_queue_status` 增加 `active_barriers` 明细，直接报告阻断请求的 ID、operation、operation class、
  Host request state、queue state、Host/queue 来源和可用的队列序号，避免只看到历史 quarantine
  计数却无法定位当前屏障或误选恢复路径。
- `cmo_unit_overview` 的 MCP Schema、工具描述和 Skill 明确标出 `page_size` 只接受 `1..50`、默认
  `40`，并要求通过 `next_cursor` 续页，避免客户端摘要丢掉数字约束后让 Agent 猜测页大小。

### Changed

- 项目版本升级到 `0.7.3`。

### Testing

- 覆盖未来 status/read 发布歧义、失败证据持久化、专用 CAS 的身份/状态边界、旧版孤立记录迁移、
  effectful journal-less 请求阻断，以及 QueueService/QueueWorker/DYNAMIC fail-closed 一致性。
- 验证 MCP/CLI barrier 明细和 `cmo_unit_overview` 页大小 Schema；`2668` 项非实机测试与 `20` 项
  发行测试通过，Ruff、严格 Pyright、协议清单/语料、Skill 与插件校验均通过。

## [0.7.2] - 2026-08-13 (Preview)

这一版澄清了航空任务的编组与在位数量语义，明确自动交战 Patrol 的任务 AI 控制边界，并默认
保留全部玩家可见的无阵营前缀消息，减少兵力误算、过度微操和日志漏判。

### Fixed

- 澄清 `cmo_mission_update` 的航空兵力字段：`flight_size` 表示每个飞行编队的飞机架数，历史字段
  `minimum_aircraft_required` 实际表示 `Flight_xN` 最低完整编队数量，`on_station` 表示在位的单个
  单位数量；MCP 输入、任务回读 Schema 和 Skill 均加入单位、联动关系及四机编队算例。
- 原生消息日志现在默认返回 CMO 对玩家可见但没有阵营前缀的全部记录，包括武器终端、干扰、诱饵和
  系统信息；沿用现有 JSON 条目及 `text` 纯文本投影并以 `side_name=null` 标识，不增加分类字段。
  旧版关闭无前缀消息的游标可从原字节位置继续使用新的默认读取策略。
- `operate-cmo` Skill 明确已配置并获准自动查证或交战的活动 Patrol 对责任区内接触目标拥有查证、
  目标选择和武器运用控制权。Agent
  应通过任务区、条令/WRA、EMCON 和兵力配置指挥巡逻任务，而不是把单机攻击当作常规催促手段；
  Strike 任务目标表仍属于正常任务级控制。

### Changed

- 项目版本升级到 `0.7.2`。

### Testing

- 验证任务输入与回读 Schema 中的 flight 数量、单个单位数量、`use_flight_size` 联动算例和 CMO
  原生 `All` 回读值；验证无前缀消息默认读取、显式关闭及旧游标兼容。
- 两个无开发上下文的 Agent 分别完成任务数量换算与 Patrol/日志边界前向验证。
- `2622` 项非实机测试和 `20` 项发行测试通过；Ruff、Pyright、协议清单/语料及 Skill 校验通过。

## [0.7.1] - 2026-08-08 (Preview)

这一版为无计分想定补充了 CMO 原生战损与武器消耗表，并把它纳入推演结束后的复盘流程；README
同时加入新的项目封面。

### Added

- 新增 `cmo_side_losses_get`：直接读取 CMO `Side.losses` 与 `Side.expenditures` 的累计表，
  统一官方文档与实际 wrapper 中不一致的 `number`/`count` 字段，并标记自定义损失。
  该结果不依赖想定得分，也不包含损失时间、原因、攻击方或武器归因。
- README 使用 CMO Steam 素材加入 `AGENT BRIDGE` 项目封面，并保留开头醒目的 Windows-only
  平台说明。

### Changed

- `operate-cmo` Skill 将战损表明确为 CMO 对普通玩家可见的累计报告。在 `LIVE_PLAYER` 中，Agent
  应在想定结束、用户结束推演或判断推演已经完成时读取己方及相关参战方的战损和消耗，并结合任务
  目标、兵力保存、时序、保障和武器效率反思部署与执行；持续交战中仍使用接触目标 BDA 与消息
  日志，不把累计表当作实时战果捷径。
- 无计分想定不再需要虚构替代分数；复盘分别报告目标达成、双方损失、武器消耗和剩余作战能力。
- 项目版本升级到 `0.7.1`。

### Testing

- 在 CMO Build 1868 实机想定中读取敌对 USAF 的原生累计表，正确返回 15 架 F-16V 损失以及
  AIM-120C-7、干扰弹消耗；结果与游戏内玩家战损报告一致。
- 覆盖空表、官方 `number`/实际 `count` 字段、自定义损失、属性读取失败、枚举失败、非法计数和
  响应预算上限，并验证 MCP、协议 manifest/corpus、Skill 与发行元数据。
- 非实机测试 2618 项、Release 测试 20 项通过；Pyright、Ruff、插件与 Skill 校验和本地六项
  发行产物构建通过。

## [0.7.0] - 2026-07-29 (Preview)

这一版把公开 MCP/CLI 输入合同改为严格、可枚举的模型，并把任务、事件与时间释放路径中能够在
写入前确定的失败统一移到 mutation barrier 之前，减少大型想定和多步骤规划中的误操作与隔离。

### Fixed

- MCP/CLI 输入 schema 现在对任务油门与编组、单位油门、单位创建类型、Contact/Mission
  过滤器、Strike Stance、Doctrine 更新、WRA 四元组、时间倍率以及想定作者侧的
  awareness/proficiency 暴露精确官方枚举。有限整数拒绝布尔值、浮点数和数字字符串；
  未列出的别名（例如 `Military`、`Creep`）会在写入持久队列前被拒绝，不再先修改 CMO、再因
  规范化回读不同而触发隔离。其余 MCP 标量也改为严格解析：布尔值不再接受 `0/1` 或字符串，
  数值不再接受布尔值、数字字符串与 `NaN`/无穷值。
- 事件编辑的 14 种 Trigger、3 种 Condition 和 6 种 Action 现在按类别限制，并为每种
  `component_type` 暴露封闭的参数对象；拼错字段、跨类型字段、缺少新增组件的必需字段、非法嵌套
  过滤器和有限枚举会在排队前失败。带参数的 update 必须提供类型断言；bridge 会在 mutation
  barrier 前读取现有组件并核对实际类型，但不会把 `type` 写回 CMO。
- `mission.create`、`mission.update`、任务加油规划、航班计划生成、目标添加、货运更新和任务删除
  将可确定的 side、mission class、reference point、target 与字段适用性检查移到 mutation barrier
  之前；`mission.update` 的 Flight/Group、Transit/Station/Attack、Loop、OPA/WWR 和 ActiveEMCON
  也按官方任务类型表预检。写后失败或无法核验仍保持不确定结果，不会伪装成“尚未开始”。
- `cmo_simulation_pulse` 遇到已有未决隔离屏障时会在释放时间前失败；运行中出现屏障时会立即返回
  结构化错误并尝试复停、恢复原倍率，不再耗尽剩余 timeout。返回值会分别报告复停与倍率恢复是否
  核验成功；只有全部指定请求 `completed` 才算成功。FIFO 队首进入 armed 状态后会在真正释放
  时间前再次读取全部请求，`rejected`、`cancelled` 或已解决/未解决的 `quarantined` 均不会推进
  想定；`handshake=true` 也不能绕过终态失败。
- 任务删除后的回读 API 若失败会报告无法核验，并保留写后不确定语义，不再把核验故障误报为删除成功。
- 事件组件 update/remove 会在 claim 前拒绝 bridge 托管对象；确定性拒绝保留
  `mutation_not_started` 证据，不再先进入不确定恢复路径。
- 货运任务更新会按 `assignedCargo` 的对象标识或挂载数量核对前后差异。wrapper 返回 `nil`、
  truthy no-op 或不符合请求数量的回读不再被报告为成功。

### Changed

- WRA 的大型 `target_type` 表继续按 CMO Build/数据库动态处理；Agent 应优先使用 contact GUID，
  或复用 `cmo_doctrine_wra_get` 返回的精确类型。任务高度/深度表达式、手动速度/高度、事件日期/
  间隔文本以及数据库标识符等确实依赖单位、预设、本地化或运行时数据的字段保持开放，并在
  schema/Skill 中说明原因；开放不代表可以猜别名。
- 项目版本升级到 `0.7.0`。

### Testing

- 在 CMO Build 1868 的 `J-36 vs F-35` 想定中，由 0.7.0 源码 runtime 创建覆盖 USAF 机场的
  `SMOKE-v0.7.0-CAP`，设置 `FlightSize=4`、`Cruise/Loiter/Full` 官方油门枚举并分配 4 架
  J-36；任务与单位回读一致，最终队列为空且没有未决隔离。
- 非实机测试 2611 项、Release 测试 20 项通过；Pyright、Ruff、manifest/corpus 和发布元数据
  校验通过。

## [0.6.2] - 2026-07-26 (Preview)

这一版修复任务级 EMCON/Doctrine 的 selector 与目标投影，收紧时间释放前的 lineage
校验，并清理数条会把“尚未开始”或合法自变更误判为隔离的 mutation 路径。

### Fixed

- 任务级 `emcon.set` 在写入前解析并保留任务所属阵营，随后使用完整的
  `side + mission` selector 读取本地与实际 Doctrine。无法定位任务时会在 mutation
  barrier 前确定性拒绝，不再把一次尚未开始的写入变成隔离事件。
- `doctrine.get` / `doctrine.set` 现在按作用域返回目标 GUID；任务级结果不再错误地返回
  side GUID，单位级与阵营级结果也有对应回归覆盖。
- `special_action.execute` 在执行前完成对象与阵营核验并保存响应快照。Special Action
  脚本在执行中合法地重命名或删除自身时，不会再因为执行后的二次读取失败而触发隔离。
- `mission.target.remove` 在 mutation barrier 前确认目标确实属于打击任务，并解析
  contact GUID 与实际单位 GUID 的规范映射；未分配目标会作为“写入尚未开始”拒绝。
- 事件组件的 `mode="list"` 虽复用 `ScenEdit_SetTrigger/Condition/Action`，实际只读；
  其读取失败现在发生在 mutation barrier 前，不会误触发隔离。
- 多个 MCP 任务在插件升级期间短暂并存时，旧 worker 会跳过不属于自身 runtime
  snapshot 的队首，不再认领并拒绝新版本提交的 mutation。
- `cmo_simulation_pulse` 会在释放仿真前校验 `accept_lineage_id` 的规范 UUIDv4 格式、
  当前绑定与连续进程身份；传入当前 lineage 或不存在的会话时不会再先推进 1x 时间。

### Testing

- 在 CMO Build 1868 的 `J-36 vs F-35` 想定中，将 USAF `CAP` 任务雷达 EMCON 从
  `Active` 临时改为 `Passive` 后恢复为 `Active`；两次 durable mutation 均完成，
  任务 GUID 与写后 Doctrine 回读一致且没有隔离。
- 非实机测试 2444 项、Release 测试 20 项通过；Pyright、Ruff、manifest/corpus、
  Skill 与插件清单校验通过。

### Changed

- 时控失败保持可恢复但不盲目核验：不会在超时后自动追加一次昂贵的 UI 状态查询。
  Skill 仅在下一步决策确实依赖最终时态时允许一次手动查询，并在
  `safety_pause_verified=true` 时直接采用已验证暂停结果。
- Skill 明确禁止仅为预先开机而对停放飞机提交 `cmo_unit_sensor_set(active=true)`；
  应先配置任务/EMCON，并在起飞后读取实际传感器状态。
- 项目版本升级到 `0.6.2`。

## [0.6.1] - 2026-07-26 (Preview)

这一版修复 CMO Build 1868 中任务油门枚举的写后回读：Lua API 返回的是 CLR `userdata`
包装器，而不是普通字符串或数字，旧版会把已经成功应用的油门设置误判为不一致。

### Fixed

- `mission.update` 现在只对九个任务油门字段启用枚举语义核验。包装器名称取自
  `ToString()`，底层数值取自 `value__`，不维护 `Cruise=2` 一类易失的硬编码映射。
- 继续直接核验 `ScenEdit_SetMission` 返回的 Mission，不增加一次
  `ScenEdit_GetMission`。普通字符串、数字和 `Name: code` 文本仍可兼容；包装器证据缺失或
  相互矛盾时保持 fail-closed，并在错误中附带实际证据。
- GUID、任务高度、距离和其他非枚举字段继续严格比较，不会因为油门兼容修复而放宽。

### Testing

- 在 CMO Build 1868 实机中把 `OP-J36-CAP` 的航空器转场油门从 `Cruise` 改为 `Full`，
  `SetMission` 返回 `Full: 3`，写入与回读均成功且没有产生隔离。
- 放宽 Windows CI 中跨 fsync、SQLite 和异步假对端的成功响应测试时限，减少与功能无关的
  慢机时序失败。

### Changed

- 项目版本升级到 `0.6.1`。

## [0.6.0] - 2026-07-25 (Preview)

这一版为手动武器分配加入名义射程预检和越界保护，降低轻量同步读取的主机进程探测开销，并修复
CMO Build 1868 下 Mission Size、响应导出锚点和 WeaponAllocation 返回值的边界问题。

### Added

- 新增 `cmo_unit_engagement_options_get`：聚合攻击方与接触目标的当前距离、武器在目标域的数据库
  名义最小/最大射程、有效目标类型和判定依据，并返回
  `within_nominal_range`、`below_nominal_minimum`、`beyond_nominal_maximum`、
  `no_domain_capability` 或 `unknown`。它是几何预检，不承诺当前火控、姿态、能量、制导、ROE
  或航迹质量已经满足实际发射条件。
- 手动武器分配默认拒绝已经确定过近、过远或不具备目标域能力的请求；需要有意进行超射程预分配时，
  调用方必须显式设置 `allow_out_of_nominal_range=true`。无法判断的结果仍交由 CMO 决定，
  不会被 bridge 猜测性拒绝。

### Performance

- 优化 CMO 进程身份检查：先按 Windows 大小写不敏感的 `Command.exe` 名称筛选，只对候选执行精确
  exe 路径、PID、创建时间与运行状态核验。安全身份检查保持不变；本机 445 个 PID 的基准由约
  603 ms/次降至约 9 ms/次，所有 Lua-backed 同步读取和 UI 时间预检均可受益。
- 在当前 Lua 会话中缓存首个可用于 `ScenEdit_ExportInst` 的有效 side/unit 响应锚点，避免每个响应
  重新枚举全军。若导出抛错或返回 0，则失效缓存、重新发现锚点并只重试一次。

### Fixed

- CMO Build 1868 会把 mission 公共详情中的 `FlightSize`/`GroupSize` 渲染为 Size 类型名；现在从
  Mission wrapper 的底层 Size `value` 读取精确整数。`ScenEdit_SetMission` 后直接核验其返回的
  Mission，不再额外调用一次 `ScenEdit_GetMission`；缺失或不一致仍会确定性失败。
- 当 `ScenEdit_WeaponAllocation` 调用成功但返回 `nil` 时，将结果规范化为
  `allocations: []`；只有 API 调用本身抛错时才报告失败。

### Changed

- 项目版本升级到 `0.6.0`。

## [0.5.0] - 2026-07-19 (Preview)

这一版重做了大型想定的单位读取路径，也收紧了暂停、超时和失联目标附近的状态边界。

### Added

- 新增 `cmo_unit_catalog`、`cmo_unit_overview` 和
  `cmo_unit_operational_status_batch`：先建立轻量 GUID/名称/类型目录，再读取 CMO 原生概览，最后只对
  与当前决策有关的单位获取窄结构化状态。旧 `cmo_unit_list` 保留兼容，但不再作为大型想定评估的
  默认入口。
- catalog 与 overview 游标绑定想定 lineage 和查询条件；overview 同时受页数和响应字节预算约束，
  避免把全军原生文本一次性塞入 MCP 上下文。
- 新增两阶段 CLI 维护命令 `abandon-obsolete-quarantine`：当旧 bridge release 的原想定已经永久废弃、
  无法再按原 lineage 完成普通隔离裁决时，可将精确绑定的历史请求登记为 `not_applied`。该流程不接触
  CMO、不重放原操作，并保留数据库审计记录；当前 release 的普通隔离处理仍使用
  `resolve-quarantine`。

### Fixed

- Lua-backed 同步调用在同一主机时间协调门内完成最终暂停检查和文件交换，减少多个 MCP 客户端在
  检查后、发布前发生暂停切换的竞态；CLI quarantine 处理也复用相同门禁。
- 响应重投继续保留恢复机会，但两次等待共享一次总超时预算，不再把一次 30 秒超时拖成约 60 秒。
- 手动攻击在接触已失联时于 mutation barrier 前确定性拒绝，并携带“未开始执行”证据，不再把一个
  没有调用 `ScenEdit_AttackContact` 的请求留在未知结果隔离中。

### Changed

- `rate_code=4/5` 明确为由机器性能决定的一秒/五秒粗粒度模式；CMO 可能显示 30x/150x 标签，但它们
  不是固定倍率，Agent 必须以实际想定时间设置检查点。
- `operate-cmo` 改为顺序执行 Lua 读取；任何状态读取卡住或超时后先检查主机时间状态，再选择已有
  快照、受控 1x 刷新或轮询修复，禁止并发堆叠和盲重试。
- Skill 明确停场飞机通常保持机载传感器关闭，应按任务与 EMCON 规划，并在起飞后验证激活和读回，
  除非想定明确设计了不同的停场行为。
- 项目版本升级到 `0.5.0`。

## [0.4.0] - 2026-07-19 (Preview)

这一版新增不依赖 Lua 轮询的 CMO 原生消息日志读取，并把剧本消息纳入推演态势评估与暂停诊断。

### Added

- 新增 host-only `cmo_message_log_status` 与 `cmo_message_log_read`，直接读取 CMO 自己的时间戳消息
  日志；不经过 Lua、不修改日志路径，想定暂停时也可使用。
- 消息读取使用与 CMO 进程、想定 lineage、日志文件和阵营过滤绑定的前向游标；默认从当前文件尾
  开始，显式 `start="recent"` 恢复时会标记可能混入同一进程内旧想定历史。
- `operate-cmo` Skill 将己方原生消息纳入态势评估、交战循环和暂停/超时诊断，同时要求
  `LIVE_PLAYER` 保持己方过滤并把日志内容仅视作想定内信息。

### Fixed

- 进程检查遇到与 `Command.exe` 明显无关、但当前用户无权解析其路径的进程时不再阻断 CMO 精确
  匹配；同名候选仍保持 fail-closed 检查。
- 原生日志文件尾需经过短暂稳定性复采样后才提交最后一条记录，避免长 HTML 消息内部空行被误判为
  写入结束；未完成记录不会推进游标。
- 日志文件名早于进程启动的容差收紧到不足一秒的时间戳取整范围，避免 CMO 快速重启时误绑定上一
  进程留下的日志。

### Changed

- 项目版本升级到 `0.4.0`。

## [0.3.2] - 2026-07-18 (Preview)

这一版修复了隔离错误破坏队列查询的问题，补齐 CMO Build 1868 下任务目标与编队规模的写后读回兼容，
并统一 MCP 与 CLI 在暂停想定中的同步调用行为。

### Changed

- pulse 预检只查询非终态请求，历史终态记录不再参与待执行请求集合的构造。
- mutation 提交在存在尚未解决的隔离屏障时直接拒绝，避免继续堆积无法执行的后续命令。
- 队列状态区分历史隔离记录、已解决隔离与当前执行屏障；`operate-cmo` Skill 在工具错误、缺失回执或隔离状态下改为 fail-closed，不再继续批量提交。
- `cmo-bridge invoke` 复用 MCP 的主机 UI 时间门禁；已验证暂停时在发布任何 Lua 请求前返回
  `SCENARIO_NOT_ADVANCING`，不再等待或重试轮询。
- `operate-cmo` 明确要求列表完整性只能由 `next_cursor=null` 判断；`cmo_unit_list` 的短页或空页仍须继续跟随非空游标。
- 项目版本升级到 `0.3.2`。

### Fixed

- 修复持久化 `QueueError` 从 JSON 读回时无法恢复 `ErrorCode` 枚举的问题，并统一队列各读取路径的错误解码。
- 修复打击任务目标在 contact GUID 与 CMO 返回的规范目标 GUID 不同时被误判为失败的问题。
- 扩展 mission `FlightSize` 读回规范化，兼容 CMO wrapper 返回的数值、名称与嵌套字段形式。
- 将 UI 时间 helper 的默认单次验证窗口从 5 秒提高到 15 秒，避免大型想定或较慢 WPF 响应在状态已经切换后被误判为超时。

### Compatibility

- 已在 CMO Build 1868 实机验证：暂停状态下连续入队 6 架 J-11 的任务分配，FIFO 全部完成，
  pulse 自动恢复暂停，最终任务成员读回与六条请求返回的 unit GUID 一致，且没有新增拒绝或隔离。

## [0.3.1] - 2026-07-18 (Preview)

这一版修复了暂停想定中的同步读取等待、大型兵力列表超时，以及时间控制后前台窗口恢复不可靠的问题。

### Changed

- `unit.list` 改为有界候选扫描与按页水合，不再在返回第一页之前读取阵营中的全部单位；`page_size`
  是返回上限，调用方必须继续跟随所有非空 `next_cursor`，包括当前页较短或为空的情况。
- `operate-cmo` 在每批 Lua 同步读取前检查主机侧时间状态；暂停状态、用户交互、长时间分析或失败调用后
  不再盲目重试，而是显式建立受控的 1× 读取窗口并在清理阶段恢复暂停。
- 项目版本升级到 `0.3.1`。

### Fixed

- CMO 已暂停时，所有 Lua-backed 同步操作会在发布请求前返回 `SCENARIO_NOT_ADVANCING`，不会写入
  inbox 或触发传输层重试；想定介绍读取的两次专用身份核验也遵循同一门禁。
- UI 时间控制现在核验实际前台窗口，并在 Windows 拒绝直接恢复时使用受控线程输入附加作为后备；
  若用户已主动切换到第三个应用则不会抢夺焦点。

### Compatibility

- 已在 CMO Build 1868 实机验证：暂停读取快速失败、425 个我方单位的有界分页，以及 CMO 临时前置后
  返回原窗口。

## [0.3.0] - 2026-07-18 (Preview)

这一版让 Agent 能直接读取和控制 CMO 的暂停、运行与时间倍率，并在暂停期间安全地执行已经排队的作战部署。

### Added

- 新增 `cmo_time_get_state` 和 `cmo_time_set`，通过 Windows UI Automation 读取及控制暂停、运行和六档时间倍率。
- 新增 `cmo_simulation_pulse`：在 CMO 已暂停时短暂以 1× 释放时间，等待队列中全部非终态请求或握手完成，然后自动复停并恢复原倍率。
- UI helper 随 Python wheel 一同发行；它使用 CMO 的语义控件，不发送全局键鼠或坐标输入，并尽力恢复操作前的前台窗口。

### Changed

- `operate-cmo` 默认保持当前时间倍率；普通指令不例行暂停或降到 1×，只有复杂全局规划、阶段转换、多项依赖部署或临界不可逆窗口才暂停。
- 暂停期间的部署流程统一为“持久化排队 → 1× pulse → 核验复停与结果 → 按计划恢复时间”。
- 项目版本升级到 `0.3.0`。

### Fixed

- 时间控件切换后会重新发现 WPF 控件，兼容暂停态 `PlayButton` 与运行态 `PauseButton` 的替换，避免复用失效控件或重复切换。
- `play-1x` 结果不确定、超时或取消时会尝试安全复停；无法确认复停时返回明确的高严重度错误。

### Compatibility

- 已在 CMO Build 1868 实机验证暂停握手 pulse、自动复停、倍率恢复和前台窗口恢复；其他 build 仍需单独验证。

## [0.2.1] - 2026-07-18 (Preview)

这一版让 Agent 在首次部署前读取保存的想定介绍和当前玩家方简报，先确认战役目标与已知态势，
再进行作战规划。

### Added

- 新增 `cmo_scenario_context_get`：读取保存的想定介绍、当前玩家方 briefing 及五档胜负分数阈值；
  工具不会接受任意阵营参数，也不会解密其他阵营的简报。
- 支持解析 briefing 中的本地 `[LOADDOC]` 文档，并同时给 Agent 返回便于规划的纯文本。

### Changed

- `cmo_scenario_get` 增加想定文件位置投影，供宿主侧读取当前保存的 `.scen` 或 `.save`。
- `operate-cmo` 现在要求 Agent 在首次部署前读取想定介绍和当前方简报，提取任务、终态、时限、
  ROE、硬约束、已知态势与胜负标准；拿不到时不得自行臆造战役目标。
- 项目版本升级到 `0.2.1`。

## [0.2.0] - 2026-07-18 (Preview)

这一版把普通 CMO 写操作改为本地持久异步队列。Agent 可以在 CMO 暂停时先提交命令，待想定
时间恢复后按顺序执行；MCP 重启也不会丢失已进入执行阶段的请求。

### Added

- 新增基于 SQLite 的 durable FIFO mutation queue，并加入 `cmo_request_get`、
  `cmo_request_wait`、`cmo_request_list`、`cmo_request_cancel` 和 `cmo_queue_status`；MCP surface
  增至 75 个有类型工具。
- 写请求保存当前 CMO process、runtime 和 scenario binding。重启后会核对 ledger、inbox 与结果并
  恢复；binding 不匹配时拒绝或隔离旧请求，不会跨进程或跨想定执行。
- `prepare` 在改写 Lua runtime 前会拒绝非空的 queued/active 工作或尚未收敛的 pending journal，
  避免升级覆盖正在执行的请求。

### Changed

- 普通 mutation 工具现在立即返回 `QueuedOperationReceipt`。调用方必须用回执中的 `request_id`
  查询或等待最终 CMO 结果；依赖创建结果 GUID 的下一步必须等前一步完成后再提交。
- CMO 暂停或轮询暂时停止时，active mutation 不再按旧的调用超时撤回，而是无限保持 pending，
  时间恢复后继续。关闭 MCP/client 只会让 worker 脱离，不会取消已经 active 的请求。
- `cmo_request_wait` 的 `timeout_seconds` 只限制本次等待，不改变请求状态。只有仍为 `queued` 的请求
  可以取消；已经 `active` 的请求不能承诺中止。
- 纯 CLI `submit` 只持久化 mutation；`request-wait` 在前台启动 worker 并在完成或本次等待超时后
  停止。正常 MCP server 仍持续托管 worker。
- 读取、bridge status、host prepare 和破坏性删除的 preview/confirm 仍保持同步契约；同步读取在
  CMO 暂停或轮询停止时仍可能按原有超时返回。
- 项目版本升级到 `0.2.0`。

## [0.1.4] - 2026-07-17 (Preview)

这一版补齐当前玩家阵营识别，并明确暂停期间请求等待、恢复轮询后继续执行的工作流。

### Added

- `cmo_scenario_get` 新增必填但可为空的 `player_side_guid`，直接投影官方
  `VP_GetScenario().PlayerSide`；Lua 往返、MCP 输出 schema 和严格响应模型同步覆盖。

### Changed

- `operate-cmo` 在每个新想定的首次 `LIVE_PLAYER` 周期中，必须将 `player_side_guid` 与完整
  `cmo_side_list` 匹配并报告指挥方名称与 GUID；无法唯一匹配时禁止猜测阵营或执行写操作。
- 文档明确暂停期间已排队的请求会在有界等待窗口内继续等待，轮询恢复后正常完成；Skill
  同时说明应保持 1x 直到工具返回，或按需重复 `Alt+1` 的 15 秒单步。
- 项目版本升级到 `0.1.4`。

### Fixed

- 状态握手超时现在明确列出“想定暂停”和“轮询事件未激活或未加载”两类可能原因及恢复步骤，
  不再把其中任一原因当作已确认事实。

## [0.1.3] - 2026-07-17 (Preview)

这一版把插件市场的默认安装入口切换到 `stable` 发布通道，并为 Codex 插件和 `operate-cmo` Skill 加上 CMO 图标。

### Added

- Codex 插件与 `operate-cmo` Skill 现在使用游戏安装目录中的 CMO 图标；发布包内同时附带来源与权利说明。

### Changed

- Codex 和 Claude Code 的 marketplace 安装命令改为跟踪 `stable`，无需在每次升级时重新注册新的版本标签。
- Release 工作流只在 wheel、插件包和校验文件全部发布成功后推进 `stable` 分支；既有版本标签仍保持不可变。
- 项目版本升级到 `0.1.3`。

## [0.1.2] - 2026-07-17 (Preview)

本次预览版补齐 MCP 首次启动与版本升级后的自恢复流程；即使 CMO 侧 runtime 尚未部署，Agent
也能先加载工具并在当前任务内完成准备。

### Added

- 新增 host-only `cmo_bridge_diagnose` 与 `cmo_bridge_prepare`，MCP surface 增至 70 个有类型工具。
- `cmo_bridge_prepare` 成功后会在同一 stdio 进程和同一 MCP 会话中启用普通 CMO 工具，无需再次
  注册工具或重启 Agent。

### Changed

- `cmo-bridge serve` 改为延迟构建严格 CMO runtime；无配置、runtime 缺失或版本不匹配时不再在
  MCP initialize 之前退出。
- `operate-cmo` 优先使用 MCP 内诊断与准备工具；只有工具本身缺失时才进入 `uvx`/客户端启动排障。

### Fixed

- `operate-cmo` 现在区分 MCP 启动失败、host runtime 未准备与 CMO 轮询超时，并在各层给出可执行
  的下一步和轮询事件挂载说明。
- Codex plugin 改用标准根目录 `.mcp.json`，并将首次 `uvx` 冷启动超时提高到 60 秒；Claude Code
  继续使用不含 Codex 专属超时字段的独立配置。

## [0.1.1] - 2026-07-17 (Preview)

本次预览版集中完善跨框架发行与安装体验，不改变 CMO bridge 的工具协议。

### Added

- 提供面向 Codex Desktop 的本地安装脚本，并将其作为独立 GitHub Release 资产发布。

### Fixed

- 为 Codex 和 Claude Code 分别提供符合各自格式的 MCP 配置；Codex 使用直接 server map，
  Claude Code 继续使用带 `mcpServers` 的配置。
- 修正 Codex marketplace 的说明，不再暗示尚未注册的自建 marketplace 会自动出现在插件目录中。

### Changed

- 明确 Codex/Claude plugin 同时包含 MCP 启动配置和完整 `operate-cmo` skill；仅安装 wheel 或注册
  MCP 的其他框架仍需单独安装 skill。
- 重写快速开始与安装说明，并在 README 开头醒目标明当前仅支持 Windows。

## [0.1.0] - 2026-07-17 (Preview)

首个公开预览版，以 GitHub Pre-release 发布。该版本用于早期实机验证和兼容性反馈，不承诺稳定版
兼容性；使用写操作前应保存想定副本。

### Added

- 本地 `stdio` MCP server，共 68 个有类型的 `cmo_*` tools。
- 基于 CMO Lua 与本机文件交换的双向 bridge；主机状态使用本地 SQLite 管理。
- 想定、阵营、单位、接触、任务、条令、WRA、EMCON、传感器、武器、库存和计分读取。
- 任务创建/更新、任务区、相对参考点、单位分配、飞行计划、TOT/起飞时刻和任务级空中加油规划。
- 发射、返航、加油、攻击、航路、传感器、载荷、货运与时间倍率控制。
- 想定作者工具：天气、时间线、阵营、姿态、事件组件、Special Action、计分、单位与任务管理。
- LuaScript event component 与 Special Action authoring 可承载 Lua；经激活或执行后具有本机 CMO
  进程内代码执行能力，仅限可信 `SCENARIO_AUTHOR`/`UMPIRE` 工作流。
- 破坏性单位/任务删除的 preview-and-confirm 流程，以及不确定写入的 host quarantine 处理。
- 适用于高速时间倍率下文件更新的响应一致性与竞态处理。
- `operate-cmo` skill，明确 `LIVE_PLAYER`、`SCENARIO_AUTHOR`、`UMPIRE` 的信息与权限边界，并提供
  海空作战规划、推演和想定制作流程。
- `uv` 隔离安装、Release wheel、CLI、Codex/Claude marketplace 以及 Codex、Claude Code、
  OpenCode、Cursor、Qoder 和通用 MCP 配置文档。

### Known limitations

- 支持主机侧暂停、运行和倍率控制，但不提供零时间或固定仿真时长的确定性单步推进。
- 不提供单调用的通用 `lua.eval`/`lua.call`；想定作者的 Lua-bearing event/Special Action 仍可组合
  执行任意 CMO Lua，必须逐行审查、保存副本、默认 inactive、读回核对后再启用。
- 自动多任务分配队列、生成后航路点编辑、operation planner 全字段和完整 zone object 编辑尚未覆盖。
- 已验证 CMO Build 1868；其他 build 需要重新进行兼容性验证。

[0.12.0]: https://github.com/Nuclear2/cmo-agent-bridge/releases/tag/v0.12.0
[0.11.1]: https://github.com/Nuclear2/cmo-agent-bridge/releases/tag/v0.11.1
[0.11.0]: https://github.com/Nuclear2/cmo-agent-bridge/releases/tag/v0.11.0
[0.10.1]: https://github.com/Nuclear2/cmo-agent-bridge/releases/tag/v0.10.1
[0.10.0]: https://github.com/Nuclear2/cmo-agent-bridge/releases/tag/v0.10.0
[0.9.0]: https://github.com/Nuclear2/cmo-agent-bridge/releases/tag/v0.9.0
[0.8.0]: https://github.com/Nuclear2/cmo-agent-bridge/releases/tag/v0.8.0
[0.7.3]: https://github.com/Nuclear2/cmo-agent-bridge/releases/tag/v0.7.3
[0.7.2]: https://github.com/Nuclear2/cmo-agent-bridge/releases/tag/v0.7.2
[0.7.1]: https://github.com/Nuclear2/cmo-agent-bridge/releases/tag/v0.7.1
[0.7.0]: https://github.com/Nuclear2/cmo-agent-bridge/releases/tag/v0.7.0
[0.6.2]: https://github.com/Nuclear2/cmo-agent-bridge/releases/tag/v0.6.2
[0.6.1]: https://github.com/Nuclear2/cmo-agent-bridge/releases/tag/v0.6.1
[0.6.0]: https://github.com/Nuclear2/cmo-agent-bridge/releases/tag/v0.6.0
[0.5.0]: https://github.com/Nuclear2/cmo-agent-bridge/releases/tag/v0.5.0
[0.4.0]: https://github.com/Nuclear2/cmo-agent-bridge/releases/tag/v0.4.0
[0.3.2]: https://github.com/Nuclear2/cmo-agent-bridge/releases/tag/v0.3.2
[0.3.1]: https://github.com/Nuclear2/cmo-agent-bridge/releases/tag/v0.3.1
[0.3.0]: https://github.com/Nuclear2/cmo-agent-bridge/releases/tag/v0.3.0
[0.2.1]: https://github.com/Nuclear2/cmo-agent-bridge/releases/tag/v0.2.1
[0.2.0]: https://github.com/Nuclear2/cmo-agent-bridge/releases/tag/v0.2.0
[0.1.4]: https://github.com/Nuclear2/cmo-agent-bridge/releases/tag/v0.1.4
[0.1.3]: https://github.com/Nuclear2/cmo-agent-bridge/releases/tag/v0.1.3
[0.1.2]: https://github.com/Nuclear2/cmo-agent-bridge/releases/tag/v0.1.2
[0.1.1]: https://github.com/Nuclear2/cmo-agent-bridge/releases/tag/v0.1.1
[0.1.0]: https://github.com/Nuclear2/cmo-agent-bridge/releases/tag/v0.1.0
