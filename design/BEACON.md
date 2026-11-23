# Auto-Engineering BEACON
> 更新：2026-10-25｜T1511 真 Claude 新根到 `LoopCompleted` 但缺自然 Architect 同 Action 拒绝/修复，官方 L3 采集器报 `CANARY_RECOVERY_MISSING`；原生流还证实 Critic 事后改写私有 outcome，故不计 L3。T1512/T1513 以红绿回归修复原生 JSON 反引号丢失及已记录内容冲突的同代际成功替换；相关150项、全量3969通过/5跳过、覆盖率90.58%、check-gate34/34、Ruff/mypy303通过。T1514 同 Build `5.8.0-rc.5+sha256.1779a816141092ad` 双宿主归档冒烟及官方安装完成；CLI `/hooks` 显示插件 Hook 启用受信任，但桌面界面工具拒绝访问，真实 Codex Hook/L3 未验。Claude 旧 Build 完整 Canary 缺自然恢复，不重复同提示词碰运气；双宿主 L3/L4 未验。见 `_scratch/reports/2026-10-25-t1511-claude-terminal-evidence-gap.md` 与 `_scratch/reports/2026-10-25-t1514-build-install.md`。T1516 有界发布路径审计：静态闸门通过但当前候选真实双宿主 L3/L4 仍是 P0 发布阻断；私有结果来源证明和 L3 自然恢复证据的可重复性为 P1 风险。见 `_scratch/reports/2026-10-25-t1516-scoped-audit.md`。T1517 对照同 SHA 固定设计稿两轮真 Claude：T1499 自然 Architect 同 Action 修复但无终态，T1511 有终态但无拒绝；现行 Collector 正确拒绝，L3 同轮自然修复门禁缺可保证的重复达成路径。保持标准，调整验收定义须用户审批。见 `_scratch/reports/2026-10-25-t1517-l3-repeatability-diagnosis.md`。更新：2026-10-24｜T1507 真 Claude 新根接受 Setup→Gap Scan→Architect→Developer→Critic，Critic P1 合同缺口回 Architect；返工 Worker 写入绑定结果文件时组合 `cp && ls` 被 Hook 两次误拒，适配器有界退出75、Action保留、无终态，不计 L3。T1508 守卫只排除可证明只读的独立 `ls` 段，错误写入仍拒绝；红绿回归、全量3964通过/5跳过、覆盖率90.58%、check-gate34/34、Ruff/mypy通过。新 Build `5.8.0-rc.5+sha256.393eea1db05ebdba` 双宿主归档冒烟、卸旧安装一致；Codex Hook与真实 L3/L4 未验收。见 `_scratch/reports/2026-10-24-t1507-t1508-claude-guard.md`。T1506 修复末批 Critic 跨批次阻断误送 Developer：反例先红后绿，全量3960通过/5跳过、覆盖率90.57%、check-gate34/34、Ruff/mypy通过。新 Build `5.8.0-rc.5+sha256.eb14bf84e8c6f1b8` 双宿主归档冒烟和卸旧安装完成；Codex Hook 未验证，真实 L3/L4 未验收。见 `_scratch/reports/2026-10-24-t1506-cross-batch-routing.md`。T1505 同一 T1504 Build 已替换双宿主旧插件、安装来源一致；Codex Hook 仍未验证。新根真 Claude 已走过 Setup、Gap Scan、Architect、两次 Developer；Critic 自然拒绝后同 Action 修复并返工，返工 Developer 约19分钟无 Core Result，按反死循环纪律正常中断，Stop Report 与 lease 清理已核对；无终态、无 Architect 自然修复，不计 L3/L4，旧根不续跑。见 `_scratch/reports/2026-10-24-t1505-claude-canary.md`。目标是 Auto-Engineering Loop；Voice Clone 只作测试场地。T1503 只读诊断 T1499 超时：Developer Action 发出时 1200 秒全程限额仅余约139秒；两次原生任务分别属 Architect/Developer，非重复 Developer Worker。旧 T1427 同模型约10分26秒到终态但无自然 Architect 修复，不计 L3。建议修复跨尝试诊断后，以新空根和有界总限复验；未改变 Runbook 或旧测试现场。见 `_scratch/reports/2026-10-23-t1503-l3-timing-diagnosis.md`。T1502 修复宿主 stderr 归档失败仍返回成功：启动后归档失败现在退出75，不写成功完成回执；隔离适配器反例先红后绿、相关77项通过。源码已变，T1501 候选归档不再对应当前源码；全量与真实 L3/L4 待重验。T1501 历史源码候选 Build `5.8.0-rc.5+sha256.e8afb4e999100ff2` 的 Codex/Claude 离线归档冒烟均通过；两边 `product_install=not_run`，真实 L3/L4 仍未验收，续跑诊断缺口未修。见 `_scratch/reports/2026-10-23-t1501-candidate-smoke.md`。T1500 补齐 L4 验收拒绝路径：Core 四项检查不全，以及黄金项目 LoopCompleted 后追加非 UsageRecorded 事件，均不得通过；两项反例先红后绿，验收/采集180项与 Runbook6项通过；后续全量3958通过/5跳过、覆盖率90.57%达到90%门槛。真实双宿主 L3/L4 仍未完成。T1499 同一已安装 Build 的固定 Canary 真 Claude 到 Developer：Setup、Gap Scan、Architect 通过，Architect 一次自然拒绝后同 Action 修正接受；首轮 300 秒空闲保护触发并自动接续，最终 1200 秒总时限退出 75，Developer 未提交、原生 Worker 终态未证实，不计 L3/L4；见 `_scratch/reports/2026-10-23-t1499-claude-fixed-canary.md`。T1498 真实 Claude 跨调用接续 T1497 同一 Gap Scan 后进入 `gap_review/WAIT_USER`；Voice Clone 设计确有音频样本必填与按钮禁用条件矛盾，未代替用户选择；见 `_scratch/reports/2026-10-23-t1498-claude-cross-invocation.md`。T1497 在隔离副本接受 Project Setup，600 秒后 `HOST_PROCESS_TIMEOUT` 保留 Action。T1494 已收紧产品验收终态证据：仅可在 `LoopCompleted` 后补记 `UsageRecorded`；红绿回归，采集/验收179项通过，全量3956通过/5跳过、覆盖率90.57%、check-gate34/34。T1490–T1493完成本地代码与验证：回放绑定权威 Action，重新初始化选择保存新线程身份；Result、两种 `status` 和 `--resume` 共用恢复链，独立子进程在两处 `os._exit` 后可由新进程接续。全量 CI 3953 passed/5 skipped、覆盖率门槛通过；check-gate 34/34、恢复 E2E/场景20/20。T1496 修正真实宿主安装手册：不得把 Marketplace 暂存根放在 `/tmp`，改用安装器持久默认值；Runbook 6/6、安装器40/40。T1495 新 Build `5.8.0-rc.5+sha256.a9bef20307a0d673` 双宿主 archive smoke、持久 Marketplace 安装和缓存身份一致；归档 `_scratch/auto-engineering-t1495-release.tar.gz`。真实 L3/L4、Codex Hook、Windows/断电终态未闭环。T1408现场不计验收，指定报告缺失。详见 `_scratch/reports/2026-10-22-audit.md`。
## 导航：T920–T927 收口 lease、SessionEnd 与逐 Worker 终态；T928 增加跨 Session owner 终止证据；T929 接入两宿主 SubagentStop；T930 确认租约过期不是 owner 终止证明；T931 状态查询保留安全等待合同；T932 修正隔离测试缓存绑定；T933 要求 owner Stop Report 与原租约宿主平台一致；T934 对齐状态文档；T935 修复测试隐式依赖真实 Codex 环境；T936 复核官方宿主生命周期 API；T937/T940 验证候选包；T941 清除 Skill 中与 D78 冲突的旧 replay/import 指令；T942 验证候选；T943 统一旧 `state_patch` fail-closed 政策；T944 为 status/tick/validate 补齐 `STATE_RECOVERY_INVALID` 稳定错误投影；T945 对齐当前状态与历史制品标注；T946 复核 Codex App Server 和 Claude 跨会话状态信号，确认不足以证明硬崩溃接管安全；T947 校准方案 A 的 A008 当前状态；T948 重新验证全量测试、覆盖率与场景门禁；T949 更新测试基线并构建候选；T950 删除无调用的旧 wait attempt 计数 helper，确保次数只来自 Action-scoped wait intent；T951 为 Windows `msvcrt` lease lock 分支增加协议级回归；T952 修复 Windows `LK_LOCK` 十次重试上限，改用仅对锁竞争重试的 `LK_NBLCK`。T952 全量 `3122 passed/1 skipped`、精确覆盖率 `90.58%`，E2E `11/11`（21 项）；Ruff、257 源文件 mypy、静态子门禁通过。同一 T952 Build `5.8.0-rc.5+sha256.74d473e5781816ca` / content SHA `74d473e5781816cad0f4a626fbb2482e50f93866cab0f59925e714208d26bd9e` 的 Codex/Claude 离线 archive smoke 均通过；两边 `product_install: not_run`。`make check-gate` 受 Apple make/Xcode license 阻断。真实 Windows 多进程、硬崩溃 owner 活性、真实 L3/L4、Voice Clone、Recovery Canary 未验收。
- 当前权威设计：[`v5.8-Main-Agent-Coordinator-Recovery-Design.md`](v5.8-Main-Agent-Coordinator-Recovery-Design.md)
- 当前任务：[`IMPLEMENTATION-TRACKER.md`](IMPLEMENTATION-TRACKER.md)
- 历史与里程碑：[`BEACON-HIS.md`](BEACON-HIS.md) · [`HISTORY.md`](HISTORY.md)
## 目标与成功标准
1. 用户执行一次设计驱动命令后，产品无非预期人工介入地运行到 `TERMINAL`。
2. 定位为跨 Agent 宿主的确定性工程治理内核；宿主负责推理、工具和连续驱动。
3. 设计、缺口、任务、代码和验证使用同一稳定工程模型全程追溯。
4. Core 负责协议、状态、验证、安全和审计，Agent 不复制机器事实。
5. Claude Code 与 Codex 的独立安装制品完成等价 L4 终态后才可发布。
## 范围边界
**做：** Protocol Envelope、Event Store、Tick Kernel、StageHandler、Host SPI、
Gate/Guardrail、五层验证、审计、v5.6 兼容迁移和双宿主验收。
**不做：** Core 内调用 LLM；复制宿主 Agent Runtime；恢复退役 CLI；实现 Init Engineering 的问答、模板或脚手架；把 archive smoke 冒充真实产品安装；修改外部参考源码。
## 当前设计决策
| ID | 决策 | 状态 |
|---|---|:---:|
| D1 | Core 只做确定性治理，Agent 在 Tick 之间推理和执行工具 | ✅ |
| D2 | Host Adapter 隔离宿主差异，Core 不感知 Claude/Codex | ✅ |
| D3 | Claude/Codex 共用规则模板、Skill 协议和 `scripts/ae-run` | ✅ |
| D4 | `FeatureManifest` 是 `AE_*` 默认值唯一事实源 | ✅ |
| D5 | archive smoke 与真实 product install 分开报告 | ✅ |
| D6 | 当前资产短小可追溯，详细历史由 Git 和 `HISTORY.md` 保留 | ✅ |
| D7 | 采用双基线：v5.8.0-rc.5 是当前发布候选，v5.7.1 仅作历史对照 | ✅ |
| D8 | v5.7 采用渐进协议内核重构，不建立双内核 | ✅ |
| D9 | 事件是事实源，EngineState 是可重建投影 | ✅ |
| D10 | Prompt Contract 采用兼容式编译，不改变 Action/Result v1.1 核心语义 | ✅ |
| D11 | 多 Agent 必须逐 Worker 交付上下文并提供独立完成回执 | ✅ |
| D12 | Thread 与 ExecutionSession 分离；聊天历史、BEACON 和自动摘要不是状态事实源 | ✅ |
| D13 | 2026-08-23 的 Action-scoped Supervisor 批准范围存在争议；保留历史，由 D53-D55 取代 | ⚠️ |
| D14 | 修复计划使用 PlanPatch；完成事实不可由普通计划更新重新激活 | ✅ |
| D15 | runner 错配、零测试、空快照和证据失配全部 fail-closed | ✅ |
| D16 | Core 以 ProjectProfile 消费项目能力；本地确定性探测为默认 Provider，Init Engineering 仅是可选兼容 Provider | ✅ |
| D17 | Core 保持单 Tick；宿主按 Execution Control 在一次启动内连续驱动 | ✅ |
| D18 | Prompt/Policy 等运行时变化只在 Action 边界激活，活动 Action 不可变 | ✅ |
| D19 | 新状态事实使用显式领域事件；旧 `state_patch` 回放已由 D78 取代，当前运行不回放旧 state_patch | 已由 D78 取代（2026-10-04） |
| D20 | ActionCompiler 纯化，TickOrchestrator 按 Stage 绞杀，不建立第二内核 | ✅ |
| D21 | Legacy 兼容旧事件的 payload 适配已由 D78 取代；当前运行不回放旧 state_patch，EventStore 拒绝其写入与投影，历史记录保留且 fail-closed | 已由 D78 取代（2026-10-04） |
| D22 | Baseline、PlanPatch、contracts、obligations 只物化一次 Architecture Candidate，校验与激活共享 | ✅ |
| D23 | SemVer 表示发布版本，内容寻址 Build Identity 区分同版本的不同制品和源码 | ✅ |
| D24 | 显式设计文档与旧状态冲突时先由用户选择重新初始化或修复续作；旧状态保留审计 | ✅ |
| D25 | Gap 决策由 Core 单项持久化；batch 展示标题与多组件路由键分离；Git 仅是可选证据源 | ✅ |
| D26 | 本机产品安装使用 Codex/Claude 原生 Marketplace；运行时不依赖插件源码工作区，插件源码目录不得作为目标项目根 | ✅ |
| D27 | Host Runtime 属于插件产品层；Core 保持单 Tick，用户不承担 continue/supervisor 管理命令 | ✅ |
| D28 | Worker outcome 由宿主 Assembler 原子固化为 receipt、attestation、total proof 和 Result | ✅ |
| D29 | partial 设计权威只允许保守执行原设计；advisory 架构变化必须显式用户批准 | ✅ |
| D30 | 宿主临时交接文件按 Action identity 隔离；固定根目录文件不得跨 Tick 复用 | ✅ |
| D31 | Core 状态目录必须从宿主工作区 diff 隔离，但不得隐藏业务源码或改写用户根忽略策略 | ✅ |
| D32-D36 | Tick 后清理临时交接并有界等待；自动 Gap 决策双重重绑；已批准 Fill 保持 binding；Gate 使用独立 Result 契约 | ✅ |
| D37 | 旧 Worker 失败统一转 WAIT_RESOURCE 的规则由 D56 修订；历史保留 | ⚠️ |
| D38 | Finalizer 以 active Action 的工作文件为唯一事实源；宿主传入陈旧路径时自动续接当前文件，禁止跨 Action 误提交 | ✅ |
| D39 | 系统审计覆盖维度固定、执行 fan-out 按 Core 计算的项目规模伸缩；小项目不重复发送五份上下文 | ✅ |
| D40-D43 | ProjectProfile 以真实 Gate 证明能力且可修复失败自动续作；Canonical Action 与 compact 宿主视图分离；五类 refine 信号无损归一并强制修复映射 | ✅ |
| D44 | Gap Scan 始终输出有界可见摘要；零缺口必须逐章节可证明并自动续作，真实设计决策才进入用户确认，丢失产物不得降级为空结果 | ✅ |
| D45 | 后续唯一 P0 为单命令运行到 `TERMINAL`；局部能力只作支撑证据，L4 未通过不得关闭产品任务 | ✅ |
| D46 | 运行态设计权威由 Core 统一投影；当前 Tick 的批准必须对同 Tick 下一 Action 可见，ActionBuilder 不得独立重读静态 ledger | ✅ |
| D47 | Core 拒绝后的同 Action repair 必须复用 journal 权威 Worker outcomes；修复包只允许 Coordinator，冲突在当前 Action fail-closed 并生成 Stop Report | ✅ |
| D48 | `done/TERMINAL` 只证明 Core 收敛；必须携带 Core 验证覆盖率与未验证项，真实产品验收仍由 L4 独立证明 | ✅ |
| D49 | `remaining_recommendations` 仅可自动采用明确标注 `requires_user_approval=false` 的普通 Gap；字段缺失或绑定设计影响必须等待用户 Gate | ✅ |
| D50-D52/D71 | D50 的旧失败路由由 D56 修订；batch 仍须精确覆盖；原生返回由 Host Driver 在唯一回写边界严格解析并原子固化到私有 `outcome_path`，禁止 Coordinator 手工创造宿主事实或第二条循环 | ✅ |
| D53 | 当前主 Agent 是活跃宿主会话内唯一 Loop Coordinator；所有业务角色由独立子 Agent 执行，Python 只做确定性治理 | ✅ |
| D54 | Worker handle 只在当前宿主会话内有效；跨会话恢复只信任原子落盘 outcome，未落盘 Worker 以新执行身份安全重跑 | ✅ |
| D55 | 预算默认 soft，不因 token、费用、Action/Tick 数或时长停机；旧 Supervisor 主控路径已退役 | ✅ |
| D56 | 同时修订 D37 与 D50 的失败路由：wait 到期不是失败；明确失败只重试失败 Worker，资源/所有权不确定才 WAIT_RESOURCE；generation + fencing token 阻止迟到双写 | ✅ |
| D57-D58 | 统一 generation 绑定映射入口；EventStore 是唯一运行事实源，旧 checkpoint 仅保留历史迁移证据，禁止运行时回退或与 EventStore 拼接 | ✅ |
| D59-D65 | Tick 回滚撤销未提交命名 JSON effect；验收 artifact 由事件/回执推导 machine_claims 并交叉校验；跟踪按证据层级分层；L2 必须经过公开 CLI 轨迹；损坏 receipt/空事件流在边界稳定 fail-closed；Worker 原生事实回写随 Action 下发逐 Worker 机器模板；compact 视图不得丢失回写合同和代际身份 | ✅ |
| D66 | 当前 Action 禁止生成或消费 `subagent_prompt`；Coordinator prompt 使用内容寻址 `coordinator_prompt_ref`，Worker prompt 只通过 invocation `prompt_ref`/`native_launch_prompt` 交付；旧字段仅由显式历史迁移边界拒绝或转换 | ✅ |
| D67 | 宿主提交 Worker 失败前，CLI 必须检查当前 Action 的私有 outcome 与 native attestation；若仅缺宿主事实，先投影 `worker_attestation_pending`，不得消费失败预算或重启 Worker | ✅ |
| D68-D69 | 结果确定性校验失败属于当前 Action 的 Coordinator repair；Core/CLI 必须保持 Action identity、复用已认证 Worker outcome 并隐藏 `spawn`，不得把语义修复变成新 Worker Action；validate→tick 连续调用也必须重复投影 repair；`WAIT_RESOURCE` 是有界 yield，重复失败不得继续递增状态或写事件，修复后的有效 Result 仍可恢复原 active Action | ✅ |
| D70/D72 | Feature 配置是可选覆盖；默认值、环境变量和 `ae.toml` 是唯一读取链；旧强制配置闸门退役 | ✅ |
| D73-D77 | D73-D74：设计来源漂移只有显式 `state_reconciliation/reinitialize` 可以轮换项目级设计账本；旧账本归档保留，普通恢复与只读校验不得改写来源绑定；Developer 缺工具链/依赖失败统一进入 `WAIT_RESOURCE`，真实设计/授权选择保持 `WAIT_USER`。D75：当前 Action 的原生 Worker 结果已落盘但尚未回写共享 outcome 时，Host 投影同 Action 的 `worker_attestation_pending`，禁止消费失败预算或重新 spawn；最终事实仍只能由 `record-worker-outcome` 合并。D76：失败 Journal 存在时，非法/半成品 native artifact 不得占用新重试 generation；仅唯一 native 解析器确认可恢复的结果可复用原代。D77：项目级 thread 选择必须优先唯一未终态 thread；多个未终态必须 fail-closed，不能由最新事件、终态 thread 或 stale lease 掩盖；无未终态时才允许选择最近终态 thread 供只读 status 展示 | ✅ |
| D78 | 运行时只保留一套最新 Loop：主 Agent 是唯一 Coordinator，Python 只执行单 Tick，EngineState + EventStore/Reducer 是唯一状态与事实链；旧 Supervisor、RoundHistory/ConvergenceJudge、CheckpointManager/SQLiteCheckpointStore、LoopState、旧 Gate/Task 别名、旧 transcript fallback、legacy recovery、旧 `state_patch` 回放和重复 EventStore 兼容路径不得参与生产运行，也不得通过公共 CLI 暴露；旧记录保留并 fail-closed | ✅ |
| D79-D81 | D79：私有 Worker artifact 损坏但同一 Action 的绑定 native result 有效时，Host 进入显式 `worker_artifact_repair`，隔离原文件并由唯一 native parser 重建；不消费 Worker 失败预算、不重新 spawn、不新增循环或事实源；native 无效则 fail-closed。D80（用户已批准）：Claude `SubagentStop` 早于 `PostToolUse:Agent` 时只暂存绑定 session/Action/代际/Build/Host fence 的非业务回执；后续必须以唯一 native handle 和 Worker fence 精确关联，否则 fail-closed；不得猜测 Worker 或生成业务 outcome。D81：L4 `manual_protocol_repairs` 只统计经 `OutcomeJournal.reopen_assembly_repair` 明确记录的正式人工恢复次数；自动 Coordinator repair 不计入；损坏记录 fail-closed；该指标不代表 Loop 外直接改文件的次数 | ✅ |
- T707-T750 已补齐隔离证据、同 Action recovery、Codex 单层 `result` 原生回包、无 Git 证据、Worker liveness 观察合同、锁定解释器安装入口、Gate 的 finalize/validate/submit 合同、PlanPatch canonical batch、`complete` 状态别名、短启动合同中的共享 outcomes 禁写约束、`--native-result-stdin` 原样暂存通道、Loop 前 Build Identity 强制预检、产品 artifact 预检事实绑定、SQLite 测试连接显式关闭、Project Setup service/scope 拆分、Worker Evidence 原语、Outcome Recovery 恢复服务、Result Contract 纯策略、Worker Failure 失败事务单一归属、Python CLI 无长期 Coordinator 的架构回归、Codex/Claude/product acceptance 独立入口的仓库根解析、浏览器能力探测单一归属、EngineState 字段校验单一归属、DesignDoc 解析器单一归属、TaskOutcome 执行回执单一模型、ProgressTree 身份辅助单一模块、BatchState 编解码单一模块、Action 响应模型单一模块、Convergence 值对象单一模块、ReducerRegistry 单一模块、EventStore 编解码/schema 单一模块及 Host Action 映射编译器单一模块、Design Stage 辅助单一模块及 PlanRefine 单一模块、Result 校验/PII 入站策略/Tick 证据/Stage Action 编译/Worker 路径/Host Action 运行时与 CLI 恢复读取单一归属、旧 Action 迁移 Gate 单一归属、显式 reinitialize 的设计账本轮换单一归属；当前仍保持主 Agent 唯一协调、Python 单 Tick，旧 Supervisor/第二套循环不在运行路径。
T914/T915 建立按场景计数的 L2 门禁；T954/T955 扩至 R01–R18，T957 扩至 R19/R20。五类产物适用性与 L2 维度已覆盖 R01–R20。真实宿主、独立产品安装及 L3/L4 仍是单独发布门禁；archive smoke 不可替代。
## 待解决问题：硬崩溃且无 Stop Report 时缺少可靠 owner/Worker 终止证明，只能安全停等；不能用 TTL 或 fencing 单独授权重跑。上一候选 Claude 已到 LoopCompleted，但 L3 缺自然发生且同 Action 绑定的 Architect 修复，不能用 Critic 修复替代或人为制造。T1429 补了 Critic 首轮审计清单，尚无真实宿主验证。Codex Hook 信任、双宿主 L4、Windows、硬崩溃终态仍未验收。Release workflow 缺少真实产品验收闸门，修改属受保护 CI/CD 配置；未授权前不改。Voice Clone 仅作 Loop 测试项目。
## 当前状态快照：以文件顶部摘要为准；本节不重复维护第二份易过期的运行状态。验证过程与未完成项见 `_scratch/reports/2026-10-21-audit-followup.md`。
## 引用文件：`design/v5.8-Main-Agent-Coordinator-Recovery-Design.md` · `design/BEACON-HIS.md` · `design/v5.8-Session-Decoupling-Design.md` · `design/v5.8-Session-Decoupling-PLAN.md` · `design/incidents/2026-07-29-claude-146-tick-long-run.md` · `design/incidents/2026-08-30-architecture-audit-remediation.md` · `design/IMPLEMENTATION-TRACKER.md` · `design/HISTORY.md`
