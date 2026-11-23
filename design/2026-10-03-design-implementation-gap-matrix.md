# Loop 设计与实现差距矩阵（2026-10-20 当前状态；详细矩阵为历史快照）

> 注：T1288、T1324/T1325、T1326 均为历史记录；本页首段 T1396 校准与 BEACON 当前状态优先。

> **最新校准（T1396）：** 全量串行 `3770 passed, 5 skipped`、覆盖率 `90.32%`；T1395 的真实 Claude 实跑因启动脚本漏传 `AE_HOST_ACTION_VIEW=compact`，未验证 compact 行为。T1396 用 TDD 修复 `scripts/ae-host-run`，对 Claude/Codex 子进程强制导出 compact 设置；宿主包装器测试、全量测试 3770/5、覆盖率 90.32%、`make check-gate` 34/34、恢复场景 20/20、Ruff/Mypy、元数据和规则同步均通过。新 Build `5.8.0-rc.5+sha256.d3d5ac174af46405` 已在新测试根真实启动并进入 Loop，Setup 完成、推进至 Architect；随后 Worker/宿主协议拒绝并安全停机，未完成 L3/L4。该现场保留、不续跑；本轮不计真实宿主通过。双宿主真实 L3/L4、Codex Hook 实际激活、Windows 原生运行、硬崩溃 Worker 终态证明及 Release 产品闸门仍未验收。指定的 2026-09-28 外部审计报告不存在。项目目标是 Loop，Voice Clone 仅作测试场地。

> **历史源码基线（T1288，2026-10-18）：** 全量串行 `3632 passed, 5 skipped`、覆盖率 90%；Ruff、289 个源码文件 mypy、`make check-gate`、E2E `20/20` 与基线检查通过。T1286 防止适配器覆盖既有 stdout/stderr/验收证据；T1288 修复控制 socket 绑定竞争失败时误删其他进程路径。当前 Build `5.8.0-rc.5+sha256.8763705a14014656` / content SHA `8763705a1401465668c63a92b5b16ad3cd1261b8bfa56becafb6c5fd02fd0087` 的 Codex/Claude archive smoke 与官方本地安装均通过；Codex Hook 激活仍未验证。新 Build 尚无真实 L3/L4 证据。T1284 旧 Build 的 Claude Canary 因缺同任务恢复证据未通过 L3，不能转移为新 Build 证据；旧现场保留、不续跑。双宿主 L3/L4、Windows CI、硬崩溃 owner 终态及 Release 闸门仍未闭环。恢复证据分类方案 T1077 尚待用户批准，验收规则未改。Loop 工程本身是目标，Voice Clone 仅为测试项目。

> **T1324/T1325 当前状态更正：** 当前本地基线为全量串行 `3681 passed/5 skipped`、覆盖率 90%、`make check-gate` 34/34；候选 Build `5.8.0-rc.5+sha256.7b7b0c51b7d3a1a0` 的 Claude Canary 到 `GOAL_ACHIEVED`，恢复投影一致，但未自然发生 Coordinator rejection repair，故不计完整 L3。T1325 已用 Codex 原生安装器安装同一候选，Hook 仍为 `not_verified`；桌面控制工具拒绝操作 Codex，未完成 Hook 审核和 Codex L3。下方 T1288 当前基线与较早结论均为历史记录，不得作为现状。

> **T1326 当前状态：** Codex Hook 命令已绑定预期事件名；损坏的 PreToolUse JSON 或事件名不匹配时拒绝执行，避免无事件上下文时安全跳过造成 fail-open。全量串行 `3683 passed/5 skipped`、90%，`make check-gate` 34/34、全仓 Ruff、改动模块 mypy 通过。Build `5.8.0-rc.5+sha256.5f7fee04c8185e46` 的 Codex/Claude archive smoke、安装器验收及原生安装均通过；真实 L3/L4 未运行，Codex Hook 为 `not_verified`，A008 仍未关闭。

> 下方详细分层矩阵与发现是 T1089（2026-10-13）的审计快照；它们用于保留历史分析，不代表逐项已按 T1324 重新核验。当前状态以本段和 `design/BEACON.md`、`design/IMPLEMENTATION-TRACKER.md` 为准。

> 历史矩阵按当时批准的 D78、v5.8 主 Agent 协调与恢复设计、端到端产品闭环设计、真实宿主 Runbook 和执行 Skill，对生产入口与代表性回归逐层核对。结论区分“本地代码/测试已证明”和“真实产品尚未证明”；架构抽查与自动化测试不冒充真实宿主验收。

## 结论先说

> **T1089 历史结论（非当前状态）：** T883/T884/T887/T888 和 T900–T910 已覆盖当时审计所涉的 artifact repair、协议失败分类、有限重试、canonical parser、证据保全和诊断；Claude T1086/T1089 新鲜运行均到 `LoopCompleted`，但 L3 collector 因没有唯一同 Action recovery 返回 `CANARY_RECOVERY_NOT_UNIQUE`，不能计通过。T1077 的恢复分类方案仍要求用户批准后才能修改；硬崩溃无 Stop Report 时继续安全 `WAIT_RESOURCE`，不能用 TTL 授权接管。不得恢复 legacy replay/import 或增加第二条状态链。

