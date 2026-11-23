# Auto-Engineering Loop 全面审计与完善计划

> 状态：执行中，唯一目标是 Auto-Engineering Loop 工程本身端到端可用。T1326 当前源码基线：全量串行 `3683 passed/5 skipped`、覆盖率 90%；`make check-gate` 34/34；全仓 Ruff、改动模块 mypy 与 shell 语法通过。T1326 修复 Codex Hook 无法识别损坏 JSON 所属事件的 fail-open：六个 Hook 配置显式传事件名，PreToolUse 损坏输入或 wire 事件错配时退出 2 拒绝。TDD RED/GREEN，Hook/安装/集成定向 152 项通过。新 Build `5.8.0-rc.5+sha256.5f7fee04c8185e46` / SHA-256 `5f7fee04c8185e4688ade27b38e751a9e220e80ad640283b22c81dbd1d9840c1` 已完成 Codex/Claude archive smoke、原生安装器验收与本机安装；产品 L3/L4 仍未运行。旧 Build 的 Claude Canary 到 `GOAL_ACHIEVED`、恢复投影一致，但无自然 Coordinator rejection repair，不计完整 L3，且不能移转为新 Build 证据。新候选 Codex Hook 桌面审核状态 `not_verified`；桌面控制工具拒绝操作 Codex，不能以 CLI 替代。双宿主 L3/L4、Windows CI、硬崩溃 owner 终态和 Release 闸门仍未闭环。指定的 `voice_clone_for_auto_Codex_Design/_scratch/reports/2026-09-28-audit.md` 当前不存在，未据此声称任何结论。Loop 自身是目标，Voice Clone 仅为测试项目。
> 日期：2026-10-19
> 权威设计：`design/BEACON.md`、`design/v5.8-Main-Agent-Coordinator-Recovery-Design.md`、`design/v5.8-Scheme-A-Convergence-Plan.md`、`design/v5.8-End-to-End-Product-Closure-Design.md`、`design/v5.8-Real-Host-Acceptance-Runbook.md`

## 目标

按现有设计把 Auto-Engineering Loop 完整推进到可用且可验证：修复实际实现差距，证明状态、恢复、宿主交接、验证及发布证据形成一条闭环；不得改变“主 Agent 是唯一 Coordinator、Python 只执行单 Tick、EngineState 是投影、EventStore/Reducer 是唯一事实源”的架构。

## 当前已知事实

- **T1285（完成，文档基线同步）**：差距矩阵与本计划顶部状态已同步到 T1284（2026-10-18）；旧分层矩阵、T1089 结论及 T1038 验证明确标为历史快照。只更新事实与证据，没有改变 T1077 恢复验收分类或放宽 L3/L4 门槛。跟踪表保持 180 行，相关文档 `git diff --check` 通过。
- **T1286（完成，宿主证据不得覆盖）**：发现 `ae-host-run` 在启动前会直接截断调用方指定的 stdout/stderr 文件，且首次 `start_attempt(index=0)` 可替换已有 attempts 清单。EARS：While Host Adapter 准备新运行，when stdout、stderr、attempts 清单、stop report 或 watchdog marker 已存在/为符号链接，the adapter shall 在启动宿主或改写既有字节前 fail-closed；新的 stdout/stderr 以 shell noclobber 独占创建，首份清单以 `open("x")` 独占创建。新增回归先以 5 项失败复现，修复后适配器与清单相关测试 `20 passed`；全量串行 `3631 passed/5 skipped`、覆盖率 90%、Ruff、单模块 mypy、shell 语法、`make check-gate`、E2E `20/20` 和差异检查通过。没有触碰或重启真实 Canary。
- **T1287（完成，候选制品验证与双宿主安装）**：Build `5.8.0-rc.5+sha256.5827fb8bbc5ffbc1` / content SHA-256 `5827fb8bbc5ffbc1835f202cf98dd653ad21d0f14b1487e1db2adede6a407f1d`，归档 SHA-256 `1cdef34c24d7a32f0005311ba56cc93548669bf983ebadd24f05d539c90af64a`。Codex 与 Claude archive smoke 均通过，Build Identity 一致；官方本地安装器均返回 `installed`。Codex Hook 激活为 `not_verified`，不声称已信任/运行。此 Build 尚无真实 L3/L4 证据，T1284 旧 Build 的 Canary 结果不得移植；未复用旧 Canary、未重复提示词真跑。
- **T1288（完成，本地实现与候选安装）**：控制 socket 的 `bind()` 因竞争失败时，清理分支原会无条件 unlink 同名路径，可能删除竞争进程的文件。新增测试先复现删除，再改为仅在本进程 bind 成功后清理。相关测试 `11 passed/4 Windows-only skipped`；全量 `3632 passed/5 skipped`、90%，`make check-gate`、Ruff、目标模块 mypy、项目元数据检查通过。新 Build `5.8.0-rc.5+sha256.8763705a14014656` / content SHA-256 `8763705a1401465668c63a92b5b16ad3cd1261b8bfa56becafb6c5fd02fd0087` 双宿主 archive smoke 和官方本地安装通过；`product_install: not_run`，真实 L3/L4 与 Windows 实机仍未验证。
- **T1289（本地实现与门禁完成；真实 Canary 未完成）**：旧 Claude Canary 在 Critic 阶段退出，Stop Report 保留 active Action 与 `CONTINUE`，但 Hook 已先清理租约；适配器原在宿主返回后才复制租约，导致续跑决策缺身份副本而 fail-closed 停止。将快照前移到每次宿主启动前，返回后仍要求状态、Action、generation、Build 与租约身份一致。Claude session auto-resume 回归先红后绿，模拟 Hook 先删租约后同 Session 成功续接；宿主相关 `83 passed`，全量 `3632 passed/5 skipped`、90%，`make check-gate` 34 passed、恢复 E2E 20/20、Ruff 与 `sh -n` 通过。新 Build `5.8.0-rc.5+sha256.0af932851fa18fb4` 双宿主 archive smoke 和官方安装通过。全新 Claude 根真实运行在 Critic 约 10 分钟无原始输出，由适配器正常中断；attempt manifest 未完成，Core 仍 `CONTINUE`，故不计 L3、不手动恢复。该症状需单独排查，新的真实验收需等待定位或明确调整依据；旧、新现场都保留。
- **T1290（完成，本地实现与门禁通过；真实 L3 仍未通过）**：真实 Claude Critic Worker 已完成，但 Coordinator 结果遗漏 `system_audit.total_audited_files`。Core 按设计拒绝并保留同一 Action；原错误只报“必须是整数”，没有宿主可修复的准确数量。`audit_file_count_mismatch()` 现在在计数缺失/非法时返回 Core 唯一范围的 `expected=N`，校验仍 fail-closed。新增回归先红后绿；Critic Handler `22 passed`、Ruff/mypy 通过；全量串行 `3633 passed/5 skipped`、90%，`make check-gate` 34 passed、恢复 E2E 20/20，项目元数据同步并检查通过。真实宿主 stdout/stderr 为空，但 EventStore/Outcome 当时已有进展；宿主在同 Action Coordinator 修复前被中断，旧根保留、不续跑、不计 L3。Build `0af932851fa18fb4` 未包含 T1290；新鲜宿主验收需待重建安装后用全新根进行。

- **历史验证快照（2026-10-06，T1038）**：新鲜串行全量 `3226 passed, 1 skipped`、覆盖率 90%；Ruff、264 个源码文件 mypy、L2 恢复场景 `20/20` 通过。T1038 为公开 CLI 已接受 Result 增加同值重放回归，相关 CLI/采集器/Core 定向测试 `122 passed`；未发现生产代码缺陷。该快照不是当前 Build 或最新验证；全量本地结果也不证明真实 Hook、双宿主 L3/L4、Recovery Canary 或无 Stop Report 时的 owner liveness。
- 本次直接维护 Loop 仓库，不由 Loop 为自身开发派发任务；这符合本计划 Phase 3 的明确范围规则和 D78 单 Coordinator 设计。
- **T936/T946 宿主能力复核**：当前官方文档确认 Codex App Server 可报告 thread runtime status/turn status，实验性 `process/*` 只控制该 server 持有的已知 handle；Claude Code 可发 SessionEnd/SubagentStop hook 并列出可联系的本机会话，但 `notLoaded` 只说明 thread 未加载，Claude idle notice 合并“下一次空闲或退出”，而可联系 session 还取决于 inbox socket。查询缺席、idle、notLoaded 或 hook 未到达都不是 owner 与全部 Worker 已终止的证明；仓库运行代码目前也没有连接这些查询接口。权威字段、限制与来源见差距矩阵 T930/T936/T946；因此 D56 不变：无终止证据就保留 active Action、`WAIT_RESOURCE`，不因 TTL 或查询缺席升代/重跑。
- **T937 历史候选制品复验**：当时从工作树构建 `.local/release-2026-10-04-t937.tar.gz`；Codex 与 Claude Code archive smoke 均通过，Build ID `5.8.0-rc.5+sha256.2f8229f89d467ac7` 与内容 SHA-256 `2f8229f89d467ac750916b1639acc70294339eb411dc87097f2b89ad59edae29` 一致。初次 smoke 被 Xcode license 阻断的系统 Git 拦下；指定已安装的 Homebrew Git 后通过，未更改系统配置。两份报告均为 `product_install: not_run`；此为历史证据，不是当前候选，也不计入真实产品安装或 L3/L4。
- **T938 旧事件恢复边界审计（历史结论，T943 已裁决）**：当时发现新 EventStore 写入拒绝 `state_patch`，但 BEACON D21 仍写有旧事件 replay 承诺，和 D78 冲突；定向 `56 passed`、Makefile 底层静态门禁及 E2E `11/11` 均未证明历史 fixture 可重放。T943 随后依 D78 将 D19/D21 标为 superseded：当前不 replay/import 旧 `state_patch`，写入和投影 fail-closed，保留历史数据，不做自动迁移。T938 当时列出的 A/B 方案及“未获裁决”状态已过期，不再是当前待决事项。

