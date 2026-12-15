# Loop 真实宿主验收定义复核（T1531）

> 2026-11-23。状态：设计建议，尚未批准或实施。产品目标是 Auto-Engineering Loop 工程本身；Voice Clone 只是测试场地。本文件不修改 BEACON 决策、现行 L3/L4 采集器或发布门槛。

## 1. 要解决的问题与当前证据

BEACON 要求用户一次发起设计驱动命令后，Loop 在 Claude Code 和 Codex 两个独立安装宿主中到达可追溯的 `TERMINAL`，然后以真实 L4 证据决定能否发布。`archive smoke`、本地 pytest 或测试项目的业务完成均不能替代它。

当前 Runbook 同时规定：①两个新项目原样使用结构有效的固定 `l3_canary_design.md`；②同一 Canary 覆盖无 H2/H3/`ae` 层次的 `design_structure_preflight` 拒绝；③不故意提交无效 Result；④同一轮自然出现 Architect 同 Action 拒绝与修复。2026-11-23 用当前解析器重新检查固定 fixture，得到 `valid=True, sections=1, reason_code=None`。因此①与②在同一未改动设计稿上互斥；③与④并非逻辑矛盾，但④取决于宿主偶发错误，无法作为可重复的成功条件。T1499 出现 Architect 修复却未终态；T1511 到终态却无该修复。现行采集器因缺④报 `CANARY_RECOVERY_MISSING`，这是按现行规则正确拒绝，不是采集器误判。

源码对应关系：`scripts/collect_product_evidence.py::_read_canary_evidence` 要求 `journal_recovery_candidates` 非空；`scripts/product_acceptance.py::evaluate_product_evidence` 再次要求 `recovery_verified=true` 且列表非空，并重读 EventStore/Outcome Journal；Runbook §4 将负向 Gate、正常轨迹和自然修复写在同一 Canary 清单。现有测试证明拒绝路径，不能证明这些要求可同时稳定满足。

另有独立发布阻断：Codex 桌面 Hook 执行未核实，双宿主真实 L3/L4 未通过，Windows 原生运行未证实，适配器自身硬崩溃后的 owner/Worker 终止证明不足。Worker 私有结果首次来源还存在“Python heredoc 改写与跨 Worker 路径误写”风险；目录独占发布原型只证明本机文件系统行为，未构成生产协议。验收定义调整不会自动消除这些缺口。

## 2. 两种可行路径与判断

| 路径 | 做法 | 优点 | 代价、风险与结论 |
|---|---|---|---|
| A：维持现行单轮门槛 | 固定设计稿的正常运行必须同时遇到负向结构 Gate 和自然 Architect 修复 | 不改代码或既有口径 | 结构 Gate 与固定有效输入互斥；自然拒绝不可稳定安排。靠反复真跑抽样会浪费费用并违反现行 Runbook。不能作为可执行的发布路径。 |
| B：分场景且每项保持硬证据 | 正常 Canary 证明双宿主终态；独立负向输入证明结构 Gate；独立真实宿主恢复场景证明同 Action 修复或有界跨进程恢复；发布验收同时要求三项 | 每项输入和预期结果可明确、可复验；不需要伪造事实或期待偶发错误；保留正常运行、错误拒绝、恢复三种能力的验证 | 改变 L3/L4 证据组合语义，需要用户批准；需实现独立根、同 Build 绑定和防拼接；恢复场景的可控触发机制尚未证明。**推荐先做只读/隔离可行性验证，再申请切换。** |

不推荐把“只要到终态就通过 L3”作为 B 的简化版：它会删掉恢复能力的产品证据。也不推荐用 Voice Clone 更复杂的设计代替固定 Canary：复杂度会增加耗时和不确定性，却不能解决证据逻辑矛盾。

## 3. 推荐 B 的目标合同（获批后才生效）