> **T968/T969 已收口的本地证据缺口：** `ae-host-run` 为每次 Claude 进程在启动前写入相邻逐次清单，退出后绑定连续原始字节与退出码；采集器和 L4 验收器要求每段恰有一个完整原生 `result`，并校验文件、逐段和清单摘要。缺清单、缺结果或篡改均拒绝。Claude 打包离线冒烟现用假宿主实际执行该路径；真实产品安装和双宿主 L3/L4 仍未证明。

Loop 的核心方向目前已经回到原设计：主 Agent 是唯一 Coordinator；宿主负责持续执行 Action；Python 每次只提交一个确定性 Tick；EngineState 是投影，EventStore/Reducer 是唯一事实链。未发现生产代码仍运行旧 Supervisor、Round 或第二套 checkpoint/EventStore 主链；架构回归对这些禁区有明确断言。

当前主要工程风险仍是宿主执行边界的恢复语义。T927/T928 曾把匹配 SessionEnd 报告作为 owner 证明；T1080 依据当前 v5.8 EARS #17 收紧：Hook 的 SessionEnd/StopFailure 均不能证明进程退出，只有外层等待确认进程已退出后写入的 HostProcessExit 才可证明 owner 终止；逐 Worker 终态仍独立检查。watchdog 也按活动 lease 绑定 thread 读取 EventStore，跨 thread 事件不能刷新当前 Action 的进展。T1081 补上静默异常门禁对异常元组的识别；T1082 让候选 Build 身份预检自动执行并在宿主启动前保存原始证据；T1083 校验 Action 级尝试回执与 Action 回执一致，宿主进程级重启清单保持独立。定向恢复测试 153 passed，全量 `3289 passed/1 skipped`、覆盖率 90%；R01–R20、v5.8 场景映射 `20/20`。硬崩溃导致 Stop Report 缺失时仍没有通用 owner liveness 机制，安全行为继续是 WAIT_RESOURCE；不以 TTL 授权接管。

T926 补上 Codex SessionEnd 入口；T927/T928 分开 owner 与 Worker 终止证据；T929 将 SubagentStop 接入两宿主 WorkerObservation；T930 澄清 TTL/缺少心跳/session 变化均不能单独证明 owner 终止。T931 修复状态查询丢失安全等待信息；T932 修正测试隔离缓存错误。测试 traceback 的环境回显风险已通过子进程 allowlist 收窄，测试在不继承真实宿主凭据的隔离环境运行。**T932 阶段验证快照**为 `3111 passed, 1 skipped`、覆盖率 `90%`、E2E `11/11`、Ruff/mypy/静态审计通过；`make check-gate` 只因系统 Xcode license 阻断，子门禁已直接通过。当时 Build `5.8.0-rc.5+sha256.90b830b0d3c2dab1` 双宿主同归档 smoke 通过，`product_install: not_run`；这些均为历史快照，当前验证以文首 T967 事实为准。HostRunLease 仍无 expiry/renewal/owner liveness 查询。硬崩溃恢复、双宿主 L3/L4、Voice Clone Gate 和 Recovery Canary 终态证据仍未完成。

## 分层对照