- 启动审计快照：HEAD 为 `a1ba152b`、当时工作区干净；之后 T913–T927 的项目内修改均保留，不能把该快照当作当前 Git 状态。
- 架构、单运行时、恢复投影、artifact 边界、Worker evidence 和公开 CLI Tick 回归共 `157 passed`。
- T913 启动时 `pytest --collect-only` 收集 `3071` 项；当时修复跟踪表超限后全量为 `3070 passed, 1 skipped`、覆盖率 `90.66%`（18,676/20,601 statements）。这是初始快照，不是本轮最终结果。
- 首次全量唯一失败是跟踪表达到 181 行、超过 180 行硬限制；合并 T914/T915 跟踪行后结构测试通过，随后严格覆盖率全量零失败。
- T913 初始权威测试基线曾从 `3021 passed / 1 skipped` 更新为 `3070 / 1`，README 覆盖率 `90.66%`；T917 最终全量新鲜结果另记为 `3081 passed / 1 skipped / 1 环境失败`、覆盖率 `90.60%`，仍须在许可就绪环境复验门禁。
- BEACON 与实施跟踪均把双宿主真实 L3/L4、Loop 自身黄金项目 Gate、Recovery Canary 和产品证据列为未完成；archive smoke 和本地重装不能替代这些验收。Voice Clone 仅是外部问题来源，不是开发或发布目标。
- 已有公开 CLI 测试覆盖 private artifact 修复、禁止重复 spawn、Result 幂等和同 Action 恢复；不得重复实现这些已证明行为。
- **T921 当前增量**：Codex 官方执行环境源码显示 `CODEX_THREAD_ID` 与 root `CODEX_SESSION_ID` 是不同身份；项目曾误用 thread id 生成 Host lease，而 Stop Hook 使用 payload `session_id`，不匹配会 fail-open。已先加回归并复现，再改为使用 `CODEX_SESSION_ID`、缺失则 fail-closed；同步更新 host/installer fixtures。宿主联合回归 `207 passed`，新鲜全量 `3083 passed, 1 skipped`、覆盖率 `91%`。Build `5.8.0-rc.5+sha256.aefa7c3e766309ed`（SHA-256 `aefa7c3e766309ed28567fe06f44a962dd3edcb4a96a8fc0753aa5d0ed46ab9e`）的 Codex/Claude archive smoke 均通过且身份一致；`product_install: not_run`。
- **T922 当前增量**：Stop Report 清理 lease 后，其保留的 execution generation 此前未参与恢复，导致没有 artifact 时可能将同一 Action 的 generation 回退并复用。新增 StopReportStore 最高 generation 查询与 RED→GREEN 回归；宿主恢复定向 `97 passed`，全量 `3084 passed, 1 skipped`、覆盖率 `91%`，Ruff/mypy/静态检查通过。Build `5.8.0-rc.5+sha256.c7eccd6b677af4f6` 的 Codex/Claude archive smoke 均通过且身份一致，均 `product_install: not_run`。该修复不解决也不改变 D54/D56 关于旧 Worker 未知是否终止时能否重跑的设计歧义。
- **T923 当前增量**：恢复代际时发现 Stop Report 外层 thread/action 匹配、内部 `continuation.action_identity` 却错绑另一 Action 仍会被接受。新增错绑回归先 RED，再要求内层身份存在且与外层一致，否则 `HOST_STOP_REPORT_ACTION_IDENTITY_INVALID`。随后补上公开 resume + EventStore 保持原 active Action 的 L2 回归，定向 `13 passed`；关键场景 R01–R11 `11/11`。最新全量 `3086 passed, 1 skipped`、覆盖率 `91%`。Build `5.8.0-rc.5+sha256.22840bbd5de3e226` 双宿主 archive smoke 通过且身份一致，均 `product_install: not_run`。此项不修改 D54/D56 的 Worker 终止语义。
- **T924（仓库内实现完成）**：跨 Session 的 Worker 接管不得仅凭 Session ID 变化或 Stop Report 清理 lease 就升代重跑。依据 v5.8 §7.1，公开 CLI/resume + EventStore 回归已证明：终态观察缺失或无效时不 spawn，保留原 active Action 并返回 `WAIT_RESOURCE/WORKER_OWNERSHIP_UNCERTAIN`；匹配的 Action/Worker/generation/fencing 终态证据后才可升代。多 Worker 按 Worker 分别核验，部分 artifact 不会替其他 Worker 提供终态证明。TDD 先红后绿；相关 CLI/evidence 定向 97 项通过，全量 `3090 passed/1 skipped`、覆盖率 91%，R09 为 11/11。Ruff、mypy（252 个源码文件）、静态、文档与规则门禁通过。新 Build `5.8.0-rc.5+sha256.3e13feca2bd81222` 的 Codex/Claude archive smoke 同身份通过，均 `product_install: not_run`。未增加 Core 事实源、第二循环或 Coordinator，未翻转 D54/D56。真实双宿主 L3/L4 和 Recovery Canary 尚未验证。
- **T925（仓库内实现完成）**：按 v5.8 §7.1 拆分 owner 终止与 Worker 终止证据。Action/build/session/generation/fence 全匹配且 lease 已清理的正常 `SessionEnd` 可证明旧 owner 会话结束并允许恢复未落盘 Worker；无报告、仅 Session 变化、`StopFailure`、错 Action 或身份不匹配均继续 `WAIT_RESOURCE` 且不 spawn。先新增公开 resume/fence 反例并观察 RED，再实现最小校验；全量 `3094 passed/1 skipped`、覆盖率 `91%`，R01–R11 `11/11`；Ruff/mypy/架构回归通过。Build `5.8.0-rc.5+sha256.e67c0d45b72e2bf8` 的 Codex/Claude archive smoke 同身份通过，`product_install: not_run`。未改 D54/D56、未增加 Coordinator 或事实源。**仍有独立设计缺口**：lease TTL/续租未实现，因此硬崩溃且无 Stop Report 时可能安全等待不前；作为下一项评估，不把其混同本次 SessionEnd 修复。
- **T926（仓库实现完成；产品验收仍待做）**：Codex 插件 manifest 与开发 Hook 配置注册原生 `SessionEnd`，Codex adapter 归一化 wire event；Claude Hook、Codex Hook、进程退出桥接共用 `handle_host_session_end`，不保留 Claude/Codex 双份 Stop Report 逻辑。实际 Codex `SessionEnd` wire payload → Stop Report/匹配 lease 清理 → 公开 `dev-loop --resume` 的 L2 回归通过；StopFailure/无证据仍等待且不 spawn，外层 adapter 场景不会被 Hook 抢先清 lease。验证：定向 72 passed、全量 `3095 passed/1 skipped`、覆盖率 91%、R01–R11 11/11、Ruff/mypy/静态审计/指令同步通过。新 Build `5.8.0-rc.5+sha256.0c3deadd3613b70a` 同一归档的 Codex/Claude smoke 均通过；真实产品安装、L3/L4、Recovery Canary 未运行，归档验收不能替代它们。TTL/续租仍是独立未完成项。
- **T927 历史测试排障记录（2026-10-04，现已复验）**：曾发现 Git 子进程退出 69、pytest traceback 环境回显风险及缺失的 Codex session/fence/SessionEnd 测试夹具。11 个测试模块使用 `tests/subprocess_env.py` allowlist，隔离环境下相关夹具已按协议修正；最新全量 `3111 passed, 1 skipped`、覆盖 90%。无需等待凭据轮换。原有规则不变：SessionEnd 是 owner 证据，不是逐 Worker terminal proof；真实硬崩溃且无 Stop Report 仍须 WAIT_RESOURCE。
- **T928（仓库内实现与自动化验证完成）**：跨 Session 恢复需精确匹配 owner SessionEnd/Action/build/generation/fence 证据，并分别检查每个 Worker 终态或可复用 artifact；缺证据投影 `OWNER_SESSION_OWNERSHIP_UNCERTAIN/WAIT_RESOURCE`，隐藏 spawn 并保留 active Action。正反向公开恢复回归已通过最新全量；owner liveness 无证明的硬崩溃分支仍未解决。
- **T929/T930（仓库内实现/设计合同已验证；真实宿主 L3 待做）**：两宿主 `SubagentStop` 仅在唯一 Action/Worker/generation/fence 身份下写 WorkerObservation；租约锁内复核并原子写，SQLite 读取异常 fail-closed；不写业务 outcome/EventStore，也不以 Worker 终态替代 owner 终止证明。T930 补清 v5.8 §7.1/§7.5 与 EARS #5：TTL 到期、缺少心跳、session id 变化不单独构成 owner 终止证明。Hook wire/manifest、唯一映射、歧义、错 session、lease 清理后绑定、文档契约及幂等回归包含在最新全量 `3111 passed, 1 skipped` 内；硬崩溃无 Stop Report 的 host liveness query 仍未实现。
- 本轮新鲜关键回归：L2/Host/EventStore 纵向与恢复文件 `199 passed`，公开产品闭环文件 `15 passed`，能力变化/Worker evidence/设计合同文件 `56 passed`；共 270 项互不重叠测试（分批单进程串行执行）。
- Phase 4 最初的 R01–R11 共 11 个场景绑定到 L2 公开 CLI/Host bridge 回归；T954/T955 扩展至 R01–R18、31 个节点并登记 20 项设计维度。T956 发现原门禁只证明目录测试通过，不能证明 §14 五类产物断言齐备，因此 16 个已映射维度暂不计为完整 L2 证据。80% 验收仍按场景计分，不能按测试条数或仓库总覆盖率推算；L3/L4 也不能由 L2 代替。
- T916 历史源码 Build 为 `5.8.0-rc.5+sha256.80cec71d3f64144d`，内容 SHA 为 `80cec71d3f64144d1b6ad2a75755df2378a6ecbccc284cf996727bcbfa5b0f38`；同一制品的 Codex/Claude Code archive smoke 均通过且身份一致，均报告 `product_install: not_run`。该历史制品未在真实产品内重装，也未完成真实 L3/L4；当前候选以文首 T949 记录为准。
- Claude Canary 在独立 Git 根中由真实插件入口推进至 `done/APPROVE`（tick 3），EventStore 因果序列、Architect/Developer/Critic outcome、异步 Worker wait 和验收命令已产生；仍缺预检 Gate→修复重启轨迹及同 Action recovery/repair，故不计 L3 pass。
- Codex Canary 的首个 `--init` 被 workspace-write 沙箱的 UV 缓存/网络限制挡在 Core Action 之前；该失败 turn 消耗 `217,486` input（其中 `185,856` cached）/`1,850` output tokens，不以提升权限绕过。两次 Claude 隔离误配置分别耗费约 `$1.53`、`$2.16`；成功 Canary 约 `$24.46`，Claude 侧累计约 `$28.40`（含 `$0.25` auth probe）。
- 已证实 Claude Canary 必须有自己的 Git 根，否则嵌套在插件仓库内会被识别为父项目；运行前置检查已补入真实宿主 Runbook。
- **T920 历史快照（2026-10-04）**：修复 `HostRunLeaseStore.clear_if_matches()` 与并发 `save()` 的竞态；其 Build `5.8.0-rc.5+sha256.9bf85e42ea9fea56` 不含 T921，保留为历史证据，不代表当前候选。
- **T921 历史快照（2026-10-04）**：修复 Codex thread/session identity 混用导致 Stop Hook fail-open。宿主联合回归 `207 passed`；当时全量 `3083 passed, 1 skipped`、覆盖率 `91%`，R01–R10 `10/10`；Ruff/mypy/静态审计/文档门禁通过。Build `5.8.0-rc.5+sha256.aefa7c3e766309ed` / SHA-256 `aefa7c3e766309ed28567fe06f44a962dd3edcb4a96a8fc0753aa5d0ed46ab9e` 的 Codex/Claude archive smoke 均通过且身份一致，`product_install: not_run`。
- **恢复语义当前状态（更新 2026-10-04）**：T927 移除 owner SessionEnd 豁免逐 Worker 终态的旁路；T928 增加独立 owner SessionEnd/build/action/generation/fence 证明门槛；T929 接入两宿主 SubagentStop 逐 Worker 观察；T930 澄清过期 lease 不是 owner 终止证明；T931 让 status 重用安全等待投影并显示所需证明；T932 修正测试基础设施的隔离缓存误用。以上仓库合同由最新全量回归验证。硬崩溃且没有 SessionEnd Stop Report 时仍无可靠 owner liveness/自动接管证明；新 Build 的真实双宿主 Marketplace 安装、L3/L4、Voice Clone Gate 与 Recovery Canary 终态仍缺证据。

## 方案比较与执行选择

| 方案 | 做法 | 优点 | 代价/风险 |
|---|---|---|---|
| A（推荐） | 先按设计建立差距矩阵，再逐项用公开 CLI/事件回放和宿主边界测试证伪；只修有证据的缺口，最后重建同一候选制品完成双宿主 L3/L4 | 每个修复绑定失败轨迹，保持架构单一，避免重复建设 | 需要逐层验收；真实模型/宿主资源不足时产品门禁仍不能关闭 |
| B | 直接针对历史事故全集做大规模重构，再跑整体测试和产品验收 | 可以同时整理相邻模块 | 容易重复已有修复、扩大改动面，并让失败归因更困难 |

选择 A。BEACON 决策不翻转；架构差异默认修代码，不通过放宽 Gate、Schema、attestation 或证据要求来获得通过。

## 阶段、产出与验收

### Phase 1：建立当前可信基线

- 核对工作树、HEAD、项目版本、测试收集数、测试基线元数据和 README 标记。
- 串行执行全量测试与严格覆盖率；执行 Ruff、核心与脚本 mypy、shell 语法、`make check-gate`、规则同步、打包和双宿主 archive acceptance。
- 对每个失败区分代码回归、基线漂移、环境故障和真实宿主边界；环境失败不得计作 Loop 失败。
- 产出：本计划内的带命令/退出码/摘要证据记录；任何与权威测试基线不一致处按真实新鲜结果修正元数据。

### Phase 2：按运行层次审计设计与实现

逐层核对并列出“设计条款 → 唯一生产入口 → 失败路径 → 现有测试 → 缺口/证据”：

1. Loop 驱动：宿主唯一 Coordinator、Python 单 Tick、CONTINUE/WAIT_USER/WAIT_RESOURCE/TERMINAL/HANDOFF 的边界。
2. 状态事实：EventStore/Reducer 重放、Action snapshot、thread 选择、幂等提交和跨进程恢复。
3. Worker 交接：spawn、wait/liveness、generation/fence、native/private artifact 解析、record 与 retry。
4. Result 收敛：finalize、validate、submit、同 Action repair、重复/迟到 Result、终态不可重开。
5. 退出与观察：进程错误、watchdog、lease、Stop Report、有限恢复次数与错误归属。
6. 安全和项目隔离：项目根、路径、工具权限、凭据过滤、状态目录、Git 证据和安装运行时来源。
7. 工程验收：ProjectProfile/Setup、设计权威、Architect 覆盖、Developer evidence、Critic/Verifier 与业务 Gate。

EARS：While 任一运行边界从 EventStore、Host artifact 或 Result 恢复事实，when 身份、序列、绑定或合同缺失/不一致，the system shall fail closed 并保留稳定、可操作的诊断；有效输入 shall 只提交一次并恢复同一 active Action。

#### T913 当前分层差距矩阵（源码/测试映射）

| 层次 | 唯一生产入口/事实源 | 现有失败路径与主要证据 | 本轮判断及尚缺项 |
|---|---|---|---|
| Loop 驱动 | `skills/auto-engineering/SKILL.md` + `cli/host_action_runtime.py`；宿主唯一 Coordinator，Python 单 Tick | `host/continuation_driver.py`；`test_single_runtime_architecture.py`、`test_continuation_driver.py`、`test_host_process_exit.py` | 代码和自动化合同一致；真实双宿主连续运行仍未验收 |
| 状态事实 | `loop/event_store.py` + `loop/reducers.py`，`EngineState` 为投影 | `test_event_store.py`、`test_event_replay_acceptance.py`、`test_tick_event_transaction.py`、`test_result_idempotency.py` | replay、事务回滚、幂等与 thread 选择有直接回归；真实 Recovery Canary 因果证据仍缺 |
| Worker 交接 | `host/execution_assembler.py`、`worker_observation.py`、`worker_artifact_repair.py`；原生/私有 evidence 经单一 record 边界 | `test_phase85_async_lifecycle.py`、`test_worker_evidence_recovery_contract.py`、`test_worker_observation_contract.py`、Codex/Claude Hook 测试 | L2 有异步存活→等待→outcome→下一 Action 轨迹；真实 Claude Worker 完成已观察，但尚未真实制造 wait 到期后的同 Action repair |
| Result 收敛 | CLI `finalize → validate → tick` + `OutcomeJournal` | `test_public_cli_repair_reuses_active_action_until_tick`、`test_public_cli_architect_result_repair_keeps_worker_outcomes_and_hides_spawn`、duplicate/late-result 回归 | 自动化同 Action repair、重复/迟到拒绝成立；真实宿主拒绝后 repair 尚缺 |
| 进程退出与观察 | `scripts/ae-host-run` + `host/watchdog.py` + `host/process_exit.py` + Continuation Driver | `test_host_process_exit.py`、`test_watchdog.py`：超时、thinking-only、重复工具、EventStore 语义活动、fencing、protocol refusal、有限恢复 | 有界逻辑回归充分；本次 Codex 在 workspace-write 首次 runtime bootstrap 受缓存/网络环境阻断，未进入 Action |
| 安全、隔离、安装 | project-root/路径 Guardrail、Build Identity、官方 installer 与 packaged runtime | `test_worker_invocation.py`、`test_native_launch_guard.py`、`test_install_acceptance.py`、`test_project_profile_resolver.py`；Runbook 已补独立 Git 根检查 | 本轮同一候选双宿主安装与身份预检一致；Runbook 更新后的源码未包含在该候选，最终验收前必须重建 |
| 工程/业务验收 | ProjectProfile/Setup、Architect coverage、Verifier/Audit、`product_acceptance.py` | ProjectProfile/Setup、Architect repair、产品 evidence 和 Loop 自身验收回归 | 自动化门禁存在；同 Build 双宿主 Loop 黄金项目 Gate、usage、machine evidence 与产品 TERMINAL 未证实 |

#### L2 恢复故障场景核验