1. **正常轨迹**：两个宿主使用相同 Build、相同有效设计字节、各自全新 Git 根，通过原生入口达到 `LoopCompleted/TERMINAL`。继续要求 Architect→Developer→Critic、实际 wait、Worker 原生观察、私有 outcome/attestation/receipt、EventStore 因果链、用量、零人工协议修复和零意外停止。若自然发生任何拒绝，逐条按现有 EventStore/Journal 一致性规则验证；没有拒绝本身不判失败。
2. **结构预检**：在各宿主另一全新根，以确实缺少规定层次的测试设计触发 `design_structure_preflight`；证明启动 Worker 数为零，修正设计后使用受支持入口重新初始化。该根的事件不得拼接进正常 Canary。
3. **恢复轨迹**：各宿主另一全新根，使用同 Build 的外层测试控制器在公开协议边界**只触发一次**可定位的拒绝或预期进程中断，随后让真实宿主按 Core 返回的操作继续。前者须证明同一 Action 的 `ResultRejectionRecorded` 早于 `ResultAccepted`，Worker 证据不被重写、没有二次 spawn；后者须证明原 Stop Report、attempt、host/build/session/Action/generation/fence 精确匹配，第二次宿主会话从已落盘事实恢复并到终态。两者不是同一证明：若选后者，仍须另有公开协议的同 Action Coordinator repair 回归，不能说已验证真实宿主 Architect 修复。测试控制器不得直接改 EventStore、Journal 或私有 outcome；受控触发须在证据中标为 `controlled`，不得称为自然发生。
4. **发布组合**：接受器从三个独立项目根重读原始事实，核对同 Build、各自新根、同一宿主版本、不同 thread/Action 身份和每场景的适用规则；任一缺失、混用旧 Build、跨根引用或无凭据的 Stop Report 都拒绝。正常 Canary 的 `unexpected_stops=0` 不因恢复场景有预期 Stop Report 而放宽；恢复场景只对身份齐全且最后闭环的预期中断分类。L4 的业务终态与 Core 验证覆盖仍独立核对。

**未证明的关键点**：`scripts/ae-host-run` 现有 `--auto-resume` 只在宿主退出后依据 Core `CONTINUE`、Stop Report 和租约身份决定重启；其外部限制是总时长、空闲、拒绝次数和轮询次数，未提供“已落盘且可恢复”这一事件切点。因此不能宣称靠调超时就能稳定构造恢复场景。若只能通过故意让 Coordinator 提交错 Result，必须明确这是受控故障注入，只能证明真实宿主走过修复协议，不能冒充自然错误发生率；若当前宿主接口无法承载这种注入，就保持发布阻断并重新评估，不通过扩大超时或重复抽样凑证据。

**T1532 隔离交接证据（2026-11-23）**：新增 `tests/test_host_adapter_public_cli_handoff.py`，让假宿主通过公开 CLI 初始化 Action、记录绑定 Worker outcome，然后在 Coordinator Result 产生前正常退出。真实 `ae-host-run` 记录 HostProcessExit 并重启该假宿主；第二次 CLI 恢复仍是同一 Action/代际，`native_outcomes_ready` 且 `spawn_permitted=false`，没有第二次 ActionIssued 或已接受 Result，随后按有界次数退出 75。这证明已认证 outcome 的本地适配器交接可行。首轮诊断仅写 raw native 文件时没有恢复投影，不能把裸文件视为认证完成。该测试没有启动真正 Codex/Claude、没有自然或受控的原生宿主事件切点，也没有到终态；不能据此切换 L3/L4 门槛。

**T1533 硬崩溃边界（2026-11-23）**：隔离测试让真实适配器在假宿主仍活着时收到 SIGKILL，假宿主随后退出。新会话通过公开 CLI 恢复只得到 `OWNER_SESSION_OWNERSHIP_UNCERTAIN` 且不允许再次启动 Worker。这是正确的安全停等，不是可用于方案 B 的恢复成功场景。若要把适配器硬崩溃纳入可自动续作的产品证据，仍需原 owner 和逐 Worker 的可信终止证明；不能用锁过期或进程号消失代替。