| 设计层 | 设计要求 | 当前实现与证据 | 判断 | 仍需完成 |
|---|---|---|---|---|
| 主控权与连续驱动（D1/D17/D53/D78；主设计 §5、§9） | 当前宿主主 Agent 是唯一 Coordinator；读 Action、spawn/wait/collect/finalize、单次 tick、继续到合法退出。Python 不启动主会话或 Worker。 | `skills/auto-engineering/SKILL.md` 明确同一启动内按 `CONTINUE` 驱动；`tests/test_single_runtime_architecture.py` 检查 Python 单 Tick、旧 Supervisor/轮次/Checkpoint 禁区。T931 让只读 status 复用同一所有权等待投影，保留原因、安全提示、必需证明与禁止 spawn；跨 session 的公开 CLI L2 回归通过。 | 代码结构与设计方向一致；这只能证明静态边界和自动化回归，不证明真实宿主会持续执行。 | 在同一候选 Build 的 Codex、Claude 原生会话证明从单命令连续到终态；当前缺此证据。 |
| Action/Result 协议与执行包闭包（方案 A §1、§3；E2E 设计 §9–§11） | Worker 只收到 invocation 和 prompt；Coordinator 只消费 compact 执行包；机器身份、路径、receipt、因果和校验由 Core/Host 生成；拒绝后同 Action 修 Coordinator，不重跑 Worker。 | 严格 `spawn.invocations[]`、`host_execution`、Assembler、Result Contract 和修复轨迹有单测/公开 CLI 回归；本轮 CLI、幂等、修复与 Assembler 回归 `175 passed`；T914/T915 要求代表性 L2。 | 本轮抽查未发现新缺口；自动化证据不代表每种真实宿主回包均已验证。 | 真实宿主 L3 至少完成一次 Assembler 拒绝、Core 拒绝和同 Action repair，并保留原始收据。 |
| Worker 与 Coordinator 生命周期（D11/D28/D54/D56/D67/D75–D79；主设计 §6–§7） | Worker 业务产物和宿主事实分开；generation/fencing 绑定；wait 到期不是失败；没有 owner 失活证据不得跨会话接管；Worker 未证实停止不得并发重跑。 | T1080 回归确认 SessionEnd/StopFailure 不证明 owner 进程退出；外层 HostProcessExit 必须绑定 action/build/session/generation/fence 并清理匹配 lease。每个 Worker 仍须独立终态或可复用 outcome。 | 本地恢复合同通过；硬崩溃/缺失 Stop Report 时 owner liveness 仍未实现，安全停等不是已解决的自动恢复。 | 评估有权威依据的进程存活/退出证明；无可靠证据则保持 WAIT_RESOURCE，不以固定 TTL 单独授权重跑。然后完成双宿主 L3/L4。 |
| Native subagent 终态回执（D11/D28/D54/D56；主设计 §6–§7） | 原生 Worker 停止后应有 Action/Worker/generation/fence 绑定的终态观察；Worker 终态不能代替业务 outcome，也不能代替 Coordinator 终止证据。 | T929 已把 Codex/Claude `SubagentStop` 接入开发/插件 Hook；有效 lease 下按 session/platform/native handle 唯一映射；提交边界核对原 Action ID 和派生 Worker fence，并在租约同一跨进程锁内复核与原子写。lease 已清理时要求唯一未终态 EventStore Action、canonical Worker 模板和精确 Stop Report。SQLite 读取错误 fail-closed；最新全量包含这些回归。 | 仓库自动化回归通过。SubagentStop 只证明该 Worker 终态，不证明 owner 已结束；真实宿主 Hook payload 仍未完成 L3 验收。 | 在同一候选 Build 的真实 Codex/Claude 会话验证 Hook wire payload、恢复因果和终态；任何身份不唯一、状态不可读或 owner 证据缺失仍应 WAIT_RESOURCE。 |
| Codex wait 观察（方案 A §3；主设计 §7.1；Skill Codex 适配） | 每个 Worker 有界等待；观察仅属 Host Runtime，不写 EventStore、不推进 Tick；多 Worker 按各自身份记账；记录失败不能变成无限重等。 | T917：PreToolUse 写 `wait_pending` 和 attempt；失败、超预算、身份歧义、handle 漂移和未结清 intent 均在调用前拒绝。PostToolUse 对同一 attempt 逐 Worker 更新；混合返回逐个处理；先保留完成正文，再标记 observation；记录失败时阻止再次 wait/spawn。相关回归 111 项通过。 | 本轮代码缺口已修，且未建第二套事实源。旧操作说明的重复手动记录也已改为 Codex Hook 单一记录、Claude/独立 owner 查询由命令记录。 | 仍需用真实 Codex 工具族验证当前 Hook wire shape、批量 targets 和 PostToolUse 写入失败行为；自动化 Hook 测试不等于真实宿主 L3。 |
| EventStore/Reducer 唯一事实链（D9/D57/D58/D78；方案 A §3、A005） | EventStore 是唯一事实源；EngineState 可重建；不得从 checkpoint、transcript 或第二个 event store 拼接恢复。 | `tests/test_single_runtime_architecture.py` 静态拒绝旧模型/旁路；`tests/test_event_store.py`、恢复和公开 CLI E2E 检查事件、重放、幂等与 active Action；本轮事务/恢复定向 `55 passed`。 | 在仓库自动化层有直接回归保护；本轮抽查未发现新旁路，但不是逐函数穷举。 | 用真实 L3/L4 制品证明公开入口仍只读写同一 EventStore，并由产品验收器核验因果，不手工补数据。 |
| 场景与覆盖门禁（端到端设计 §14；T914/T915/T924/T926/T935/T954/T955/T956/T957） | 场景分母明确；P0 全覆盖；总体关键场景至少 80%；L1 不得冒充 L2；行覆盖率另算；每条 L2 轨迹按适用性核验 Result、Outcome Journal、ExecutionControl、Stop Report、EventStore。 | R01–R18 已有五类产物审计；R19/R20 新增 provider timeout 恢复、双宿主同语义 Action 转换。 | 场景目录覆盖与五类运行产物核验分开报告，不把门禁通过等同 L3/L4。 | T957：补齐 context identity/usage、重复往返、provider idle timeout 退出恢复及双宿主公开 CLI 等价 Action 转换；真实宿主 usage 与终态仍须 L3/L4。 |
| Loop 工程真机闭环（D45/D48；当前 Loop 目标） | 候选 Build 在 Claude/Codex 独立安装后，从真实宿主入口驱动 Loop 到 Core `TERMINAL`；身份、Action/Worker 因果和用量有机器证据；恢复失败必须有界且不得重复 spawn。业务项目门禁不属于本仓库交付。 | `5.8.0-rc.5+sha256.7b9a12de82af2ee9` 已双宿主安装；Codex CLI 清单显示插件 enabled，Claude 实际 Marketplace Source 与 Build 身份匹配。T1086/T1089 Claude Canary 均有 `LoopCompleted`，但 collector 因 `CANARY_RECOVERY_NOT_UNIQUE` 拒绝 L3；T1089 成本 `$10.0304485`，证据已保留。 | 产品安装已证明，Hook 信任、真实 L3/L4 与 recovery 因果仍未证明；离线 smoke/LoopCompleted 单独均不足以关闭发布门禁。 | 用户在 Codex `/hooks` 审核/信任后，先验证同一 Build 的 Codex Hook wire/真实入口。Recovery 规则按 T1077：未经用户批准不改 collector/Runbook/BEACON；不重复失败 Action 或同一 Canary 提示词。Voice Clone 不作为 Loop 工程交付项。 |

### v5.8 E2E §14 正交维度核对（T956 复核中）