| 设计场景（Phase 4 分母） | 当前代表性回归 | 验证层级 |
|---|---|---|
| 单/多 Worker 与多 Worker 部分完成 | `test_public_cli_single_component_reaches_terminal_across_processes`；`test_public_cli_multi_worker_partial_completion_requires_all_outcomes` | CLI/Host bridge |
| Wait 到期但 Worker 仍活、owner 不确定 | `test_public_cli_async_worker_trajectory_uses_current_action_artifacts`；`test_native_wait_timeout_requires_matching_terminal_observation` | 异步子进程 + CLI / service |
| 缺失/无结构化/非法 native 结果 | `test_finalize_missing_spawn_outputs_becomes_protocol_failure`、`test_public_cli_routes_invalid_native_business_result_to_failure_outcome` | CLI |
| 畸形、冲突、旧代际 artifact | `test_public_cli_repairs_private_artifact_through_finalize_validate_tick`、stale generation/fence 回归 | CLI + Host evidence |
| outcome 已提交后 Coordinator 恢复，不重复 spawn | `test_public_cli_resume_after_worker_outcome_does_not_respawn_worker` | CLI + EventStore |
| Core 拒绝后 Coordinator-only repair | `test_public_cli_architect_result_repair_keeps_worker_outcomes_and_hides_spawn`、`test_public_cli_repair_reuses_active_action_until_tick` | CLI + EventStore |
| 重复/迟到 Result | `test_public_cli_duplicate_result_replays_same_next_action`、`test_public_cli_late_result_is_audited_without_advancing_current_action` | CLI + EventStore |
| 跨进程恢复/投影重建 | `test_public_cli_single_component_reaches_terminal_across_processes`、`test_resume_reloads_same_active_action_from_event_store` | 多次 CLI invocation + EventStore |
| generation/fencing 与结果身份漂移 | `test_worker_execution_identity_reuses_fact_generation_during_native_recovery`、`test_native_ready_rejects_stale_generation_or_fence` | CLI/Host evidence |
| 宿主能力变化 | `test_recovered_action_fails_closed_when_host_capability_changes` | Host bridge |

T914/T915 初始将 10 类场景纳入唯一目录；T954/T955 扩展场景并映射 v5.8 §14 的 20 项维度。T956 补上五类产物适用性审计，T957 扩展至 R01–R20，当前门禁 `20/20`（34 节点）；这证明仓库内 L2 合同轨迹，不代表真实宿主 L3/L4。

### Phase 3：以公开入口补齐证实的缺口

- 本仓库属于 Loop 产品源码维护，不是要求 Loop 给自己派单的用户项目；按仓库 AGENTS、测试优先和代码审查流程开发。验证 Loop 对用户项目的运行行为仍须通过公开 CLI/Host bridge 测试，不得把源码目录作为产品运行目标。
- 每个缺口先增加公开 CLI 或 EventStore 跨进程回归，观察预期 RED，再按最小变更修复。
- 每个修复验证同一 thread/Action 身份、EventStore 因果链、Outcome Journal、没有重复 Worker/Action，以及恢复后可继续。
- 只修改 Auto-Engineering 仓库内文件。不得为验收改写 Voice Clone 项目或其他外部项目。

#### T916：关闭本轮只读审计确认的可靠性与门禁缺口

- P2 watchdog：权限不足时 PID 状态为“未知”，不能当作已退出而停止观察；marker 写入失败必须留下诊断但不能阻断 SIGTERM；发信号被拒绝时须记录控制失败并有界返回，不能让 watchdog 静默异常退出。
- P1 CI：GitHub Actions 必须执行与仓库本地相同的 `make check-gate`，避免 PR 漏掉静态审计和关键场景门禁。
- P2 场景目录：每条登记场景必须至少绑定一个可收集、可执行测试；空映射不得留在分母伪装覆盖率。L2 与 required_evidence 目前仍是测试标注/合同，不能声称门禁自动证明了真实 L3/L4 或每项机器证据。
- Makefile 诊断：原 `audit-test-gap` 仅运行 pytest 收集检查，不分析源码—测试缺口；改为准确的 `check-test-collection` 名称，不保留误导性别名。
- TDD：先对每项行为补失败回归，再做最小实现；仅仓库内改动。验收为定向测试、`make check-gate`、Ruff 与差异检查通过。
- 实施状态：watchdog 未知存活、marker 写失败和 SIGTERM/SIGKILL 权限拒绝；空 nodeid 拒绝；CI 调用 `make check-gate`；Makefile 测试收集目标改名均已实现，新行为回归先红后绿。定向 `45 passed`、E2E `13 passed / 10 of 10`、Ruff、mypy 与三项静态门禁通过。
- 全量验证：临时优先使用 Homebrew Git 后，pytest 全量 `3074 passed, 1 skipped, 1 failed`、覆盖率 `90.66%`；唯一失败由测试硬编码 `/usr/bin/python3` 在本机触发 Xcode 许可提示，使用 Homebrew Python 对同一脚本的 `--help` 验证成功。`make check-gate` 本身同样被系统 `make` 的 Xcode 许可拦截；其静态子门禁及 E2E 分别直接执行通过。环境门槛未计作代码通过，需在正常 CI/许可就绪开发机复核。

#### T917：Codex 多 Worker wait 的逐项观察与写前预算封口（实现完成，产品验收未完成）