**T1535 受控中断交接（2026-11-23）**：隔离假宿主经公开 CLI 正式记录 Worker outcome 后等待，外层测试控制器只向其专用适配器发送一次 SIGTERM。适配器用既有控制通道结束宿主并生成绑定的 `HOST_PROCESS_INTERRUPTED/HostProcessExit` Stop Report；新会话从原 Action/代际恢复，复用已认证结果且不允许再启动同一 Worker。这说明“受控中断→绑定报告→新会话接续”的本地机制可行。真实宿主能否在恰当事件切点被可靠触发、能否从该点到终态仍未证明，故不能据此批准分场景 L3/L4 切换。

**T1536 校正跨适配器方案（2026-11-23）**：上版建议“新适配器必须接回旧 Claude/Codex 原生会话”过度设计。D54 明确规定原生 Worker handle 只在当前宿主会话内有效，跨会话只信任已落盘 outcome。Claude CLI 两组独立短诊断证实：第一次 `--session-id` 成功、同 ID 再用报 `already in use`；用 `--resume` 则可接回旧对话。但 Loop 跨会话恢复的必要条件是 **新宿主会话通过 Core 接回原 Action**，不是恢复旧对话。设计驱动入口的隔离测试已证明：受控 Stop Report 后，新会话携相同设计字节调用公开 `--init --design-doc` 返回原 thread/Action；设计字节变更则进入 `state_reconciliation` Gate。普通无设计文档请求的 `--init` 会返回 `PROJECT_THREAD_ACTIVE`，需按公开提示调用 `--resume`，不得把设计驱动结论扩大到该路径。此证据仍是 L2，真实 Claude/Codex 的新宿主会话和终态未验。

| 真实宿主恢复路径 | 优点 | 代价与当前判断 |
|---|---|
| 保持原适配器存活，只让原生宿主在已记录事实后退出 | 现有同次 attempt 自动续接可复用旧宿主对话，改动少 | 尚无公开、可重复的“已记录事实”触发点；单靠超时或提示词不保证落在目标边界。 |
| 受控结束原适配器，启动全新原生宿主会话，由 Core 接续原 Action | 与 D54 一致；T1535/T1536 已证明 Stop Report、已认证 outcome 和设计驱动 `--init` 的本地交接；无需新增旧对话重连协议 | 必须以一次受控中断的绑定报告证明旧 owner 已结束，未落盘 Worker 仍须独立终态证明；还缺真实宿主事件切点、新会话实际执行及终态证据。当前优先核验此路，不改发布门槛。 |

## 4. 先后顺序与预计文件范围

1. **先证伪/证实触发机制**：只在独立测试根验证外层控制器是否能在公开协议边界触发一次可记录的恢复，并保留同 Action、同 generation 与原生 Worker 证据；没有可重复轨迹就不改验收器。
2. **再定型方案**：核对三场景是否仍满足 BEACON 的无人值守终态与双宿主等价，向用户展示完整证据和成本，获得设计/发布门槛变更批准；再更新 BEACON 和 Runbook。
3. **然后 TDD 实现**：预计修改 `scripts/collect_product_evidence.py`、`scripts/product_acceptance.py`、必要的 `scripts/canary_recovery.py`、`design/v5.8-Real-Host-Acceptance-Runbook.md` 和对应验收测试/夹具。正常轨迹去除“必须有拒绝”的断言时，必须同时新增跨根组合、错 Build、伪造/错绑恢复、意外停止、终态后事件与零 Worker 预检的拒绝回归；不得弱化现有单场景的因果、身份、用量或终态检查。
4. **最后真实验收**：同一新 Build 先做源码门禁、双宿主归档和产品安装，再分别确认 Codex Hook 真触发、两个宿主三场景事实与 L4 终态；Windows 原生、硬崩溃 owner 与 Worker 首次来源另列发布证据，未证明项继续标阻断。Voice Clone 仅用于额外 Loop 压力测试。

## 5. EARS 验收与停止条件