| 设计维度 | 当前 L2 证据 | 判断 / 下一步 |
|---|---|---|
| Worker：completed / timed_out / failed / cancelled | completed：R01/R02；timed_out 与预算耗尽：R12；failed：R13；cancelled：R18。 | T956 已核验相关 Result/Journal/ExecutionControl/EventStore；R18 明确 Journal=`worker_failed`、ExecutionControl=`WAIT_RESOURCE` 且 EventStore 未接受 Result。 |
| Coordinator：合法 / 空 / 缺字段 / 类型错误 / 旧 Action 文件 | 合法：R15；空/缺字段/类型错误：R16；旧 Action 文件：R17；同 Action 语义修复：R06。 | T956 已补 R15 成功后的新 Action 与 `CONTINUE`、R16 repair 保留 `CONTINUE`；R06 核验 Core 拒绝→同 Action 修复→唯一接受，Journal 中 Worker outcome 不变。R17 以公共 Prompt Artifact 驱动并走完 Validate/Tick。 |
| 事务边界：首次 finalize / Assembler reject / Core reject / process recovery / accepted | accepted：R15；Core reject：R06；process recovery：R05/R08/R09；Assembler/artifact repair：R04。首次 finalize 由 R15 轨迹经过。 | R01–R18 的 L2 产物适用性已逐项核对（见下表）；R06 Core reject→same-Action repair→accepted 因果闭环通过；仅在真实 SessionEnd/跨 Session 轨迹中要求 Stop Report，普通单进程轨迹标为 N/A。 |
| Codex/Claude 等价语义与终态 | 两宿主同归档离线 smoke 通过；没有真实宿主 L3/L4 终态证据。 | 不能用离线 smoke 代替两宿主同一语义 Action 的真实纵向轨迹。 |
| 资源与成本：context timeout / capacity / budget / round trips / token attribution | capacity/owner：R14；Worker timeout 与预算耗尽：R12；实际 context/token/round-trip：R15；provider stream timeout：R19；累计值不变时的新增往返：T959。 | R15 公开 CLI 验证逐 transcript context 独立写入唯一 EventStore、Action 内多轮累计、Product Receipt 身份与总量一致；T959 验证相同累计 token 快照仍把新增 Codex token_count 作为零 token、正 round-trip 的 UsageRecorded context；R19 验证 provider idle error→HostProcessExit Stop Report→同 Action resume，不重启已完成 Worker。 | 用量归因、round-trip 账本与 provider idle timeout 恢复已有本地回归证据；不代表真实 provider API 或真实宿主长跑。旧 Hook StopFailure 不构成 owner 终止证明。 | 真实 Codex/Claude context/usage 与费用轨迹仍须 L3/L4；若无可核验 owner/Worker 终止证据，继续安全等待。 |

### T956/T957：R01–R20 的 §14 五类产物适用性审计

`✓` 表示当前 L2 测试直接断言该产物；`N/A` 表示此轨迹不应产生该产物，括号中说明原因。该表核对的是仓库 L2 证据，不替代真实宿主 L3/L4。

| 场景 | Result | Outcome Journal | ExecutionControl | Stop Report | EventStore |
|---|---|---|---|---|---|
| R01 | ✓ 接受结果/部分完成 | ✓ 部分与最终接受 | ✓ 继续执行 | N/A 无会话退出 | ✓ Action 与接受因果 |
| R02 | ✓ 异步完成结果 | ✓ 接受 outcome | ✓ CONTINUE | N/A 同一 Session | ✓ 同一 Action 后续推进 |
| R03 | ✓ 协议失败 Result | ✓ protocol_failed | N/A 稳定 ErrorResponse 终止 | N/A 无进程退出 | ✓ 不接受、不推进 |
| R04 | ✓ artifact repair 后接受 | ✓ outcome 复用 | ✓ CONTINUE、不得重 spawn | N/A 同一 Session | ✓ 接受与后续 Action |
| R05 | ✓ 恢复后接受 | ✓ 原 Worker outcome 复用 | ✓ CONTINUE | ✓ process-exit bridge 写入 SessionEnd | ✓ 单 Action 因果 |
| R06 | ✓ 拒绝后修复并接受 | ✓ Worker outcomes 不变 | ✓ 同 Action repair | N/A 进程内拒绝/修复 | ✓ 唯一接受事件 |
| R07 | ✓ 重复/迟到结果 | ✓ 接受事实幂等 | ✓ 当前 Action 控制不变 | N/A 无会话退出 | ✓ 不重复推进/不被迟到结果改写 |
| R08 | ✓ 终态轨迹 | ✓ accepted journal | ✓ TERMINAL | N/A 没有 owner SessionEnd | ✓ LoopCompleted 与投影 |
| R09 | 条件适用：恢复后才处理业务 Result | 条件适用：纯等待不写业务 Journal | ✓ WAIT_RESOURCE 或合法接管 | ✓ SessionEnd 恢复路径；缺失证据路径明确等待 | ✓ 等待时 active Action 不变 |
| R10 | N/A 能力拒绝发生在 Result 前 | N/A 尚无 Worker outcome | N/A 稳定 ErrorResponse | N/A 无会话退出 | ✓ 原 Action 唯一且未接受 |
| R11 | N/A resume 在业务 Result 前拒绝 | N/A 未提交 Worker outcome | N/A 稳定恢复错误 | ✓ 错绑报告被读取且拒绝后字节不变 | ✓ snapshot/stream 不变 |
| R12 | ✓ Worker timeout failure Result | ✓ worker_failed | ✓ WAIT_RESOURCE/有界耗尽 | N/A 未证明 owner SessionEnd | ✓ 同一 Action、不提前接受 |
| R13 | ✓ 业务失败 Result | ✓ worker_failed | ✓ 失败资源等待 | N/A 同一 Session | ✓ 原 Action 保持 |
| R14 | ✓ 宿主资源失败输入 | N/A Worker 尚未启动 | ✓ WAIT_RESOURCE | N/A 无会话退出 | ✓ 原 Action 保持且不接受 |
| R15 | ✓ finalize→validate→tick | ✓ accepted | ✓ 下一 Action CONTINUE | N/A 普通成功轨迹 | ✓ ResultAccepted + ActionIssued |
| R16 | N/A 无效候选不落盘 | ✓ assembly_rejected | ✓ 原 Action repair CONTINUE | N/A 无会话退出 | ✓ 不接受、不推进 |
| R17 | ✓ 当前 Action 重绑后接受 | ✓ accepted | ✓ 完整 Validate/Tick 后继续 | N/A 同一 Session | ✓ causation/current Action 一致 |
| R18 | ✓ cancelled failure Result | ✓ worker_failed 且保留 cancelled | ✓ WAIT_RESOURCE | N/A 未发生 owner 会话终止 | ✓ 同一 Action、不接受失败 Result |
| R19 | N/A 超时期间无业务 Result | ✓ 不创建已接受 Result Journal | ✓ 同 Action CONTINUE、禁止 spawn 已完成 Worker | ✓ HostProcessExit + provider idle reason + 原 lease cleared | ✓ active Action 不变、无 ResultAccepted |
| R20 | ✓ Result causation 绑定各自 Gap Scan Action | ✓ 两宿主各接受一次且 Result id 一致 | ✓ 两宿主均推进至语义相同的下一 Action | N/A 单 Action 轨迹不退出宿主会话 | ✓ 两 EventStore 均一条 ResultAccepted、两条 ActionIssued、active 指向各自下一 Action |

