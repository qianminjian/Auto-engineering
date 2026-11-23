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