- While 固定有效设计稿用于正常 Canary, when 宿主到达有证据的 `TERMINAL` 且没有自然拒绝, the collector shall 保留全部终态、Worker、用量和身份校验，并只在获批的新组合语义下接受该正常场景。
- While 独立负向设计缺少规定层次, when 宿主进入 Loop, the system shall 返回 `design_structure_preflight` 且不启动 Worker；它的事实不得计入正常场景。
- While 恢复场景发生一次受控故障, when 后续宿主会话继续, the verifier shall 从原始 EventStore、Journal、Stop Report 与 attempt 重新证明同 Action/同 Build 因果链；缺任一绑定即拒绝。
- While 正常或恢复场景仍有 `WAIT_USER`、`WAIT_RESOURCE`、无终态、手工协议修复或未知 owner, when 发布验收执行, the verifier shall 保持失败，不用其他根的成功遮盖。
- While 新证据组合尚未获批或其安全触发机制未证实, when 当前候选被评估, the release process shall 继续沿用现行门槛并保持 L3/L4 未通过。

## 6. 决策结论

**应该推进 B 的可行性核验，不应该立即切换发布语义。** 它解决的是现行验收定义不可重复的问题；需要先证明恢复场景真的能通过真实宿主与公开协议，才有理由更改代码。即使获批并实现 B，Worker 来源、Codex Hook、Windows 和硬崩溃 owner 仍需独立收口。当前任务只形成可审查方案，未申报产品完成。

本次新鲜核对：设计预检、Runbook 和采集器定向测试 `100 passed`；设计资产结构测试 `9 passed`。这些测试确认当前代码与文档合同有效，未验证 B 的真实宿主触发机制，也不构成 L3/L4 通过。

### 2026-12-01 新鲜真宿主证据

同一安装候选 `5.8.0-rc.5+sha256.c53bfa10183a02ef` 的 Claude Code 标准入口在独立固定 Canary 根 `loop-t1558-claude-full` 到达 Core `done/APPROVE`，原生流末尾为 `result/success`。设计稿 SHA-256 为 `931333cbfd19954fa42db771bd35b2e9f0ff820aad843969e8a034481ced4a2f`；EventStore 有 `LoopCompleted` 1 条、`ResultAccepted` 6 条、`UsageRecorded` 6 条，没有 `ResultRejectionRecorded`。本轮独立重跑 `uv run pytest -q` 为 30/30，Ruff、mypy 和 `uv build` 也通过。当前 L3 采集器返回 `CANARY_RECOVERY_MISSING`，失败摘要已落在 `.local/loop-t1558-evidence/claude-l3-failure.json`，未生成通过 artifact。此证据再次证明自然修复不是正常终态的必然事实；它支持分场景评审，不构成修改现行门槛的批准。Codex CLI 同候选诊断尚停在 `WORKER_OWNERSHIP_UNCERTAIN`，桌面 Hook 与双宿主 L3/L4 仍未通过。

## 7. 待批准的精确验收合同（草案，不改变当前门槛）

**选择**：推荐 B，保留旧单场景证据版本及其严格判定；新版只接受同一候选、同一宿主的三份独立原始证据合验。A 继续要求固定有效设计同轮触发无结构 Gate，并以偶发 Architect 错误作为正常成功条件，已被输入结构与 T1558 真宿主事实否定，不能靠重复抽样解决。