## T921：Codex lease owner 身份取错（已复现、修复并完成仓库内验证）

- 设计要求：Host lease 的 `host_session_id` 必须与宿主 Hook 提供的 session identity 一致；active `CONTINUE` lease 未完成时，当前 session 的 Stop 必须被阻止。
- 复现与修复：Codex 官方运行时分别注入 ThreadId（`CODEX_THREAD_ID`）与 root SessionId（`CODEX_SESSION_ID`）；[官方 exec_env.rs](https://github.com/openai/codex/blob/main/codex-rs/core/src/exec_env.rs)。旧代码把 ThreadId 当 lease owner，而 Stop Hook 使用 payload `session_id`；两值不同时，Hook 错误放行 Stop。已先用不同 ThreadId/SessionId 的测试复现，再统一改用 `CODEX_SESSION_ID`，缺失时 fail-closed，并修正宿主隔离和验收夹具。
- EARS：While Codex 有未完成的 `CONTINUE` lease，when Host Action、Stop Hook 或 process-exit bridge 获取 owner identity，the system shall 始终使用同一 Codex root `SessionId` 并阻止当前 owner 的非终态停止；若 session identity 不可用，shall fail-closed，不得用 thread identity 冒充 session。
- 验证状态：宿主联合回归 `207 passed`；全量 `3083 passed/1 skipped`、覆盖率 `91%`；Ruff、mypy、静态审计、文档结构与关键场景门禁通过。T921 Build 的 Codex/Claude archive smoke 均通过、Build 身份一致，`product_install: not_run`。此修复不改变 D54/D56 的 Worker 重试决策。

## T922：Stop Report 清理 lease 后恢复 generation 回退（代码和全量回归已通过）

- 设计要求：同一 `thread_id + action_message_id` 的 Worker generation 必须单调递增；lease 清理不删除已持久化的代际事实。新宿主只能复用当前最高 generation 中可恢复的 artifact，否则必须升代并更换 fencing token。
- 根因：正常 Host Stop 会写 Stop Report、清除 HostRunLease。恢复绑定逻辑此前只从 lease 和 outcome artifact 推断 generation，没有把 Stop Report 中保留的 action identity/generation 纳入恢复，因此没有 artifact 时可能把旧 generation 1 再次分配为 1。
- 修复：StopReportStore 增加按 Action 身份读取最高 generation；绑定器在 lease 缺失时合并 Stop Report 与 artifact 的代际事实。只有该最高代存在有效恢复 artifact 才复用，否则单调升代。历史文件损坏/身份无效时明确报错，不静默退回低代。此修复仅解决 generation 回退，不证明旧 Worker 已终止，也不改变 D54/D56 重跑语义。
- EARS：While 同一 Action 曾写入 generation `n` 的 Stop Report 且当前 lease 已清除，when 新 session 为该 Action 建立执行身份，the Host shall 在不存在 generation `n` 的可恢复 artifact 时分配高于 `n` 的 generation；若有效 artifact 属于 `n`，shall 复用 `n` 并签发新的 fencing token；Stop Report 历史不可读或结构无效时 shall fail closed。
- 验证：新增回归先 RED（原代码返回 1，期望 2），修复后通过；宿主恢复定向 `97 passed`；全量 `3084 passed, 1 skipped`、覆盖率 `91%`；Ruff、mypy、静态检查通过。Build `5.8.0-rc.5+sha256.c7eccd6b677af4f6` 的 Codex/Claude archive smoke 均通过且身份一致；两者 `product_install: not_run`，真实 L3/L4 仍未完成。

## T923：Stop Report 内外 Action 身份必须一致（已复现并修复）

- 设计要求：恢复代际必须来自与当前 `thread_id + action_message_id` 完全绑定的 Stop Report；身份缺失或不一致时不得把其 generation 当作当前 Action 的事实。
- 复现：新回归先生成真实 Stop Report，再把内部 `continuation.action_identity.message_id` 改成另一 Action。旧实现只看外层身份并接受内部 generation，测试按预期失败（未抛错）。
- 修复：查询同 Action 报告时，强制校验内部 `action_identity` 存在，且其中 `thread_id/message_id` 与外层查询身份一致；缺失或错绑报 `HOST_STOP_REPORT_ACTION_IDENTITY_INVALID`，fail-closed。
- EARS：While Host 恢复某一 Action 的 execution generation，when 匹配该 Action 的 Stop Report 内部身份缺失或与外层 thread/action 不一致，the Host shall 拒绝恢复并返回稳定错误，不得消费报告内的 generation。
- 验证：错绑报告回归先 RED，再验证存储层拒绝身份错绑、Host Action 准备层转换为同一稳定 `ClickException`；新增公开 resume 回归确认稳定 CLI 错误且 EventStore 保留原 active Action（定向 `13 passed`）；场景目录扩为 R01–R11，门禁 `11/11`。新增测试后的新鲜全量为 `3086 passed, 1 skipped`、覆盖率 `91%`。Build `5.8.0-rc.5+sha256.22840bbd5de3e226` 的 Codex/Claude archive smoke 同身份通过；`product_install: not_run`，真实 L3/L4 未完成。

## D54 / D56：跨会话未落盘 Worker 的接管条件（T924 已修复）

这是已修复的仓库内差距；剩余是新 Build 的真实宿主验收，不是要求 Loop 给自己派任务的理由，也不得通过另建调度器处理。

| 对照点 | 设计/实现证据 | 结论 |
|---|---|---|
| D54 与 §12 EARS #5 | D54 允许在 owner context 确实丢失后，复用已落盘 outcome，并以新 generation 重跑未落盘 Worker；§12 #5 的前置条件是 `owner context 已彻底丢失`。 | 不等同于任意新 SessionId 都自动证明 Worker 已终止。 |
| D56 与 v5.8 §7.1 | 只有宿主权威证据确认 owner session/task 已终止，且逐 Worker 终态/可恢复结果已核实，才允许接管；租约过期、缺少心跳或 session id 变化本身不证明失活。证据不足必须 `WAIT_RESOURCE/WORKER_OWNERSHIP_UNCERTAIN`，禁止并发重跑。 | v5.8 §7.1/§7.5 与 EARS #5 已澄清此条件；当前无通用硬崩溃查询能力时仍安全停等，不伪称自动恢复已完成。 |
| T923 旧实现 | 旧代码在旧 lease 的 `host_session_id != session_id` 且没有可恢复 artifact 时直接将 generation 加一；旧 takeover 测试锁定了这一不足行为。 | Session rollover 不是 Worker 终止证明；fencing 只能拒绝旧代写入，不能证明 Worker 已停或消除重复外部副作用。 |
| T924 当前实现 | `host_worker_ownership.py` 逐 Worker 校验 Action、Worker、generation、fencing、native terminal status、owner 与 handle；有效 artifact 只豁免对应 Worker。 | 保留逐 Worker 证据规则；除此之外还须按 §7.1 判断原 Coordinator/宿主任务是否明确结束。 |
| T925/T927/T928/T933 owner 与 Worker 结束证据 | 匹配 active Action、原 host session、generation、fence 与租约平台的 SessionEnd Stop Report 证明 owner 会话结束；逐 Worker terminal observation 或可恢复 outcome 证明 Worker 已终止/完成。 | T927 保证 SessionEnd 不替代 Worker 终态；T928 增加两道独立接管门槛；T933 拒绝平台不匹配的 Stop Report。跨平台相同 session id 反例先 RED、修复后 owner/worker/Stop Report 定向回归 84 passed；全量 `3112 passed, 1 skipped`，覆盖率 `90%`。
| T926 Codex 入口接线 | Codex 原生 `SessionEnd` 由插件 manifest/开发 Hook 注册，经 Codex adapter 进入与 Claude/进程桥接共用的 `handle_host_session_end`；L2 真实 wire payload→Stop Report→公开 resume 回归通过。 | 两宿主归档 smoke 通过不等于真实产品安装。官方 Codex SessionEnd 同步执行、最多 3 秒、不阻止结束；会话关闭/归档或无客户端空闲 30 分钟后才触发，且不为 subagent 触发（[Codex Hooks](https://developers.openai.com/codex/hooks)）。 |
| Stop Report 的边界 | Stop Report 不证明每个 Worker 的终态；它只证明记录所绑定的宿主 owner/session 终止事实。报告中的 fence 必须等于 Action + host session + generation 的确定性摘要。 | owner 终止与 Worker 终止是两类证据，不可混用；后者仍逐 Worker 校验。 |
| 宿主公开生命周期保证 | [Claude Code 官方文档](https://code.claude.com/docs/en/sub-agents) 明确 subagents 在单一 session 内工作，并把跨 session background agents/team 分开描述；[OpenAI Multi-agent 官方指南](https://developers.openai.com/api/docs/guides/responses-multi-agent)提供 `wait_agent`、`interrupt_agent`、`list_agents` 等独立动作，但未承诺 root SessionId 变化即可证明子 Agent 已终止。 | 公开合同支持“新 session 不能复用旧 handle”；不支持“session 变化等于旧 Worker 已死亡”。这是依据公开合同边界作出的推论，不是对宿主私有实现的断言。 |

**T930/T936/T946 宿主能力复核（2026-10-04）**：[Codex `SessionEnd`](https://developers.openai.com/codex/hooks) 是同步 advisory Hook，仅主线程结束时触发；[Claude `SessionEnd`](https://code.claude.com/docs/en/hooks) 是清理/记录通知，无决策控制。最新 [Codex App Server 文档](https://learn.chatgpt.com/docs/app-server)提供 `thread/read` 的 `notLoaded/idle/systemError/active` 状态和 turn 终态，但 `notLoaded` 只表示该 App Server 没加载 thread，文档未承诺它是 owner 进程死亡证明；`turn/completed` 也不证明每个 Worker 终止。其实验性 `process/*` 只用同一 App Server 创建并持有的 `processHandle` 控制进程，没有文档化的跨重启句柄发现/接管能力。[Claude 跨会话消息文档](https://code.claude.com/docs/en/cross-session-messaging)说明 `/list-agents` 只列可联系且绑定 inbox socket 的会话，缺席可能有多种原因；`notify_when_idle` 通知把“下一次 idle 或退出”合并为一个信号，不能区分 session 是否仍能恢复。消息还可能被 hold/refuse。仓库生产运行代码没有集成 Codex App Server 或 Claude 跨会话查询。**据此推断**：这些接口可以改善活跃状态观察，但不能单独授权跨会话重跑；查询缺席、`notLoaded`、idle、socket 不可达、Hook 未到达或超时均不能当作 owner 与全部 Worker 已终止的证明。因此继续按 D56 保持 `WAIT_RESOURCE/WORKER_OWNERSHIP_UNCERTAIN`；不以缺席或 TTL 自动升代。

## T938/T941/T943：D19/D21 旧事件回放与 D78 单一路径的收口

- **权威范围**：方案 A、`design/INDEX.md` 与 D78 共同规定当前运行单一路径；旧 recovery/import/migration 与 `state_patch` replay 均不是生产入口。BEACON D19/D21 已在 T943 标记为被 D78 取代，不再把历史读取兼容误列为当前有效决策。
- **当前代码事实**：EventStore 拒绝任何携带 `state_patch` 字段的新写入（包括 `null`）；`EngineStateProjector` 遇到旧事件时返回稳定 `STATE_PATCH_FORBIDDEN`，不尝试部分还原。历史数据库与 fixture 均保留，不自动改写或删除。
- **影响**：含旧 `state_patch` 的历史 thread 不能按当前运行链续作；必须保留原数据并 fail-closed。怎样向用户说明并安全开始新的 thread，仍须在产品入口验收中确认；不能静默导入或覆盖旧事实。
- **验证**：T943 旧事件投影错误码、`null` 写入拒绝、D19/D21 superseded 结构测试与关联 CLI/架构回归 `154 passed`。历史 fixture 不被当作可重放证据。
- **实施边界**：不增加迁移/导入工具，不自动初始化覆盖旧状态；未来如需历史迁移，须先作为独立设计评估，不改变 D78 当前运行主链。

**实施结论（T927–T935 仓库内合同已验证）**：匹配 SessionEnd 不会绕过逐 Worker 终态检查；跨 Session 接管另需 owner 终止证据，无证据时 fail-closed 为 owner-specific WAIT_RESOURCE。T930 确认租约过期、缺少心跳和 session id 变化不是终止证明；T933 进一步要求 Stop Report 平台与已绑定的原宿主一致；T935 固定测试使用合成宿主身份，不再依赖当前运行的 Codex App。T935 当时的无宿主变量隔离全量为 `3112 passed, 1 skipped`、覆盖率 `91%`；恢复场景 `11/11`、代表测试 `21 passed`；Ruff/mypy/静态审计通过。没有新增 Coordinator、事实源或循环。当前测试基线以文首 T944 为准；测试通过仍不证明无 Stop Report 的硬崩溃可以自动恢复。

**T927 仍未实现的设计分支**：`HostRunLease` 没有 expiry、renewal sequence/时间或可验证 owner 身份；`HostRunLeaseStore` 只有原子 save/load/clear，常规续作不续租。突然断电且未持久化 Stop Report 时会保守等待。固定时间过期只能说明“没收到续租”，不能证明 owner 已死；模型长思考、宿主暂停、Hook 未信任/超时和 IO 延迟都会漏续租，而 fencing 只能拒绝过期 owner 的共享写入，不能撤销已经启动的 Worker 外部副作用。推荐：先把 expiry 作为 `suspect`；再要求 host-specific owner 终止证明与逐 Worker terminal/recoverable evidence，才允许升代；任何证据缺失都 WAIT_RESOURCE。必须先确认两宿主是否提供可验证的跨会话 liveness/终止查询，再定 TTL、时钟源、heartbeat 和接管合同；若没有查询能力，不能承诺硬崩溃自动接管。

**剩余验收缺口**：T952 当前工作树全量 `3122 passed/1 skipped`、精确覆盖率 `90.58%`、R01–R11 `11/11`；Build `5.8.0-rc.5+sha256.74d473e5781816ca` 的 Codex/Claude 离线 smoke 已通过，但真实 `product_install` 未执行。`make check-gate` 总入口受 Apple make/Xcode license 阻断；组成子门禁已逐项直接运行通过。Codex SessionEnd 代码链已有 L2 证明，但尚未在真实 Marketplace 安装中验证 owner/Worker 恢复及 Recovery Canary 因果链；须按 Runbook 在同一 Build 完成双宿主 L3/L4。租约 TTL/续租不是自动接管授权；硬崩溃无 Stop Report 时的可靠 owner liveness 仍未解决。

**T947 文档口径校准**：复核发现 `v5.8-Scheme-A-Convergence-Plan.md` 的 A008 仍把 `dce5…` 与 `3081 passed / 1 skipped / 1 环境失败` 写成当前状态，与 T944 的 `db7d…`、`3118 passed / 1 skipped` 冲突。现已将 A008 改为 T944 当前 Build/验证基线，并在 BEACON、索引和跟踪表登记；旧候选数字保留为历史，不作为当前验收证据。架构决策与产品未验收结论均未改变。

**T948 旧验证快照**：显式使用可用 Homebrew Git 后，串行覆盖率全量为 `3118 passed, 1 skipped`、覆盖率 `90.47%`；R01–R11 场景门禁 `11/11`（21 项）、Ruff、257 源文件 mypy、静态子门禁通过。当前验证以 T950 为准。`make check-gate` 入口仍未能运行，不能记为通过。
**T950 实现收敛**：移除 `codex_wait_observation.next_wait_attempt`。仓库内没有调用点，保留它会暴露“观察文件缺失/损坏就回到 attempt 1”的第二计数语义；当前 PreToolUse 先写 `wait_pending`，PostToolUse 只接受并完成与 Action/Worker/generation/fence/handle 匹配的预留记录。新增架构回归先 RED、移除后 GREEN；全量 `3119 passed, 1 skipped`，覆盖率 `90.52%`，R01–R11 `11/11`，Ruff、257 源文件 mypy、静态子门禁通过。T950 源码候选和离线归档验收尚待完成。

**T951 Windows 分支回归**：新增 `tests/test_lease_lock.py`，验证 `msvcrt` 分支在稳定 sidecar 文件上写入锁字节、按同一文件句柄 lock/unlock。新增测试与其他宿主恢复定向回归 `62 passed`；随后全量 `3120 passed, 1 skipped`、覆盖率 `90.57%`、R01–R11 `11/11`，Ruff/mypy/静态子门禁通过。该测试是协议级 mock，不等于 Windows 上真实多进程锁互斥。T951 Build 的同一归档 Codex/Claude 离线 smoke 均通过，`product_install: not_run`。

**T952 Windows 锁等待边界**：Python 官方文档规定 `msvcrt.LK_LOCK` 在冲突时重试 10 次后抛 `OSError`；Microsoft CRT 将 `LK_NBLCK` 的冲突标记为 `EACCES`，系统错误另有 errno。[Python `msvcrt` 文档](https://docs.python.org/3/library/msvcrt.html)、[Microsoft CRT `_locking` 文档](https://learn.microsoft.com/en-us/cpp/c-runtime-library/reference/locking?view=msvc-170)。实现改为 `LK_NBLCK` 每 100ms 重试 `EACCES`，其它错误原样失败。测试先 RED 后 GREEN，模拟 11 次冲突后成功及 `EBADF` 不重试；相关 Host/lease 回归 `56 passed`，全量 `3122 passed, 1 skipped`、90.58%、R01–R11 `11/11`，Ruff、257 文件 mypy、静态子门禁通过。该协议 mock 不是 Windows 多进程集成证据。

## 实施优先级与停止条件

1. **仓库内实现与自动化（主要合同已验证，硬崩溃分支未闭环）**：T951 当前工作树全量 `3120 passed/1 skipped`、90.57% 覆盖及 R01–R11 `11/11` 通过。剩余是硬崩溃无 Stop Report 时 owner liveness 证明能力；不能靠固定 TTL 授权并发重跑。
2. **本地完整质量配方（子门禁通过，编排入口未执行）**：Ruff、mypy、silent-except、F401、line-count、E2E 场景门禁、收集和 diff check 有新鲜通过证据；`make check-gate` 启动器因 Apple make/Xcode license 退出 69，配方未运行。不要把它说成代码质量失败，也不要声称 Makefile 总目标已通过。
3. **外部发布门禁（不能由本地测试代做）**：在独立 Marketplace 安装和真实项目环境完成双宿主 L3/L4、业务证据、usage 和 Recovery Canary。当前授权范围仅限 Loop 项目目录；实际安装、删除/重装插件、改 Voice Clone 项目或产生付费模型调用前必须另行确认范围与费用。

## 验收口径

- 架构成功：唯一 Coordinator、单 Tick、单 EventStore 事实链，且旧实现不在生产路径。
- 仓库成功：全部本地质量门禁在可运行环境通过，覆盖率 ≥90%，关键 E2E 场景 100%。
- 产品成功：双宿主同一 Build 的真实 L4 到 `TERMINAL`，无未授权人工续接，业务 Gate、恢复、usage 和证据包完整。

目前第一项有静态/自动化证据；第二项全量、覆盖率、场景与静态子门禁通过，但完整 `make check-gate` 须在 Apple make/Xcode license 就绪环境重跑；第三项真实双宿主安装、L3/L4、Recovery Canary 未完成。因此本项目目标尚未完成。