- 只读审计发现：Codex `PreToolUse` 只检查 wait timeout；wait 次数只在 `PostToolUse` 落盘。PostToolUse 落盘失败时仍提示继续等待，且一次包含多个 target 的 wait 被拒绝为“不唯一”，无法逐 Worker 保存终态/回包。
- 依据：`commands/dev-loop.md` 要求主 Agent 并行处理 Worker 并消费每 Worker observation；当前观察文件按 Action/Worker/generation 隔离。Codex 官方 Hooks 文档说明 PostToolUse 在工具完成后执行，不能撤销该次调用；PreToolUse 支持显式 deny。参考：[Codex Hooks](https://learn.chatgpt.com/docs/hooks)。
- 设计补齐：在 PreToolUse 前写每个目标 Worker 的 wait-intent 与 attempt；无法写入或预算已耗尽则拒绝 native wait。PostToolUse 更新同一 attempt，不得递增；多目标回包必须逐 Worker 身份匹配、独立记录状态，并逐字节保存完成回包；缺失/歧义身份或任一关键事实无法固化时，不得提示继续 wait、spawn 或把未知解释成失败。
- 不变量：仅复用现有 Action-scoped Host Runtime observation；不写 Core 事实、不推进 Tick、不生成第二循环；每个 Worker 最多执行合同规定的三次等待。
- EARS：While 当前 Action 含一个或多个 native Worker，when 宿主准备执行 bounded wait，the Hook shall 先为每个 target 持久化同一 Action/generation/fence 的 wait-intent，并在任一 intent 无法保存或预算耗尽时于工具执行前 deny；when wait 返回，the Hook shall 对所有 target 分别更新同一 attempt 与原生证据，且不得让未持久化观察的失败变成无限重等。
- 实际实现：`PreToolUse` 为每个 Worker 原子保存 `wait_pending` + attempt；身份不唯一、预算耗尽、上次 intent 未结清或写盘失败均在调用前 deny。`PostToolUse` 原地更新同 attempt，支持一次多 target 混合运行/完成并按 Worker 保存宿主原文；观察落盘失败保留已返回完成正文，但明确阻断后续 wait/spawn，未完成观察也不得重置次数。没有增加 Core 事件、Coordinator 或第二循环。
- 验证：相关四组回归 `111 passed`；Ruff、静默异常/F401/行数静态门禁通过，mypy `249 source files` 通过。最终新鲜全量 `3081 passed, 1 skipped, 1 failed`，覆盖率 `90.60%`；唯一失败是 `tests/test_install_acceptance.py` 固定调用本机 `/usr/bin/python3`，被未接受的 Xcode 许可挡住。该环境门槛未改写为通过。最终 T917 源码制品 `5.8.0-rc.5+sha256.40537733a11965fa` / SHA-256 `40537733a11965fac9fd087251ab90793e2d56081765fba9dc3756b8451cf8ce` 的 Codex、Claude Code archive smoke 均通过且身份一致，均为 `product_install: not_run`；真实产品安装和 L3/L4 未完成。
- TDD 回归包含 intent 写失败 deny、多 Worker 混合返回、未结清 intent 二次 wait deny、第三次等待后所有权不确定；新增测试先红后绿。

#### T914：把“关键恢复 E2E ≥80%”变成可重复门禁（已实现）

- 新建单一关键场景目录，给 10 类场景稳定 ID、风险级别、最低测试层级、必须断言的外部事实及代表性 pytest nodeid；目录是分母唯一来源，不允许用测试条数或行覆盖率推算。
- 为场景回归标注稳定 ID；门禁在测试真实执行后计数，要求每个 P0 场景都有通过的 L2（公开 CLI/Host bridge，且检查 EventStore 或 canonical artifact）回归，并且全目录至少 80% 场景达到各自最低层级。收集到测试不等于通过。
- 未映射的 P1 场景按未覆盖计分；P0 场景必须有测试。未知/重复 ID、重复或失效 nodeid、错误层级标记、代表测试没被收集、测试失败或门禁计算异常均 fail-closed；报告逐场景结果、分子/分母、缺口和退出码。
- 将门禁接入 `make check-gate` 与项目 CI；保留总体严格行覆盖率 ≥90% 作为独立门禁，不能相互替代。
- 实现边界：`tests/e2e/` 场景目录、测试标记、一个覆盖率检查器及其单元回归、Make/CI 接线；不改生产 Loop 语义，不增第二套运行时。

- 实际实现：`tests/e2e/critical_scenarios.toml` 是 10 类场景唯一分母，并记录优先级、最低层级、行为描述、必验事实和测试 nodeid；修正层级标注后，13 个映射回归真实执行全部通过，覆盖 10/10（100%）；门禁已接入 `make check-e2e-coverage`、`make check-gate` 和 `make ci`。P0 全覆盖与 80% 门槛均通过。

#### T915：禁止低层级测试冒充场景达标（已实现并验证）

- 复核发现原门禁只比对 pytest marker 自报的 level，没有要求一个场景至少有一条达到 minimum_level 的代表测试；R09 是直接调用内部函数的单测却被标为 L2，R04 还把同类内部单测与 CLI 轨迹一并标成 L2。因此原 10/10 仅是标签统计，不能证明设计要求的 10/10 L2。
- 修正实施：每个场景可包含较低层级支撑测试，但至少一条达到 minimum_level 的代表测试必须存在、被收集且通过；R04 的 generation/fence 单测改标 L1；R09 新增公开 CLI + EventStore 恢复轨迹，不降低 P0 的 L2 要求。定向覆盖门禁、`make check-gate`、Ruff、mypy 与 fresh 全量 `3070 passed/1 skipped`（90.66%）均通过；同一 Build 的双宿主 archive smoke 身份一致。
- EARS：While 场景含不同层级测试，when 门禁计算覆盖，the checker shall 只在有通过的最低层级代表轨迹时计入该场景，且所有目录内必要测试仍须通过。

EARS：While 已声明关键恢复场景目录，when E2E 覆盖门禁执行，the system shall 仅将真实通过且达到规定层级的唯一场景计入覆盖率，强制 P0 全覆盖及总体 ≥80%，并对缺失、失效或无法核验的场景 fail-closed。

EARS：While 一个有效 Action 因协议错误、宿主中断、重复回写或资源等待进入恢复，when 修复条件满足，the system shall 在同一 Action 恢复并且只写入一次接受事实；当 worker owner 未确认终止或绑定证据无效时，shall 不得重新 spawn。

#### T918：外层宿主必须固定使用本插件包内的 bundled runner（仓库内实现完成，真实产品验收未完成）

- 只读审计发现 `scripts/ae-host-run` 允许继承 `AE_HOST_RUNNER` 覆盖 `PLUGIN_ROOT/scripts/ae-run`，而当前 Skill 要求从已加载插件根固定 runner，且拒绝切换到另一宿主/缓存版本。此覆盖可能使 bootstrap、status、退出记录和恢复判定运行在非候选 Build 上。
- EARS：While 宿主进程启动外层适配器且环境变量中存在 `AE_HOST_RUNNER`，when `ae-host-run` 执行 bootstrap、退出记录、status 或 continuation 决策时，the adapter shall 始终调用自身插件根下的 `scripts/ae-run`，不得执行环境变量指定的 runner。
- TDD：将 `ae-host-run` 复制到临时插件布局，在其 bundled runner 放置可观测测试替身，同时注入另一条带哨兵的 `AE_HOST_RUNNER`；先观察现有代码误用覆盖 runner 的 RED，再移除生产覆盖入口并确认只调用 bundled runner。
- 实施：`scripts/ae-host-run` 不再读取 `AE_HOST_RUNNER`；续跑测试把包装器和可观测 bundled runner 放在临时插件树中，并设置一个带哨兵的外部覆盖脚本，证明该覆盖脚本不会执行。bootstrap 失败测试也改用插件根内的 bundled runner。
- 验证：覆盖修改前预期 RED（返回覆盖脚本退出码 99）和修改后 GREEN；`test_ae_run`、host process exit、continuation、release package 合计 `103 passed`；Ruff、mypy 249 文件、静态审计、文档契约和 `sh -n` 通过。新 Build `5.8.0-rc.5+sha256.dce5c17605eba468` / SHA-256 `dce5c17605eba4683759957b8e71be8ca82743018c181ad16773df1915f96d9a` 的 Codex/Claude archive smoke 均通过、身份一致；`product_install: not_run`。
- 残余：最终全量 `3081 passed / 1 skipped / 1 环境失败`、覆盖率 `90.60%`；唯一失败是本机 `/usr/bin/python3` 被 Xcode 许可阻断。真实宿主安装、L3/L4 及 Recovery Canary 仍是 P0-E2E 发布门禁；不修改宿主外部安装状态，不放宽 Build Identity 检查。

#### T919：安装验收脚本启动测试使用当前 Python 解释器（已完成）

- 证据：`tests/test_install_acceptance.py::test_install_acceptance_direct_script_bootstraps_core_package` 硬编码 `/usr/bin/python3`；在本机复现退出码 69，stderr 明确是未接受的 Xcode 许可。测试目标是验证直接运行脚本的包引导，不是验证 Apple 系统解释器。
- EARS：While 安装验收脚本启动测试运行于任一已配置 Python 环境，when 测试直接启动 `scripts/install_acceptance.py --help`，the test shall 使用当前测试解释器并验证 CLI 参数，且不得依赖操作系统私有解释器路径。
- 实施：测试使用 `sys.executable`，只验证当前测试 Python 可直接引导脚本；未更改系统许可或生产脚本。
- 验证：原写法先复现退出码 69；修复后单测 `1 passed`，安装验收/发布包/产品验收回归 `74 passed`；全量 `3082 passed, 1 skipped`、总覆盖率 `91%`；关键恢复场景 `10/10 (100%)`；`git diff --check` 通过，跟踪表保持 180 行。
- 状态：仓库内测试缺口已关闭。真实双宿主安装与 L3/L4、Voice Clone、Recovery Canary 不属于此项，仍未验收。

### Phase 4：L2 公开轨迹与恢复故障矩阵

核验设计规定的单/多 Worker、超时/owner uncertain、无结构化结果、畸形与冲突 artifact、部分完成、写 receipt 后 Coordinator 中断、重复及迟到 Result、跨进程 resume、native evidence generation/fence 漂移、能力变化。测试要穿过公开 CLI/Host bridge，并检查 EventStore 和产物，不以单测数量代替场景覆盖。

验收：每个场景有确定且可重放的 CONTINUE、WAIT_RESOURCE、WAIT_USER、ERROR 或 TERMINAL 结果；恢复场景保持当前 Action 身份，EventStore 不重复提交；关键恢复端到端场景覆盖率不少于 80%；项目总体严格覆盖率不少于 90%。

### Phase 5：候选制品与真实宿主验收

截至 2026-10-13 的历史状态快照（非当前状态）：T1086 与 T1089 Claude 新鲜 Canary 均到 `LoopCompleted`，但没有唯一同 Action recovery，官方 collector 均返回 `CANARY_RECOVERY_NOT_UNIQUE`，不计 L3；T1089 原始输出、attempt manifest、EventStore、Build 预检留在独立 `/private/tmp/ae-claude-l3-t1088.QauNHb`，费用 `$10.0304485`。T1086 真跑修复 `fresh_context` 被可选 `isolation=worktree` 覆盖的问题，并暴露 Setup Core 复查失败没有 `ProjectSetupFailed`；T1087 已补 profile/Gate 复查失败事件，重试与安全门槛不变，但 T1089 未触发 Setup，未作为该分支真机验证。T1088 补 Python package 有效构建映射下直达 Developer 的 TickOrchestrator 回归；当时全量串行覆盖率 `3294 passed/1 skipped`、90%，R01–R20 `20/20`，相关 Ruff/mypy/check-gate 通过。候选 Build `5.8.0-rc.5+sha256.7b9a12de82af2ee9` / content SHA `7b9a12de82af2ee95ae47ad28f6b7bc679ba42ecdf34963c726ab0f0f3b8bc42` 已通过 Codex/Claude archive smoke，且已安装到两宿主；Codex 插件 enabled，但 Hook 仍需在 `/hooks` 审核/信任。此时未完成：Codex Hook 信任与新鲜 L3、双宿主 L4、可重复 Recovery Canary（规则变更须审批）、Setup 失败分支真实宿主验证、硬崩溃 owner liveness、Windows 多进程；Voice Clone 仅作 Loop 测试输入。

- 历史 T943 候选 `5.8.0-rc.5+sha256.63df418ffe4a97ed` / SHA-256 `63df418ffe4a97edd68ba98cccf56a6138b941f4b7133c70926acbda7a234a87` 曾通过 Codex 与 Claude Code 同归档离线 smoke，身份一致；证据包括隔离 uv sync、build identity preflight、doctor、worker outcome bridge、minimal tick、status/resume 与 design authority。该 Build 已过时。当前 T949 候选 Build `5.8.0-rc.5+sha256.0c62fe077ccdd9e9` / SHA-256 `0c62fe077ccdd9e9a858d6cc6b9417c54389dd001caf5de65217f6fae6ab4488` 的双宿主同归档离线 smoke 均通过，两边均为 `product_install: not_run`；仍不替代真实安装或宿主内 L3/L4。前序候选均只作历史快照。
- 对 Phase 1–4 验证后的同一源码构建内容寻址 Release；Codex/Claude archive acceptance 必须匹配同一 Build ID/content SHA。
- 按 Runbook 做宿主实际安装身份预检，再执行 Codex 与 Claude Code 各自的新鲜 L3：首个 `--init`、Architect→Developer→Critic、真实 Worker wait、一次真实同 Action 恢复/repair、Result→EventStore 因果链。
- L3 都通过后，才执行两宿主 Loop 黄金项目 L4：相同 Loop 设计输入、Loop 工程 Gate、用量原始证明、machine evidence、最终 TERMINAL 和决策覆盖；不得以 Voice Clone 业务 Gate 代替。
- 执行 Recovery Canary，collector/validator 必须从独立 EventStore 重新读取并验证全部恢复 Action；每条都要与同 Action 的拒绝、接受事件及 Outcome Journal 建立因果链，漏报、重复或错绑均 fail-closed。
- **T1027（两次 Claude 真跑均未通过 L3，旧 Action 不续）**：首次故意注入无效首稿的探测在 Worker 启动前因 `HOST_PROTOCOL_RETRY_EXHAUSTED` 停止，Hook 拒绝未按当前 Action 原样交付的 Worker prompt；该方法已从 Runbook 移除。第二次使用全新 Git 根与标准 Counter 任务，Build Identity `5.8.0-rc.5+sha256.d25e2afc8e3f1eb1` 通过，真实 Claude CLI 在 395410ms/34 turns/$12.610708 后到 `done/APPROVE`。Architect/Developer/Critic 的 accepted outcomes、native result、completed/owner_known observation 和 usage 均落盘；但官方 L3 collector 返回 `CANARY_WORKER_OBSERVATION_BINDING_INVALID`。SQLite 直接查询证实 ActionIssued payload 的 `host_execution` 为 NULL，而 collector 在 `scripts/collect_product_evidence.py` 要求从 Action 读取 `host_execution.workers`；这违反 D78 的 canonical EventStore 边界。证据保存在 `/tmp/ae-l3-standard-claude.vMf8MI`；不恢复、不删除、不重跑该 Action。两次均不计 L3。
- **T1028（collector 本地修复完成；L3 仍未通过）**：collector 改为从 canonical `spawn.invocations` 取 Worker 集合、从 accepted Outcome Journal 取代际/fence/native handle，并与 observation/native-result 路径逐项匹配，不再要求 EventStore 保存 `host_execution`。新增 D78 canonical Action 回归；`tests/test_product_evidence_collector.py` 39 项通过，Ruff 与单文件 mypy 通过。对 T1027 保留的同一真实记录只重跑本地 collector 后，绑定错误消失，下一道门禁返回 `CANARY_RECOVERY_NOT_UNIQUE`；四份 accepted journal 中三份有一个 Worker outcome，但 rejection_history 均为空，故没有自然发生的同 Action recovery。该 Canary 不计 L3，不补造事实、不续旧 Action、不重复同提示词。EARS：While canonical Action and accepted Worker outcomes are available, when collector validates real host observations, it shall bind action/worker/generation/fence/handle across EventStore, Outcome Journal, native result and observation records without reading non-canonical host projections; any mismatch shall fail closed. 此 EARS 已由本地回归验证；新鲜真实 Recovery Canary 仍是后续独立验收条件。
- **T1029（待 Canary 设计确认；Build/安装已完成）**：新 Release `5.8.0-rc.5+sha256.733013cc2a89f3af` 双宿主 archive smoke 通过，Claude/Codex 安装器均报告 installed；Claude 插件清单启用且当前 cache 的完整 Build ID/content SHA 一致，Claude 登录有效。Codex 安装清单的 Hook activation 为 `not_verified`，本次不做 Codex L3。下一步须先确认新鲜、独立、范围适当的 Canary 设计，再创建测试根并执行一次 `ae-host-run`：上限 1200 秒、300 秒 idle、8 次 Coordinator poll、2 次协议拒绝、1 次 auto-resume、$20。不得复用 T1027 提示词/Action，不得注入格式错误；只把 Core 实际产生的 accepted Outcome Journal 非空 rejection_history + 同 Action repair 因果链计为 recovery。EARS：While a newly installed candidate is run in a fresh isolated project, when an ordinary valid engineering task naturally enters Core-authorized same-Action Coordinator repair, the host shall finish without respawning workers and collector shall verify the Action→ResultAccepted chain; if no natural repair occurs, the attempt shall stop at terminal evidence collection and remain L3-failed without retrying the same prompt.
- **T1030（本地修复、制品安装完成）**：TDD 回归先以 `DID NOT RAISE WORKER_OUTCOME_PATH_SYMLINK` 复现风险；新增词法路径组件检查后，Host artifact/assembler 与恢复投影定向 `123 passed`，Ruff、4 文件 mypy 通过，全量覆盖率回归 `3214 passed/1 skipped`、覆盖率 `90%`。Outcome path 本体或父目录有符号链接时，Assembler/Inspector 在读写前 fail-closed；native repair probe 同样拒绝指向符号链接的 native result；隔离函数拒绝 symlink source。回归验证链接与项目内目标字节均保持不变。Build `5.8.0-rc.5+sha256.aa654ba812f065d9` 的双宿主 archive acceptance 和本机安装均通过；Codex Hook 仍未验证，真实 Canary 仍待独立设计确认。
- **T1031（本地修复、双宿主制品安装完成）**：新增内部 `.ae-state` 指向项目内用户目录的回归，先以 `DID NOT RAISE WORKER_ARTIFACT_QUARANTINE_PATH_SYMLINK` 复现；在 quarantine 目录创建前检查词法路径每个组件的 symlink。边界测试 `18 passed`；全量串行覆盖率 `3215 passed/1 skipped`、TOTAL `90%`；Ruff 与该源码 mypy 通过。源 artifact 字节、目标 sentinel 和目录项保持不变。EARS：While the Action-bound quarantine directory or any parent component is a symlink, when Host quarantines a malformed private artifact, it shall fail closed before creating/moving index or bytes, preserving the source and existing target contents; canonical regular quarantine directories shall retain idempotent repair. Build `5.8.0-rc.5+sha256.91c59fc05df6b161` / SHA `91c59fc05df6b1614dfeaa56daf55516473898f0ce4909bb09137564c6fb1a02` 双宿主 archive acceptance、Claude/Codex 本机安装通过；Claude 启用，Codex Hook 未验证。真实 Recovery Canary 未启动，待用户确认设计；L3/L4 仍未完成。
- **T1032（本地实现、验证与双宿主安装完成；真实 L3/L4 待验）**：只读审计发现 `load_recovery_bundle` 原先核对 Action 快照的 thread/message/sequence，但未确认内容与事件流中最近的 `ActionIssued` 一致，也未在恢复边界校验 Action schema。新增两类 SQLite 篡改回归，分别验证非法 schema 与合法但内容不一致的快照均 fail-closed；恢复前校验快照和最新事件的 Action envelope，并要求内容完全一致。EARS：While EventStore restores an active Action, when the snapshot is malformed or differs from the latest committed `ActionIssued` payload, the Core shall fail closed before projecting execution control; a valid snapshot identical to the canonical event shall remain recoverable. 曾发现顶层导入 `jsonschema` 破坏无第三方依赖的 `--help` 入口，改为仅在恢复校验时延迟导入；回归复核 25 项 EventStore、验收 CLI 帮助和 Ctrl-C 中断测试均通过。最终全量串行覆盖率测试 `3217 passed/1 skipped`、TOTAL `90%`。候选 `5.8.0-rc.5+sha256.f1256711d6283580` / SHA `f1256711d6283580c2be5cf7dc9ce1004ddd55582e0d2a311e7f655a9d2ade0c` 的 Codex、Claude archive smoke 均通过，两边均由同一归档本机安装成功；Codex Hook 未验证。真实 L3/L4 不在本轮运行。
- **T1033（本地修复完成；EventStore 模块行数回归）**：T1032 修复后本地 `audit_static.py line-count` 报 `auto_engineering/loop/event_store.py:693 lines > limit 663`。新增 `event_store_recovery.validate_action_snapshot`，将快照 schema、Action 身份与最近 `ActionIssued` 内容绑定从 EventStore 主模块分离；`event_store.py` 降至 662 行（门槛 663）。定向 EventStore/轻量 CLI `26 passed`、Ruff、mypy、行数门禁和 diff check 通过。全量测试 `3216 passed/1 failed/1 skipped`；唯一失败是 Tracker 新增记录使文档超过 180 行，已压缩 Tracker 回到 180 行，且对应长度测试单项通过。全量未重跑；T1034 完成后统一重建候选。
- **T1034（源码、全量验证与双宿主安装完成；真实 L3/L4 待验）**：审计发现 `native_launch_contract_policy.validate_record_command` 只检查 worker_id、native-result path 和 project root，没有要求 `--native-worker-handle` 与 `WorkerObservationRecord` 中同一 Action、generation、fencing token 的 handle 一致；`active_native_workers` 也未加载/投影观察记录供 guard 核对。EARS：While a host records a Worker outcome, when its command is accepted by the native Hook, the system shall require the supplied worker handle and status to match the persisted observation for the active Action, Worker, generation and fencing token; absent or conflicting evidence shall fail closed before writing shared outcomes. 现已按 Action/Worker/generation/fence 加载并校验 observation；成功回写必须匹配已观察的 completed 状态和 native handle；未产生观测时，失败回写仅允许不带 handle 的“宿主未能启动”路径，不能编造原生身份。新增伪造 handle、缺观测、状态冲突及合法通过回归；Guard/Codex Hook/Claude Hook `128 passed`，Ruff、三源文件 mypy、行数/文档长度门禁通过。全量串行 `3220 passed/1 skipped`、覆盖率 `90%`，基线已同步。最终 Build `5.8.0-rc.5+sha256.c49c29385302df5f` / SHA `c49c29385302df5fc5674aeb514c3d4409c3c988a274ddb4b4c3fba823fff3aa` 的双宿主 archive smoke 与本机安装通过，安装后的 packaged `build-info` 与预期一致；Codex Hook activation 仍待 `/hooks` 审查。未运行真实 Canary/L3/L4。模型名 `actual_model="unreported"` 仍合法，不作为失败条件。
- **T1035（部分完成；验收目标必须是 Loop 本身）**：Runbook 和 BEACON 当前范围已改为 Loop 自身，Voice Clone 不再是 L4 门槛。EARS：While the product under test is Auto-Engineering Loop, when real-host acceptance runs, the system shall be judged on a fresh design-driven Loop task reaching an evidence-backed TERMINAL, while recovery evidence shall use a separately bounded, reproducible scenario and shall not depend on Voice Clone business acceptance or a naturally occurring random rejection. 新 Build `5.8.0-rc.5+sha256.fb5377d5e00137b9` 的 Codex/Claude 离线验收和持久来源安装通过。未完成项：采集器虽识别 `native_outcome_resume`，但真实恢复需进程退出，而当前验收将 Stop Report 计作意外停止；Runbook 只认可自然 Coordinator repair。尚无既安全又可重复且符合现行门槛的真实宿主恢复场景。禁止为过门槛重复真跑、主动制造中断或手改事实；需先设计并验证一致的受支持场景。
- **T1036（本地完成）**：只读审计发现 CI 的 `lint-and-test` 在 setup-uv 前调用 `uv`；Codex/Claude Marketplace 命令 runner 没有 subprocess timeout。已移动 CI setup 顺序，并给两个宿主 120 秒命令上限及可操作超时错误。定向合同/安装器测试与全量回归通过；Ruff、5 个源码文件 mypy 通过；不修改系统级配置。
- **T1037（本地完成）**：只读审计发现 `native_result_worker_ids` 能返回多个有效 native result，但恢复投影只处理 `len == 1`；两个及以上时返回 `None`。已投影所有有效 Worker ID，禁用 spawn，并要求逐项通过固定合同回写；两 Worker 公开 CLI preflight 覆盖全有效、部分有效、全无效，确认只恢复有绑定原生事实的结果。全量回归通过。
- **T1038（本地完成）**：在公开 CLI recovery 链中重放同一份已接受 Result，验证返回相同下一 Action、active snapshot 不变且 EventStore 仍只有一个对应 `ResultAccepted`。EARS：While an identical Result has already been accepted through the public CLI, when the same Result is submitted again, the system shall return the same next Action, preserve the active snapshot and keep exactly one `ResultAccepted` event for that causation. `tests/test_cli_dev_loop_tick.py`、`tests/test_product_evidence_collector.py`、`tests/test_result_idempotency.py` 串行验证 `122 passed`；未发现生产行为缺陷，无需改生产代码。
- **T1039（源码修复、制品及双宿主安装完成；Hook 实机仍未验证）**：最新旧 Build Claude Canary 的三个 Architect Agent 调用均未成功启动 Worker；前两次返回 `NATIVE_WORKER_OBSERVATION_MISMATCH`，最终 Stop Report 为 `HOST_WORKER_ATTESTATION_MISSING`。根因确认为 `active_native_workers` 将 session-scoped Host lease fence 与 action/worker/generation-scoped Worker fence 直接比较，违反 D80 的双围栏身份模型。为 Worker-specific token 增加与 Host lease fence 不同的 RED 回归，移除跨作用域比较；原有 observation 仍严格匹配 Action、Worker、generation、Worker fence。定向 `86 passed`；新鲜全量 `3226 passed/1 skipped`、覆盖率 90%；L2 `20/20`、Ruff、264 文件 mypy、静态审计、文档和元数据检查通过。旧 Canary 两次有界尝试费用约 `$16.707`，旧 Action 未恢复。修复 Build `5.8.0-rc.5+sha256.331d69b725c350d4` 已安装 Claude/Codex，身份一致；Codex doctor 通过。新 Claude 单次冒烟到 project_setup tick 4，Setup 因新增业务源码未到 Architect/Worker；不能验证 T1039 Hook 修复。三次范围/Setup失败后 Core 正确进入 `WAIT_RESOURCE/PROJECT_SETUP_RETRY_EXHAUSTED`；Stop Report=`HOST_PROCESS_INTERRUPTED`，lease 已清；旧 Action 不恢复。Coordinator 记录指向空 `src/parity_check/cli.py` 被识别为 Setup 业务实现并移除；之后未改变输入的重复 `--resume`/completed 依法继续 WAIT_RESOURCE。原始宿主流与 attempts manifest 未完整落盘，本次费用无法精确核算。双宿主 L3/L4 与 Codex Hook 仍未验收。
- **T1040（本地修复、制品和双宿主产品安装完成；新 Build 真跑待验）**：此前 Claude 冒烟在 Setup 三次拒绝后进入 `WAIT_RESOURCE/PROJECT_SETUP_RETRY_EXHAUSTED`。只读 CLI 状态同时暴露 `active_action.action=resource_wait`、`extensions.ae.execution_control.disposition=WAIT_RESOURCE` 和顶层 `next_operation.operation=resume_active_action`。新增回归先红（两种 SessionEnd 场景均复现），最小修复为仅当 Active Action 的 ExecutionControl 明确是 `CONTINUE` 时才暴露续跑操作；状态协调 Gate 同样按 WAIT_USER/CONTINUE 过滤。两个 CLI/状态协调文件组 `90 passed`，文档/Runbook `22 passed`，Ruff 与 mypy 通过。Build `5.8.0-rc.5+sha256.f2fcfe5786d524b0` 的 Codex/Claude 离线 smoke 同身份通过；双宿主本机安装成功，实际插件来源/build-info 身份一致。Codex Hook 尚未在 `/hooks` 审核；新 Build 未真跑。EARS：While the persisted active Action maps to `WAIT_RESOURCE` or another non-continuable disposition, when `dev-loop --status` returns its summary, the system shall not advertise `resume_active_action`; when the disposition is `CONTINUE`, the system shall expose a matching resume operation. 不恢复旧 Canary，不放宽 Core 等待。
- 任何认证、模型、网络、费用或原生宿主限制要保存原始错误并有界停止；不得把外部资源故障记为 Core 缺陷，也不得伪造通过证据。

EARS：While 同一 Build 安装于 Codex 与 Claude Code，when 两宿主各自执行新鲜 L3/L4，both hosts shall 产出可独立重验的终态、业务 Gate、usage、机器证据和恢复因果链；任一项缺失或不等价时，发布状态 shall remain incomplete。

### Phase 6：最终复核与交付

- 重新核对本计划每项要求及 T913 证据；对代码差异、测试/覆盖率、静态门禁、Build ID、双宿主 L3/L4 和发布状态逐项给出结论。
- 更新 `IMPLEMENTATION-TRACKER.md`、`BEACON.md` 与本计划的实际证据；未通过的产品验收必须明确保持未完成。
- Git commit/push 仅在得到本轮明确授权后执行；本计划不把提交或推送作为实现正确性的证据。

## 风险与边界

- 自动化与 archive smoke 不能证明真实宿主会执行合同；L3/L4 必须走实际宿主产品入口。
- 真实模型可能无工具进展或受认证/网络/容量限制；必须保留 active Action 和原始证据，不得通过提高无限等待或重复启动掩盖。
- Voice Clone 是外部测试项目，不是 Loop 产品目标；只允许在其 `_scratch/` 下建立隔离 Canary 并保存验收现场，不修改 Voice Clone 业务设计或实现。

## 当前状态

### 2026-10-19 当前证据与下一步

- T1308 本地修复已由全量串行 `3660 passed/5 skipped`、90% 覆盖率、`make check-gate` 34 项和恢复 E2E 20/20 通过；候选 `5.8.0-rc.5+sha256.3c02b148862f9b46` 已安装到 Claude Marketplace，离线 archive smoke 仍受 Ruff wheel 缓存识别问题阻断。
- T1309 在指定 Voice Clone 测试项目的新鲜根运行真实 Claude Canary，Setup/Architect 通过；Developer Worker 返回非结构化结果，Outcome Journal 记为 `protocol_failed/HOST_PROTOCOL_FAILURE`。Core 保守停在 `OWNER_SESSION_OWNERSHIP_UNCERTAIN/WAIT_RESOURCE`，Critic 未触达、L3 未通过；费用 `$37.7966225`。Core 仍有活动 Action，但运行结束时没有活动 lease/匹配 Stop Report；现场保留，不续跑。
- T1310 已在 Auto-Engineering Skill、Claude 命令和本 Runbook 明确规定：`wait_for_owner_termination_proof` 时立即结束当前宿主会话，让外层适配器尝试记录绑定的 `HostProcessExit`；租约缺失或身份不匹配时保留 `WAIT_RESOURCE` 并停止，禁止等待 Worker、重复 resume、重启 Worker或手工伪造退出事实。文档契约测试 48 项、Ruff、diff check 通过。
- 下一步只读定位 T1309 lease/Stop Report 未生成的真实调用路径；在证据闭合前不修改 Core、不恢复旧 Canary、不再发起付费真跑。随后再用新的隔离根验证 T1308 Critic 修复。

### 2026-10-18 当前证据与下一步

- T1283（本地修复及全量验证完成；真实宿主暴露 Build 错配）：公开 CLI 回归先红后绿；有效 Worker outcomes 存在而 Coordinator 结果缺失/无效时，Finalizer 返回 `COORDINATOR_RESULT_UNAVAILABLE`，不写 Worker 失败 Journal；恢复仍为同一 Action，显示 `native_outcomes_ready` 且禁止 spawn。全量串行覆盖率 `3621 passed/5 skipped`、90%，Ruff、289 文件 mypy、`make check-gate` 和元数据校验通过。新 Claude Canary `/Users/minjianq/Documents/66-Project/ClaudeCode/test-project/voice_clone_for_auto_Codex_Design/_scratch/loop-l3-claude-t1283` 启动前身份预检与安装登记均为候选 `5.8.0-rc.5+sha256.c8ad9f1cfc059545`，但 EventStore Action 记录为源码 Build `5.8.0-rc.5+source.sha256.d953f878b331b5c2`；真实运行停在 `OWNER_SESSION_OWNERSHIP_UNCERTAIN`，`spawn_permitted=false`。按 Runbook 中止，不续跑、不计 L3，保留目录与状态。下一步定位真实 Claude 命令为何调用源码 runner，并让宿主对 Action Build ID 不匹配 fail-closed；修复后只在全新目录验收。Codex Hook 信任尚未核实。
- T1284（本地修复、候选安装完成；Claude L3 未通过）：`ae-host-run --expect-build-id` 向宿主进程传递 `AE_REQUIRED_BUILD_ID`；bundled `ae-run` 在创建 `.ae-state` 前核对候选包身份，并在每次业务/模块命令前让实际 Python runtime 执行 `build-info --expect-build-id`，不匹配时以 `AE_BUILD_IDENTITY_MISMATCH`、退出码 75 拒绝。新增错误拒绝、正确放行、源码启动器不创建状态目录及宿主传递回归。EARS：While `AE_REQUIRED_BUILD_ID` 指向候选 Build，when runner 加载源码版或其他 Build，the CLI shall 在任何 `--init/--tick/--resume` 前非零退出且不创建/修改 EventStore；匹配时保持原行为。全量串行覆盖率 `3624 passed/5 skipped`、90%；Ruff、Shell 语法、mypy 289 文件、`make check-gate`（恢复与映射 20/20）、元数据校验通过。Build `5.8.0-rc.5+sha256.cb80638db2bd1eb0` 双宿主 archive smoke、本机官方 Marketplace 安装通过。新 Claude Canary 到 `done/APPROVE`、6 Tick，候选 Build 未误拦且 usage 完整；官方 collector 返回 `CANARY_RECOVERY_MISSING`，因此不计 L3，现场保留、不续跑。下一步解决可重复但不人为伪造同任务恢复的验收设计；T1283 Canary 也继续保留、不恢复。
- T1282（本地修复与验证完成）：T1281 真跑已通过 Project Setup 并到 Architect；保留的 Worker outcome/native 文件标记完成，但 Core 未接受为可验证结果，最终记录 `HOST_WORKER_OUTPUT_MISSING`，OutcomeJournal=`protocol_failed`，身份/时序根因待查。此前续跑决策器虽禁止重放，但 `scripts/ae-host-run` 将非 resume 一律按宿主退出码结束，导致 Claude `exit_code=0` 时 Core 仍有 active CONTINUE Action 却对外报成功。现新增 `resume/stop/blocked` 三态：仍要求续跑但身份/协议安全闸门拒绝时为 `blocked`，wrapper 以 75 失败退出；正常 yield 仍尊重宿主退出码。新增回归确认 protocol_failed 不会重放、宿主只启动一次。定向测试 17+68，全量串行覆盖率 `3620 passed/5 skipped`、90%，Ruff、289 文件 mypy、Shell 语法、diff 检查及 `make check-gate` 通过（恢复场景与映射各 20/20）。T1281 Canary 保留、不恢复、不计 L3。

- T1281（本地修复及制品安装完成；真实 Canary 未通过）：`src/` 白名单内非符号链接的 `.egg-info`/`.dist-info` 现在从安全目录扫描中剪除；symlink 在剪除前检查，仍 fail-closed。新回归先红后绿；当时全量串行 `3618 passed/5 skipped`、覆盖率 90%，R01–R20 20/20、34 项映射、静态门禁、Ruff、289 源文件 mypy 通过。Build `5.8.0-rc.5+sha256.e9bb9b8eb5705acc` 经缓存准备后双宿主 archive smoke 与官方安装均通过。新鲜 Claude Canary 到 Architect 后，保留的 Worker outcome/native 文件标记完成，但 Core 未接受为可验证结果并记录 `HOST_WORKER_OUTPUT_MISSING`；具体身份/时序根因待查。adapter 曾因宿主退出码 0 而假报成功。现场保留、不恢复、不计 L3；T1282 已修复外层误报。

- 目标为 Auto-Engineering Loop 本身；Voice Clone 仅是测试场地。指定 `_scratch/reports/2026-09-28-audit.md` 在指定目录及测试项目内均未找到；不伪称已阅读，沿用本计划已记录的历史审计与当前仓库证据。
- T1278 已修复普通宿主退出时 lease 清理与续跑身份快照交接，并要求 Core 状态明确 `CONTINUE`。定向续跑、宿主退出和适配器预检 `92 passed`；尚未以该修复版重新跑真实 Claude Canary。
- T1279 深度审计首轮发现 `python_packaging.py` 为 442 行，阻断 `make check-gate`；按职责抽离 Hatchling sdist/wheel 校验到 `hatchling_packaging.py`，没有降低 400 行门槛。完整门禁通过，R01–R20 为 `20/20`，静态场景映射 34 项通过；Ruff、289 源文件 mypy 通过。
- 首轮完整覆盖率运行发现两个历史漂移：Canary 工程基线测试仍只接受 sdist `exclude`、实际黄金项目已采用安全精确 `include`；Setup Skill/Command 对绝对路径 symlink 的文字不一致。更新契约断言与说明后，复测两项通过；新鲜全量串行覆盖率 `3616 passed/5 skipped`、覆盖率 `90%`。README 与 `pyproject.toml` 基线已更新。
- T1279 Claude Canary 运行约 16 分钟后由本代理正常终止；事后 Core status 显示 active Setup Action 缺 `python_packaging`、失败计数 2；Stop Report=`HOST_PROCESS_INTERRUPTED` 且 `lease_cleared=true`。生成的 pyproject 使用无效 `[tool.hatchling...]` 表、错误 wheel 映射和逐文件 sdist include。主 stream 在尝试期间保持空文件是因适配器只在进程退出时归档单次输出；之前误当作无进展，已更正。现场保留，不恢复、不计 L3。
- T1280 已补强确定性 Setup 提示及 Skill/Command：明确有效 `[tool.hatch...]` 表名、src wheel 映射和源码根/测试根级 sdist include；先 RED 后 GREEN。全量串行 `3616 passed/5 skipped`、覆盖率 90%，R01–R20 20/20，34 项场景、静态门禁、Ruff、289 源文件 mypy 通过。Build `5.8.0-rc.5+sha256.c02bc3f84e2d6032` 构建成功且两宿主官方安装器身份匹配；归档 smoke 两次因离线 `uv sync` 找不到锁定 Ruff wheel 失败，不能算 smoke 通过。uv 离线 pip 对同版本缓存安装成功，缓存链路差异仍待查。
- T1280 新 Claude 根 `_scratch/loop-l3-claude-t1280` 已确认为独立 Git 根；真实宿主运行后在 Setup 因 egg-info 误报进入 `WAIT_RESOURCE`。T1281 本地修复和全量门禁已通过，但新 Build 的 archive smoke 被离线 Ruff 缓存问题阻断，未安装/未重新启动 Canary；旧 Canary 不恢复、不计 L3。尚未完成：Claude 真跑终态/L3 收集；Codex Hook 信任/真实运行；Windows CI；双宿主 L3/L4 与 Release 闸门。

### 2026-10-17 当前证据与后续

- 指定的 `_scratch/reports/2026-09-28-audit.md` 不存在；reports 下仅有空目录。未声称读过该报告；本轮使用仓库 Runbook、差距矩阵、Canary EventStore/宿主回执和原始 stream 核验。
- T1197 修复 `--auto-resume` 每次重启重置总时限；T1198 修复 watchdog 漏识别 Claude `assistant` 非空文本。T1199 修复损坏/重复/数量不一致 Worker 清单 fail-open；T1200 限定 L3 recovery 为 Architect repair。T1201 修复坏 UTF-8 Result 的结构化错误；T1202 固定四项 Core 验证覆盖和未验证项，并让产品验收器拒绝漏项摘要。定向 `342 passed`、最新全量 `3518 passed/4 skipped`、覆盖率 90%；Ruff/mypy、`make check-gate`（34 项，恢复场景 20/20）通过。
- 最近 Claude Canary 的只读 EventStore 复核：状态 `done/APPROVE`，有 1 次宿主尝试且 exit 0；EventStore 无 `ResultRejectionRecorded`，六个 Outcome Journal 的 `attempt` 均为 1、rejection history 均空，因此 L3 的自然 recovery 条件确实不满足。`.stop-report.json` 只有“宿主会话已结束”文本，不是 `.ae-state/host-runtime/stop-reports` 中的结构化 Stop Report。指定的 `_scratch/reports/2026-09-28-audit.md` 不存在；仓库内同日期 generation-reuse 事故记录是不同文件，不冒充原报告。
- 三块隔离只读审计按 Python `recount_findings()` 去重计数：P0 1（真实双宿主 L3/L4 证据缺失，发布阻断）、P1 2（Codex Hook 信任及 Windows CI 结果尚未核验）、P2 2（坏 UTF-8 输入和终态覆盖遗漏，均已修复）。Build `5.8.0-rc.5+sha256.3ee94bca0ef338e4` 的 Codex/Claude archive smoke 通过，真实产品安装未运行。下一步在同一 Build 上做真实宿主验收；不重复旧提示、不伪造 recovery，也不把 archive smoke 当 L3/L4。

### 2026-10-13 当前审计与修复

- T1080（本地实现与回归完成）：`SessionEnd` 不再清理非终态 lease，也不能证明 owner 进程退出；仅外层确认进程已退出后写入的 `HostProcessExit` 才能提供该证明。watchdog 改为读取活动 lease 绑定 thread 的 EventStore 语义签名，lease 损坏时 fail-closed，不让同项目其他 thread 的活动续命。TDD 回归验证普通 SessionEnd 保留 lease、跨 thread 事件不能阻止 idle timeout；相关恢复/CLI/架构测试 153 passed，全量 `3283 passed/1 skipped`、覆盖率 `90%`，行数、静默异常、F401 检查通过。未改变 D54/D56/恢复门槛，未触碰 Voice Clone。尚未验证真实双宿主 L3/L4、硬崩溃 owner liveness、Codex Hook 审核与 Recovery Canary。
- T1081（完成）：深度工程审计发现 `scripts/audit_static.py` 的静默异常门禁只识别单个 `Exception`/`BaseException` 名称，漏掉 `except (Exception, ValueError)` 等元组捕获。AST 回归先证明漏检，再补最小递归识别；不扩大到未知异常别名解析，也未改变其他门禁。`tests/test_gate_audit.py` 51 项通过，`make check-gate` 通过；新鲜串行全量 `3284 passed/1 skipped`、覆盖率 90%。
- T1082（完成）：真实验收的候选 Build Identity 预检原依赖人工调用和重定向保存；T1079 Canary 因文件未保存而在 collector 阶段报 `RUNTIME_PREFLIGHT_MISSING`。`scripts/ae-host-run --expect-build-id` 现在会在启动宿主前用同一 bundled runner 比对身份，并将原始 JSON 原子保存至项目 `.ae-state/product-evidence/build-identity.json`；身份不符、目标已有旧证据、路径不安全或落盘失败都 fail-closed，不启动宿主。未提供候选 Build ID 的普通开发调用保持原行为。TDD 先 RED 后 GREEN；新回归 4 项、既有宿主边界回归 41 项通过；全量串行覆盖率测试 `3288 passed/1 skipped`、覆盖率 90%。候选 Build `5.8.0-rc.5+sha256.8faec5f32f85e2fe` 的双宿主 archive smoke 通过；Claude Marketplace 安装后，真实 bundled adapter 匹配身份时先保存后启动，身份不匹配时退出 75 且未启动命令。未改变 EventStore、恢复及 L3/L4 门槛。

### 2026-10-07 当前证据补充

- 目标仍是 Auto-Engineering Loop 本身；Voice Clone 只用于验证 Loop，不修改其业务功能。用户指定的 `_scratch/reports/2026-09-28-audit.md` 与 `_scratch/reports/` 目录均不存在，本轮改用测试项目唯一 EventStore 的只读事件证据。
- T1069 新增拒绝因果链后，全量串行 `3267 passed/1 skipped`、覆盖率 90%、Ruff/mypy、R01–R20/34 场景映射通过；Build `5.8.0-rc.5+sha256.fc943879c3ef9b64` 双宿主 archive smoke 与本机安装通过。真实产品 L3/L4 仍未完成。
- 本轮 `make check-gate` 组成门禁的行数检查暴露新增债务：`result_recovery_projection.py` 409/400、`outcome_journal.py` 406/400、`event_store.py` 692/663、`reducers.py` 509/484。T1070 先记录、再以 TDD 抽离 T1069 新逻辑，不提升阈值。
- T1070 完成：拒绝事实记录、Journal 载荷构造、共用拒绝契约与 EventStore 批次校验均移入职责模块，旧 CLI 导入路径保持兼容；行数门槛未调。T1070 快照全量 `3267 passed/1 skipped`、覆盖率 90%、Ruff、272 文件 mypy、静默异常/死导入/行数/收集门禁通过；定向 `215 passed`；关键恢复 E2E `20/20`、v5.8 语义映射 `20/20`。
- T1071 最新全量 `3268 passed/1 skipped`、覆盖率 90%，测试收集 3269 项；通过 `169` 项 Setup/Host/CLI 定向回归，R01–R20 与 v5.8 场景映射 `20/20`。README 与 `pyproject.toml` 权威基线现为 `3268/1`。
- T1070 源码包 Build `5.8.0-rc.5+sha256.569ea42f901773c2`（SHA-256 `569ea42f901773c2c7d9e8085636f882d76b18b1926bf02e6b076ee76edf3d69`）的 Codex 与 Claude Code archive smoke 均通过。报告明确 `product_install: not_run`，不得算真实产品安装或 L3/L4；此前 T1069 候选的本机双宿主安装记录仍为旧 Build 证据。
- 测试项目 EventStore 记录 3 次 `PROJECT_SETUP_TOOLCHAIN_FAILED`，随后唯一 active Action 为 `resource_wait/PROJECT_SETUP_RETRY_EXHAUSTED`，没有 Worker 运行，故不能算 Loop L3/L4 成败。复核确认 Core 每次接收 Setup 完成后都会重探 Profile 并运行门禁：相同项目文件但门禁已通过可以恢复；只有仍失败时，文件指纹才用于阻止盲目重试。原等待提示错误地把“文件必须变化”说成重新验证的前提，且未向恢复/status 提供 `missing_capabilities`。
- T1071 完成：纠正等待提示、在 resource_wait Action 和状态摘要中返回缺失 Setup 能力及失败次数，并用状态机回归证明环境门禁失败→有界等待→外部能力恢复、项目文件指纹不变、门禁通过→原流程恢复。没有改重试上限、EventStore 事实链或测试项目业务文件。
- **T1072（仓库内与真实制品只读验收完成）**：原测试项目只读 status 暴露旧 Canonical Action 携带 T1071 前的错误建议。根因是宿主 status 映射沿用历史 `suggestion`；现仅对精确 Setup retry-exhausted 投影正确提示，恢复合同还要求 Action/stage/retry_stage/reason/required operation/no-spawn/thread id 匹配，否则不提供 resume。恢复后 Core 重查 Profile/Gates；未通过且输入未变则原 Action 等待、不增计数、不自动循环。回归覆盖旧文案 RED→GREEN、公开 CLI status/thread argv、Worker 所有权等待拒绝。全量 `3272 passed/1 skipped`、90.40%，E2E 20/20，273 源文件 mypy、Ruff 与静态子门禁通过。Build `5.8.0-rc.5+sha256.8f7d401eff9454a2` 双宿主 archive smoke 同身份通过，并经 Claude/Codex 原生安装器安装；测试项目 packaged `build-info` 身份匹配，新 Build 只读 status 显示正确建议及同 thread `resume_active_action`。项目原 Action 由 `5.8.0-rc.5+sha256.4fb5123b02a076c6` 创建，当前身份差异为 `audit_only`；未 resume、未启动 Worker、未改业务文件或 EventStore。真实业务 L3/L4、Recovery Canary、Codex Hook 信任与硬崩溃 owner 活性仍未验证。
- **T1073（本地修复与双宿主打包验证完成）**：回归发现 Setup `WAIT_RESOURCE` 的 `status.next_operation=resume_active_action` 会让宿主反复重投同一等待 Action，而 `--resume` 本身不修环境也不推进。现在等待状态不暴露自动 resume；恢复顺序是先修环境、再为同一等待 Action 提交一次 `project_setup_completed`，Core 重跑 Profile/Gates，未通过且输入不变继续等待。TDD 先红后绿；全量 `3272 passed/1 skipped`、覆盖率 90.39946%、E2E 20/20、Ruff/mypy/静态门禁通过。Build `5.8.0-rc.5+sha256.44ecf8aa50dce593` 的 Codex/Claude archive smoke 均通过并已同身份安装；测试项目 packaged status 确认 `next_operation=null`。指定的 9/28 审计报告与 reports 目录均不存在；当前测试项目状态接口仍显示旧 Action Build `4fb5123b02a076c6`、当前 Build `44ecf8aa50dce593`，`runtime_identity=mismatch/audit_only`、Setup 失败计数 3、无 Worker、无 next operation。未继续旧 Action、未改业务源码；直接 SQLite 读取受环境拒绝。真实 Hook 信任、Recovery Canary、双宿主 L3/L4 和硬崩溃 owner 活性仍未验证。
- **T1074（Loop 提示修复、全量回归及候选安装完成；真实恢复待验）**：从测试项目 prompt-log 复核，Node 依赖网络曾失败且离线缓存缺包；当前重试网络可达，但 `npm install --ignore-scripts` 明确因 `@vitejs/plugin-react@latest` 要求 Vite 8、项目声明 Vite 6 而 `ERESOLVE`。Loop 原 Setup 指引缺 peer 版本兼容约束；新增 Node/TypeScript 提示要求先核对 manifest/锁文件/设计，避免不固定的 `latest`，禁止 force bypass，冲突只能在 Setup 授权范围内有限修复，否则报告等待。新增回归先 RED 后 GREEN。全量 `3273 passed/1 skipped`、覆盖率 `90.40%`、R01–R20 `20/20`、Ruff、273 源文件 mypy、静态门禁通过；权威基线同步至 `3273/1`。Build `5.8.0-rc.5+sha256.c984ae9fb4b096ea` 的 Codex/Claude archive smoke 与原生安装同身份通过；Codex Hook activation 仍为 `not_verified`。没有使用 force、修改测试项目配置、恢复旧 Action 或改业务源码；真实宿主恢复尚未重验。
- **T1075（Loop 提示修复完成）**：明确在线无输出/超时不授权离线或网络访问；仅在设计/用户允许时做有界 registry 诊断；离线前核实锁文件依赖缓存，`ENOTCACHED` 必须报告并等待。TDD 回归与全量测试已通过；真实宿主 Setup 尚未复验。
- **T1076（完成，Action 级回归）**：EARS：While 设计声明 Vite/React/TypeScript 且 ProjectProfile 缺少 Node 工具链，when Core 编译 `project_setup_required` Action，the Action instruction shall 携带 peer 兼容、版本锁定、在线超时/离线缓存边界，防止仅 helper 单测覆盖而真实宿主收不到修复规则。新增端到端 Action regression，验证设计输入→Profile 缺口→最终 `instruction` 的真实编译路径；没有运行时行为变更。Setup 协议 51 项、文档测试 28 项、全量 `3274 passed/1 skipped`、覆盖率 90% 通过；权威基线同步为 3274/1。该回归不能替代真实宿主 Setup 复验。
- **T1077（验收设计待用户批准；没有改门槛）**：证据：`scripts/collect_product_evidence.py::_read_canary_evidence` 在单独 Canary 根的 L4 验收中，只要存在任意合法 Stop Report 就报 `CANARY_UNEXPECTED_STOP`；`tests/test_product_evidence_collector.py::test_l4_rejects_stop_report_from_separate_canary_root` 固化此合同。与此同时，Runbook 要求一次同 Action recovery 或 Coordinator repair，且不允许意外停止；BEACON 还记录恢复 Canary 要求无 Stop Report，使跨进程 native resume 无法计入，而自然 Coordinator repair 不可稳定复现。两种可行处理：A）拆成严格无停止的正常 L3 与独立恢复 Canary；恢复 Canary 只在 Stop Report 与 attempt manifest、host/build/session、Action/generation/fence 全匹配、Core 证明同一 Action 已恢复并终态、逐次费用完整时，将该报告分类为“已恢复的预期中断”，其他任何报告仍拒绝。B）维持“任何 Stop Report 都失败”，只把正常运行中自然发生的 Coordinator repair 作为恢复证据；这不改验收门槛，但不能保证可复测，也不能证明跨进程 native resume。推荐 A：分离正常闭环与恢复证据，保留两者各自的严格门槛；它改变证据分类/验收语义，未获批准前不得改 collector、Runbook、BEACON 决策或发布门禁。EARS（待批准后）：While recovery Canary 的 Stop Report 与所有身份和 attempt 证据精确绑定且同 Action 最终完成，when collector 计算恢复结果，the collector shall 只豁免该已闭合的预期中断；缺证、错绑、未恢复或普通 Canary 出现 Stop Report 时仍 shall reject。
- **T1078（完成，基于真跑证据完善 Node Profile）**：真跑项目的 `package.json` 将 `@vitejs/plugin-react` 设为 `latest`，Vite 约束为 `^6.0.0`，且没有任何受支持锁文件；实际 npm 解析后插件 peer 要求 Vite 8，导致 `ERESOLVE`。Profile 现会在安装前检测无锁文件下的 `latest/next/*/x` 依赖并产生 `node_dependency_versions_unpinned` Setup 缺口；提示宿主先核对设计与 peer 兼容性、固定版本并生成锁文件，不猜版本、不强行绕过。支持的 npm/pnpm/yarn 锁文件与固定 semver 均有控制测试。RED/GREEN 回归、120 项相关测试、全量 `3281 passed/1 skipped`、覆盖率 90%、E2E 20/20；测试项目未被修改。
- **T1079（准备真跑；启动受 Git 授权门槛阻断）**：候选 Build `5.8.0-rc.5+sha256.1dac43b7c0d9843d` 已重建、双宿主归档 smoke 通过，Claude 原生 Marketplace 卸旧装新成功；新安装插件 `build-info --expect-build-id` 回报 Build ID 与 content SHA 完全匹配。隔离副本 `/tmp/ae-t1079-project-20261012` 已建立，排除原 `.git`、`.ae-state` 与 `_scratch`，仅复制测试设计、`package.json`、styles、tests 与 Vite/TS 配置；原项目旧 Action/业务文件没有改动。全量 `3281 passed/1 skipped`、覆盖率 90%、Ruff、274 源文件 mypy、静态/规则同步通过，R01–R20 `20/20`。Runbook 要求 `git rev-parse --show-toplevel` 精确为 Canary 根；副本现在位于 `/tmp` 且未初始化 Git。用户已被问是否授权仅在此新副本 `git init`；未得到明确同意前不启动 Claude Canary。9/28 audit 文件与目录缺失，prompt-log 仅能佐证当时发出的 Setup 合同，不能冒充命令原始输出。Claude 真跑若获准，重点验证 T1078 Profile 是否在依赖安装前发现 `@vitejs/plugin-react=latest` 无锁文件，并由 Core 控制 Setup 修复、后续阶段和最终 `TERMINAL`；不以 Voice Clone 业务代码为 Loop 工程交付。
- **本轮目标继续复核**：`git rev-parse` 证明指定 Voice Clone 目录本身是独立 Git 根，但它的 EventStore 已有旧未终态 Action，不能在不处理旧状态的情况下当作新鲜 L3 根。已检查 `.egg-info/.dist-info` 排除逻辑及回归：项目扫描、Setup 基线和 Gate 快照均排除生成元数据，单文件/目录形态和 Profile evidence 反例已有测试；未重启旧 Canary，真实构建快照修复仍未复验。要做新鲜真实 L3，必须另有不覆盖旧 EventStore 的 project state，并遵守 Runbook 的宿主 Hook 信任和独立项目根要求。
- 不重试原 Canary，不改测试项目业务代码、不伪造依赖成功。只有当真实产品运行条件和 Hook 边界具备时，再启动全新、独立的宿主 Canary。

- [x] 初始工作区与 HEAD 核对。
- [x] 架构/恢复/公开 CLI 定向基线：157 passed。
- [x] 测试收集：当前新鲜全量实际执行 `3185 passed / 1 skipped`、覆盖率 `90%`；Ruff、L2 `20/20` 均通过。未显式调整 PATH 的首次运行有 42 个 macOS Git/Xcode license 环境失败；显式选用已安装 Homebrew Git 后全量通过，未改系统设置。
- [x] T958：Codex transcript parser 从 Claude parser 模块拆分到宿主专属模块；超限模块由 522 行降至 307 行，不修改 ratchet 阈值。结构测试先 RED，parser 回归 `32 passed`；全量 `3141 passed / 1 skipped`、Ruff、259 文件 mypy、行数/单运行时/E2E 门禁通过；重建同一候选后，Codex/Claude archive smoke 均以相同 Build ID/content SHA 通过。
- [x] T959：Codex transcript 收到 token_count 但累计 token 不变时仍生成零 token、正 round-trip 的 `host_contexts`，由 Tick 写入唯一 `USAGE_RECORDED` 事实。先复现 parser 返回空 context，再验证 parser→Tick 跨层回归；定向 `43 passed`、全量 `3143 passed / 1 skipped`、覆盖率 91%。当前源码 Build `5.8.0-rc.5+sha256.1a974e405e87af95` 的双宿主 archive smoke 同身份通过。
- [x] Phase 1：T913 开始时的新鲜全量测试与质量门禁、候选构建、双宿主 archive smoke、官方本地安装和 packaged identity preflight。
- [x] Phase 2：按 v5.8 权威设计、方案 A、E2E 闭环、真实宿主 Runbook 与 Skill 对照主控权、协议/执行包、Worker 生命周期与恢复、EventStore、覆盖门禁、发布验收；逐层证据和缺口写入 `2026-10-03-design-implementation-gap-matrix.md`。该矩阵明确区分仓库自动化证据与真实宿主未证，不宣称逐函数审计。
- [x] Phase 3（仓库内恢复规则已验证）：T927–T932 收口 owner/Worker 终态、双宿主观察、TTL 安全语义和状态诊断；T933 绑定 Stop Report 的 owner 终止证明与租约宿主平台，跨平台相同 session id 反例由 fail-open 修为 fail-closed。仍有独立硬崩溃缺口：无 Stop Report 时没有可靠 owner liveness 证明，保持 WAIT_RESOURCE；TTL 不能单独授权重跑。
- [x] Phase 4（本地 L2 场景与维度映射及 §14 产物断言）：R01–R20 场景门禁 `20/20`（34 节点）；T956 五类产物审计扩展至 R19/R20。R19 公开进程退出/恢复回放核验 HostProcessExit Stop Report、原 Worker outcome、同一 active Action 与无伪造 Result；StopFailure Hook 仍不作 owner 终止证明。R20 让 Codex/Claude 各自经公开 init→finalize→validate→tick，核验 causation、Journal、ExecutionControl、EventStore 与下一 Action 等价。真实双宿主和 Loop Recovery Canary 属于 Phase 5，不能由 L2 场景覆盖替代。
- [x] T1010 本地结构拆分：4 个模块均回到原记录行数上限内，未改阈值；全量 `3185 passed/1 skipped`、覆盖率 90%、Ruff、静默异常、F401、行数门禁、元数据校验及 R01–R20（20/20）通过。`make check-gate` 仍因 Apple make/Xcode license 退出 69，子门禁已分别运行通过。
- [ ] Phase 5：T1009 的 `WORKER_OBSERVATION_MISMATCH` 与 T1011 的 `HOST_SESSION_ID_MISMATCH` 均保留为历史失败证据。后续 T1012–T1038 已逐步补齐宿主身份、Worker 观察、恢复、安装和公开 CLI 重放回归；截至本轮，本地全量 `3226 passed/1 skipped`、覆盖率 90%、R01–R20 `20/20`、Ruff 和 264 文件 mypy 通过。真实 Codex Hook 激活仍未验证，双宿主 L3/L4 与 Loop Recovery Canary 均未通过。当前恢复验收合同有冲突：`native_outcome_resume` 需要宿主退出，但验收器将 Stop Report 计为意外停止；Coordinator repair 又要求自然发生，无法保证可重复。未经用户批准不得改验收语义；先在本地明确可审计且不放宽安全边界的恢复场景，再决定是否进行新鲜真跑。L4 必须验证 Loop 自身，不得使用 Voice Clone Gate。
- [x] T1010：将 4 个超限 Python 模块按单一职责拆分，保持 CLI/Hook/Setup 行为和既有公开 API 不变；测试基线同步到 3185，未提高 `MAX_LINES` 或 `LINE_DEBT`。EARS：While 当前源码超过记录的行数债务上限，when 只抽取职责清晰的实现且保留兼容转接，the Loop shall 保持既有运行结果、全量测试与覆盖率门槛，并通过行数门禁；when 候选仍缺真实 Hook/宿主证据，发布状态 shall remain incomplete。真实宿主 L3/L4 仍单独未完成。
- [ ] Phase 6：最终完成审计；对齐最终 Build、D54/D56 裁决及双宿主 L3/L4 证据。依赖 Phase 5，当前不满足关闭条件。

T1014（本地实现完成，真实 pending 路径仍待 Canary）：按 D80 暂存非业务停止回执，并只在 session、Build、Action、generation、Host fence、唯一 native handle 映射和 Worker fence 全匹配时回写现有 observation；重复幂等，冲突/过期/歧义 fail-closed。定向 19 项及本地质量门禁通过。T1016 确认真实 Claude Worker 完成观察可落盘，但未产生 pending artifact，且 Developer 原生结果失配导致 Canary 未到 TERMINAL；不把它当作新分支验收。

T1017（本地守门修复完成，待候选包和新鲜 Canary）：T1016 的 Agent 原生回包是普通说明文字，不能作为可验证业务结果；同一 Developer Action 随后再次出现 Worker 句柄并重用 g1 native-result 路径，存在覆盖首份原生证据的风险。新增守门：当当前 invocation 已有 Action-scoped native result 或 worker observation 时，拒绝再次启动该 Worker；路径解析/读取异常 fail-closed；其他并行 Worker 不受影响。测试先失败后通过；相关守门/Hook/装配器测试 `203 passed`，串行全量 `3191 passed, 1 skipped`，R01–R20 `20/20`，Ruff 和两文件 mypy 通过。T1016 后续改写过 Worker 私有产物，因此其原始内容无法还原；不重启旧 Canary。尚未重建并安装本轮候选，也尚未验证真实 Hook 拦截或真实 TERMINAL；Codex Hooks 仍待用户在 `/hooks` 审核。

T1018（Hook 本地与真实 Claude 拦截已验证；L3 未通过）：T1017 在 gap_scan 将 OutcomeJournal 标为 `repairable=false` 后，Coordinator 仍反复驱动同一 Action，最后由 300 秒 idle 规则停止。T1018 增加 Hook 守门与回归测试：不可修 Action 拒绝 finalize/validate/tick/resume，只读 status 和可修状态放行；拒绝计入外层有界熔断。全量 `3198 passed, 1 skipped`、R01–R20 `20/20`、Ruff、指定文件 mypy、静态检查通过。候选 Build `5.8.0-rc.5+sha256.49797fed0bdad094` 双宿主 archive smoke 通过，Claude 已卸旧重装。新鲜 T1018 Canary 到 Developer，Action 的 journal 因 `DEVELOPER_SCOPE_VIOLATION` 在第 3 次拒绝后不可修；在此前多次正常驱动后，Coordinator 又尝试一次 `--tick`，真实 PreToolUse Hook 返回“结果修复次数用完”并阻断该工具调用，证明 T1018 守门生效。Claude 随后正常结束，但仍留 `CONTINUE` lease；Stop Report=`HOST_RUNTIME_PROTOCOL_ERROR`、`lease_cleared=false`，Core 保留 active Developer Action，未到 TERMINAL，故 L3 不通过且不计成功；不恢复该 Action。下一步 T1019 排查宿主在 Hook 拒绝后正常结束却留下 `CONTINUE` 的边界处理，需保持 Action 不变并给出有界可恢复结论。Codex Hooks 仍待用户在 `/hooks` 审核。

T1019（真实 Claude Canary，未达 L3）：新测试根的 Build Identity 与运行时 import origin 匹配候选；Architect/Worker file_targets 一致，业务实现与 7 项测试完成。但外部 `gsd-workflow-guard.js` 阻断 Worker native-result 回写，Core 进入 `WAIT_RESOURCE / OWNER_SESSION_OWNERSHIP_UNCERTAIN`。宿主退出后租约被清理而没有匹配 owner 终止 Stop Report，故不能证明 owner 已结束，也不能安全恢复；未到 `TERMINAL`，不计 L3、不恢复旧 Action。费用约 $41.11。此结果暴露 T1020 收尾缺口，不应通过移除用户 Hook 或放宽恢复门槛规避。

T1020（仓库修复进行中）：当同一宿主会话在非终态 `WAIT_RESOURCE` 收到匹配 `SessionEnd` 时，先写入绑定 Action/session/build/generation/fencing 的 Stop Report，再清理租约；owner 终止证明可识别该报告，但恢复仍必须服从 Core 的 `CONTINUE` 门槛。已新增回归并先红后绿；`test_host_stop_report.py` 与 `test_host_process_exit.py` 共 62 项通过，Hook/owner-worker 恢复定向测试 130 项通过。下一步跑全量及覆盖率/静态门禁、打候选包验证，然后只在全新测试根做 Claude Canary；任何缺 owner 或 Worker 证明仍 fail-closed。Codex Hooks 仍待用户 `/hooks` 审核。

T1021（本地修复与退出报告真机验证通过，L3 未通过）：T1020 Canary 发现 `WAIT_RESOURCE` 映射时 lease 被提前清除。修复映射层为 WAIT_RESOURCE 保存当前 Action/session 的可停止 lease；ProcessExit 即使收到 `--preserve-lease`，也只对确实需要连续执行的 CONTINUE 保留租约，其他非终态退出均记录报告后清理。新增映射与 auto-resume 退出回归均先红后绿；全量 `3201 passed/1 skipped`、覆盖率 90%、R01–R20 `20/20`、Ruff、263 文件 mypy、静态门禁通过。Build `5.8.0-rc.5+sha256.006e3cac5762f0fb` 双宿主 archive smoke 通过，Claude 卸旧装新，当前只安装该版本。全新 Claude Canary 实际生成身份匹配的 `HostProcessExit` Stop Report，独立 owner 终止校验为 true，证明退出报告修复接入宿主；但 Architect Worker attestation 失败，Core 仍有 active Action，未到 `TERMINAL`，不计 L3、不恢复。费用 $13.846（登录探针另约 $0.212）。注意本轮真实报告的 disposition 是 CONTINUE；WAIT_RESOURCE 映射保留租约分支目前只有本地回归证明。下一步定位原生 Worker 结果到 outcome attestation 的真实交接失败，修复后再用全新根 Canary；不得恢复旧 Action、移除外部 Hook 或人工补写结果。

T1022（新鲜 Claude Canary，未达 L3）：复用已安装 Build `5.8.0-rc.5+sha256.006e3cac5762f0fb`，独立测试根与同一业务规格。Architect Worker 回执为四字段私有 artifact，原生回包仅一个可解析 JSON，Core 接受架构计划；Developer 曾报告 12 项测试通过。随后同一 Developer Action 重复驱动并调用 g2 回写，返回 `OUTCOMES_CONFLICT:developer-0`；当前 Action 转为 `WAIT_RESOURCE / OWNER_SESSION_OWNERSHIP_UNCERTAIN`。两段宿主均正常退出，Stop Report 为 `CONTINUE / HOST_RUNTIME_PROTOCOL_ERROR` 且 `lease_cleared=false`；外层只按已配置策略恢复 1 次，之后停止。只读状态仍有 active Developer Action，未到 TERMINAL、不计 L3、不恢复。费用两段合计 $52.319（认证探针另 $0.212）。下一步只读审计同 Action 多 Worker/Outcome 因果链及 CONTINUE 租约退出证明，先补本地回归与源码修复，再另建全新 Canary；不改用户 Hook、不人工写 Outcome/Result。

T1023（新鲜 Claude Canary，未达 L3）：Build `5.8.0-rc.5+sha256.47e740656a2dbae1`。同 Action 的合法 g1 私有 outcome/native result 在 `protocol_failed` journal 后被保留并接受；未观察到 Developer g2 或 `OUTCOMES_CONFLICT`，证明 T1023 代际修复在真机路径生效。但后续仍重复发出 Developer Action，宿主最终 `HOST_PROTOCOL_RETRY_EXHAUSTED`；Stop Report=`CONTINUE`、`lease_cleared=false`，active Action 保留，未到 TERMINAL、不计 L3、不恢复。下一步只读追踪重复 Action 的 EventStore 因果链与有界重试触发点，再做针对性本地回归；不恢复本 Canary、不改用户 Hook、不手工补 outcome/result。

T1024（本地修复进行中）：T1023 EventStore 显示 Developer 结果已接受、测试 Gate 通过，但 `lint`/`type_check` 因 ProjectProfile 未声明命令被记为 required gate failure；后续同 Tick Developer Action 的 feedback 一直重复这两个原因，直至宿主有界协议拒绝上限退出。Project Setup 阶段已把未声明可选质量命令标记为 `not_applicable`，与 Developer 阶段行为不一致。EARS：While ProjectProfile 未声明可选 lint/type_check/build 命令且必需测试门禁通过，when Developer Gate 执行，the Loop shall 将未声明的可选门禁标记为 `not_applicable`，不得因其重派同一批次；显式配置的命令仍须实际执行并通过。先在 `TickGateRunner` 增加 RED/GREEN 回归，之后跑阶段/端到端本地测试；旧 Canary 不恢复。

T1041（本地实现、全量质量门禁及双宿主 archive smoke/本机安装完成；真实 L3 未通过）：允许纯测试/契约测试批次以空 `files_changed` 通过 GitDiffExists，但实现任务仍要求真实 diff，后续 Core Gate 不变。源码全量 `3229 passed/1 skipped`、覆盖率 90%、R01–R20 `20/20`、Ruff、264 文件 mypy 通过；Build `5.8.0-rc.5+sha256.8f1928c2c3efa546` 双宿主 archive smoke 与本机安装通过。新鲜 Claude Canary 到 Architect 后读了 Worker prompt，Hook 拒绝，外层 watchdog 将同一日志事件重复计数并停止；实际只观察到一次拒绝。旧 Action 保留且不恢复，不计 L3。

T1042（本地 watchdog 计数修复完成，待新 Build 与一次新鲜 Canary）：每条 JSONL 记录中相同拒绝标记只计一次；不同记录仍分别计数，达到配置阈值仍有限熔断。回归先红后绿；watchdog 与宿主退出相关测试 `86 passed`，Ruff 和 watchdog 单文件 mypy 通过。未改熔断阈值、恢复规则或 Action 状态。旧 T1041 Build 不含修复；下一步按 Runbook 构建候选并在全新根执行一次有界 Claude Canary，失败则保存证据并停止，不恢复旧 Action、不重复同提示词真跑。

T1043（本地 native-result 修复完成，候选包/宿主复验待做）：T1042 真跑的 Claude Agent 返回文本由有效 Architect JSON 与附加 `<result>{"status":"completed","summary":"…"}</result>` 组成；原 parser 正确拒绝任意多顶层 JSON，导致 Worker outcome 未生成。仅剥离结尾、JSON 恰含 `status/summary`、status 与宿主观察一致且 summary 非空的 Claude 注释；其他歧义仍拒绝。先 RED 后 GREEN，Worker evidence、execution assembler、Claude Hook 定向测试 `145 passed`；Ruff 和 watchdog/worker-evidence 两文件 mypy 通过。未恢复旧 Action，不把该次 Canary 计作 L3；新候选与新鲜真实宿主验证仍待完成。

T1043 状态更新（2026-10-06）：上文 T1043 的“候选待做”状态已过期。全量测试 `3232 passed/1 skipped`、覆盖率 90%；Build `5.8.0-rc.5+sha256.9f5f017653b77338` 双宿主 archive smoke 与本机安装通过。新 Build 的真实宿主复验仍待做；T1042 Canary 使用 `$19.16111425`，未到 TERMINAL，旧 Action 不恢复。下一次真跑须用新测试根和不同 fixture，限一次。

T1044（本地修复与门禁完成）：Build `5.8.0-rc.5+sha256.9f5f017653b77338` 的 Claude 真跑完成 Architect→Developer→Critic，Core 到 `done/APPROVE`，但 L3 证据采集失败 `CANARY_RECOVERY_NOT_UNIQUE`。两个已接受的 Developer Outcome Journal 都有一条 `DEVELOPER_SCOPE_VIOLATION` 恢复：B1 超范围提前创建测试文件，B2 因修实现却只允许改测试文件。根因是 `architect_validation.validate_architect_obligations` 反向允许实现先于测试，且未校验任务依赖方向。已加回归并修正校验：测试必须先于或同批对应实现，实现必须依赖测试；独立契约测试仍可提前。定向 87 项、Critic 回归 1 项、Ruff/mypy 通过。全量 `3234 passed/1 skipped`、覆盖率 90%；BEACON 超行数问题修复后结构门禁通过。此次费用约 `$34.32`；现场 `/tmp/ae-l3-t1043.aX1isF` 保留，不续跑或改写事实。Codex L3 仍待用户在 `/hooks` 审核信任后另建根验收。

T1045（真实 Claude 单次运行，L3 未通过）：新 Build `5.8.0-rc.5+sha256.48e212e1cd7dfeba` 的双宿主 archive smoke、安装和安装清单身份核对通过；针对 9 月 28 日报告的恢复链定向 `149 passed`。Claude Code 使用 MiniMax 模型标识执行 75 turns，$18.178；仅完成 Project Setup 并停在 `design_structure_preflight`，未进入 Developer。自动化 collector 因我未把首次 Action 前 `build-info --expect-build-id` 的原始 JSON 保存到项目状态目录，按 `RUNTIME_PREFLIGHT_MISSING` 拒绝；不补造、不重跑。对原项目执行一次只读 status 后，当前文档摘要变化产生 `StateConflictDetected` 状态协调 Gate；后续恢复返回 `STATE_RECOVERY_INVALID/ACTION_SNAPSHOT_CONTENT_MISMATCH`，旧项目保留、不续跑。现场 `/tmp/ae-l3-t1045-claude.zvJrQ8` 留作只读证据。

T1046（本地修复及双宿主包验收完成）：现场 EventStore 的 sequence 29 是 `ActionIssued(gap_scan/design_structure_preflight)`；sequence 30 的 `StateConflictDetected` 持久化状态协调 Gate 快照，却未带 Gate envelope，恢复器因此报 `ACTION_SNAPSHOT_CONTENT_MISMATCH`。新增恢复回归先 RED，再令两条 Gate 写入路径把完整 `gate_action` 放入对应事件；恢复器核对 Action envelope、Gate 类型/ID 与 `gate_message_id`，普通 Action snapshot 防篡改拒绝不变。定向 `116 passed`、全量 `3236 passed/1 skipped`、覆盖率 90%、Ruff、3 文件 mypy 通过。Build `5.8.0-rc.5+sha256.c0c86875eb036fe3` 的 Codex/Claude archive smoke 与本机安装均通过；Codex Hook 未验证启用。

T1047（Claude 真机尝试停在用户 Gate，不计 L3）：新测试根 `/tmp/ae-t1046-claude.IZEqkV` 已核对独立 Git 根、Build Identity 原始 JSON 与 Claude 登录/模型探测；宿主运行 1 次、单次费用 `$6.06062125`、exit 0，正常返回 `design_structure_preflight` Gate，要求补齐 H2/H3 结构后重新初始化或终止。没有启动 Worker/进入 Architect→Developer→Critic，不满足 L3；没有自动续跑、手工伪造结果或改写 EventStore，原始 stream、attempt manifest、Stop Report 和目录均保留。当前需用户选择是否只在该临时 Canary 中补设计章节并重新初始化；不续旧 T1045 项目。

T1048（Claude 真机已结束，未通过 L3）：新项目 `/tmp/ae-t1048-claude.RVclO8` 的首个 Setup Action 因缺 test argv、smoke 越界导入停在 `WAIT_RESOURCE/PROJECT_SETUP_RETRY_EXHAUSTED`，原始日志与 Stop Report 保留。按 Core 提示仅修复临时项目配置后启动一次新宿主调用；Setup 完成，Loop 到 `LoopCompleted`，Architect/Developer/Critic 产物生成，项目 unittest 4/4 通过。续跑日志成本 `$11.805579`；首次宿主 `$24.868055`，另有两次认证探针，各 `$0.211535`。此结果不计 L3：需人工修正输入且项目含先前 Stop Report，不满足一条命令无人工续接；官方 collector 返回 `USAGE_MISSING`。只读 EventStore 核对确认该项目有 0 条 `UsageRecorded`，根因方向是本轮未启用默认关闭的 `AE_TOKEN_TRACKING`，而不是多段 `--host-output`；初次说明已纠正。没有拼接或改写原始证据；不再续跑该目录。T1047 Gate 与证据不变。下一次验收须用全新根，首跑前预置并本地验证 test argv/smoke/venv，显式启用用量记录，并先检查恢复/Stop Report 验收条件，再执行一次有界 Claude Canary。

T1049（验收前置配置缺口已修复）：T1048 collector 因项目 EventStore 无 `UsageRecorded` 返回 `USAGE_MISSING`；根因是测试项目未启用默认关闭的 Token tracking。真实宿主 Runbook 现要求在两个 Canary 根的 `ae.toml` 启用 `[observability] token-tracking = "1"`，并提示进程环境变量覆盖优先级；禁止用宿主总费用或手写事实补造 Loop 用量。契约测试先 RED 后 GREEN；Runbook、项目配置 wiring 定向共 5 项通过。未改用户全局配置或生产运行默认值。

T1050（行数 Ratchet 第一模块拆分完成）：当前扫描复现 `worker_evidence.py` 433/400，且该文件同时承载 evidence 值对象/代际校验与原生结果解析。以结构测试先 RED 锁定唯一解析模块，再将原生 JSON/Claude 尾部注释解析迁至 `worker_native_result_parser.py`；`worker_evidence.py` 保留值对象与绑定职责并作为现有兼容入口重导出同一函数对象。未改变解析、身份校验、修复或 fail-closed 规则。解析/恢复/装配定向 `161 passed`；Ruff、两文件 mypy 通过；全量 `3237 passed/1 skipped`、覆盖率 90%。行数扫描现仅余 `dev_loop.py` 1844/1830、`action_builder.py` 1747/1729，后续逐个拆分，不调整阈值。

静态审计另发现行数 ratchet 超限：`dev_loop.py` 1844/1830、`worker_evidence.py` 433/400、`action_builder.py` 1747/1729；不得提高阈值掩盖，后续需逐模块分析职责并拆分。`source-command-audit` Skill 指定的 `audit-test-gap` 在当前 Makefile 不存在，实际只有测试收集检查；该审计流程文档存在漂移。

## 运行约束记录

仓库维护与插件运行是两类工作：D26 继续禁止把插件源码目录作为产品 `project_root`，避免运行时污染源码；它不禁止开发者按本仓库规则维护源码。Skill 的 Python Action 铁律已明确限定为“通过 Loop 执行用户项目任务”，维护 Loop 本身按 AGENTS、TDD 和本仓库测试验证，不伪造或要求 Loop 自派单。