| 场景 | 固定输入与项目根 | 必须从原始事实证明 | 失败判定 |
|---|---|---|---|
| 正常运行 | 每宿主一个全新独立 Git 根，`design.md` 原样复制 `tests/fixtures/golden/l3_canary_design.md`；设计摘要与候选一同记录 | 标准宿主入口、安装 Build、Setup→Gap Scan→Architect→Developer→Critic→`TERMINAL`、当前 Action 的原生 Worker/wait/结果/回执、EventStore 因果链、用量及设计要求的四项验证；所有自然发生的拒绝仍须逐条校验 | 未终态、任何身份/用量/验证缺项、人工协议修复、意外停止或已发生但无法绑定的拒绝均失败；**没有自然拒绝本身不失败** |
| 结构负向 | 每宿主另一全新根，固定一份只有 H1 和正文、无 H2/H3/`ae` 层次的短设计；记录原始摘要 | 首个 `--init --design-doc` 返回 `design_structure_preflight` Gate；Gate 前 `Worker` 启动与 `ResultAccepted` 均为零。若测试修正文档，保留原摘要及 Gate 后重入记录，不能把修正后的运行并入正常根 | 未触发指定 Gate、提前启动 Worker、手改状态或把该根充当正常终态均失败 |
| 受控恢复 | 每宿主第三个全新根，固定有效设计稿；控制器只在 Architect outcome 和宿主来源回执已正式落盘的公开切点中断一次原宿主；第二次运行使用同一候选 | 原 attempt 与退出报告、owner 终止、Action/thread/generation/fence/Build、outcome 摘要和第二次宿主开始回执逐项匹配；同一 Architect Worker 不再 spawn，已记 outcome 只接受一次，最终到 `TERMINAL`；中断明确标注 `controlled` | 切点前 Worker 未终态、缺正式 Stop Report、身份或摘要错绑、第二次启动同 Worker、仅到 `WAIT_RESOURCE`/未终态均失败 |

**恢复能力的边界**：受控进程中断证明“已记录结果可跨会话接续”，不证明“错误的 Architect Coordinator Result 被 Core 拒绝后修复”。后者继续由公开 CLI 的同 Action 回归独立证明；若未来声称真实宿主也具备该能力，须另提供真实拒绝→接受事件链，不能把受控 Stop Report 改名冒充。T1541 的 Claude 现场只到中途；后续 T1543 的独立旧 Build Claude 根已有 `LoopCompleted` 与一次受控 Architect 中断后接续终态（项目 EventStore 只读复核），证明该宿主触发路径可行，但不能代替当前候选、Codex 或新版三场景完整验收。

**组合与版本**：新版 artifact 须使用新的证据版本；每个场景记录 `scenario`、宿主、Build ID、候选 archive SHA-256、规范化项目根、设计 SHA-256、thread/Action、原始 EventStore/宿主流/Stop Report/回执路径与内容摘要。验证器从三个根重读原始事实，不接受只含 `pass` 的汇总 JSON；三根真实路径、Git 根和 thread 必须互异，符号链接别名、跨根引用、跨宿主、跨 Build、旧版本证据或事后修改的字节一律拒绝。旧版 artifact 继续按旧版规则验证，不能用旧成功记录填新版缺项。L4 仍使用另一个独立黄金项目根，执行自身完整业务与验证门禁；所有适用场景齐全后才可讨论发布。

**Codex 桌面来源合同补充（2026-12-07）**：新版来源预核验的 Codex 场景当前明确标记为 `codex-cli-jsonl`，只证明 CLI。按 [Codex 官方 Hooks 输入合同](https://learn.chatgpt.com/docs/hooks)，`SessionStart.source` 仅是 `startup/resume/clear/compact/fork`，通用字段为 `session_id`、`transcript_path`、`cwd`、`hook_event_name`、`model` 等；文档没有承诺桌面/CLI 来源字段。故 Hook 原始事件可证明一次 Hook 被调用及其会话身份，却不能单独证明该会话来自桌面。正式桌面验收须同时具备：①从桌面标准入口实际发起的会话，其来源由独立于项目可写文件和 Hook 输入的宿主记录确认；②该会话的原生身份与 Hook `SessionStart`、后续同 Action 的 `PreToolUse/PostToolUse/SubagentStop` 原始事件可关联；③事件与安装 Build、项目根、Worker 观察及场景原始事实一致。缺少任一项，或只有清单自报 `surface=desktop`、CLI JSONL、安装器 `hook_activation=not_verified`，均保持桌面未验证。当前公开 Hook 载荷不足以定义可信桌面证明文件的完整格式；须先拿到桌面入口的真实宿主记录并核对其稳定字段，再给正式接受器增加正例。不得臆造 `source=desktop` 或以 Hook `session_id` 猜测入口。

**实施范围与顺序**：获准后先给采集器、验收器及 Runbook 写正反合同测试，再修改 `scripts/collect_product_evidence.py`、`scripts/product_acceptance.py`、必要的 `scripts/canary_recovery.py` 和 `design/v5.8-Real-Host-Acceptance-Runbook.md`。重点反例包括漏场景、根别名、错候选、错宿主、Stop Report 错绑、拒绝历史被改、Worker 二次启动、终态后非法事件、用量缺失与结构 Gate 提前启动 Worker。每一项仍须由真实双宿主证据验证；实现新版解析器不自动宣布 L3/L4 通过，也不放宽发布闸门。

**EARS**：While 三场景使用互异根且持有同一候选原始证据, when 新版验收器逐根重算所有身份和因果链, the verifier shall 仅在正常终态、零 Worker 结构拒绝和受控恢复终态各自通过时接受该宿主。While 任一场景缺失、字节被改或只提交汇总字段, when 新版验收器评估, the verifier shall 返回具体缺项并拒绝发布。

### 2026-12-02 真 Codex 恢复与 wait 门槛复核

T1568/T1569 在同一固定设计的新 Git 根中使用 Codex CLI 原生会话：第一次在 Architect 结果正式落盘、Result 尚未接受的切点受控结束，取得绑定 Stop Report；第二次新会话沿原 Action 接续，出现 `ResultRejectionRecorded`（sequence 27）后 `ResultAccepted`（sequence 28），最终 `LoopCompleted`（sequence 51）。这证明真实 Codex CLI 的受控跨会话恢复可行，并额外观察到自然发生的同 Action 修复；不能等同桌面 Codex 验收。T1570 修复了采集器对已绑定纯文本 `completed` 回包的误拒，旧现场只读重采随后遇到 `CANARY_WAIT_NOT_OBSERVED`，因此仍没有 L3 通过证据。

现行 Runbook 要求至少一个 Codex Worker `wait_attempt >= 2`。实现中首次真实 wait 将次数写为 1；若首次 wait 就得到原生完成，正式观察记录仍为 `completed/1`。T1569 三个 Worker 均为此状态，采集器和独立验收器均按现行规则拒绝。该规则实际要求“至少有一次 wait 未完成并再次等待”，比文字所说的“真实 wait 已发生且最终完成”更强；正常成功轨迹无法保证出现第二次 wait。不能为凑次数延迟 Worker、篡改观察文件或反复运行抽样。

缩短第一次原生 wait 也不是当前合同下的可用取巧办法：Action 发放的 `wait_timeout_ms` 为 300000，`test_codex_pre_tool_blocks_wait_timeout_that_ignores_action_observation` 已证明 Hook 拒绝改成 30000 毫秒的调用。若将短等待作为正式受控场景，必须单独设计并批准 Action 合同与安全边界，不能由验收脚本临时覆盖。

| 选择 | 如何证明 | 利弊与判断 |
|---|---|---|
| 保留 `>= 2` | 在独立受控等待场景构造首次 wait 未完成、第二次完成；正常场景仍要求该事实 | 保留超时后继续等待的原有强证据，但正常场景仍可能因首次完成而随机失败；若不把等待场景从正常场景拆出，无法形成稳定发布路径。 |
| 将正常场景定义为 `>= 1`，另设受控等待回归 | 正常场景重读正式 `WorkerObservationRecord`、原生终态及绑定回执，要求同 Action/handle 至少一次真实 wait 后完成；独立 L2/真实宿主受控场景检验首次未完成、再次等待及预算耗尽的安全行为 | 更贴合“真实 wait 已发生”的语义且可重复；改变现行发布门槛，必须先审定受控等待证据的层级、版本与防伪规则。**推荐与三场景合同一并审批后实施。** |

待审批前保持 Runbook、采集器及验收器的 `>= 2` 原样。T1569 的真实结果只能用作差距证据，不能据此宣称 L3。获批后的验收测试须覆盖 `completed/1` 有效绑定接受、无 wait、错 Action/handle、缺捕获回执及受控再次等待；旧证据版本继续按旧门槛判定。
