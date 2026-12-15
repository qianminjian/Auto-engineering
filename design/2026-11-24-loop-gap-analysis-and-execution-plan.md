# Auto-Engineering Loop 差距评估与执行计划

> 2026-11-24｜实施中。基线为 `main` 的 `bab6356e` 加本地 T1533/T1535/T1536/T1537 测试与设计记录。目标是完善 Loop 工程。Voice Clone 仅提供独立测试目录和最终压力场景。

**目标**：从真实 Codex 和 Claude Code 各启动一次设计驱动任务，Loop 能按设计完成、在可证明的中断后接续，并以同一制品的真实证据通过发布门禁。

**架构**：沿用主 Agent 协调、原生 Worker 执行、Python 单 Tick、EventStore/Reducer 记录事实。恢复、宿主能力与发布分别在现有边界验证；有足够证据再改变协议。

**执行环境**：Python、uv、pytest、SQLite、POSIX 适配器、Codex 桌面、Claude Code CLI、GitHub Actions。Windows 原生运行与 Windows 产品安装分别验收。

## 1. 还差多少

按下列十条能力核对，**3 条已具备本地实现证据，4 条只有部分实现或部分证据，3 条缺完整交付**。这是一组有明确定义的交付条件，不能用这组数量估算代码完成百分比。最重要的发布结果目前是 **0/2 宿主具备当前候选完整 L3/L4 合格证据**；本地恢复矩阵已经是 **20/20**。目标明确但目前不可发布。

| ID | 设计要求 | 当前证据与判断 | 剩余交付 |
|---|---|---|---|
| G01 | 单一 Coordinator、单 Tick、唯一事件链（D1/D9/D17/D53/D78） | **本地已证实**。`TickKernel`、`SQLiteEventStore.commit_tick` 和宿主边界都有架构回归，禁止退役运行路径或替代协调者。 | 保持接口与架构回归，随新候选复验。 |
| G02 | 设计来源、缺口、计划、文件与验证可追溯（D14/D29/D44/D46/D73–D74） | **本地已证实**。设计来源从 CLI 到一致性检查，漂移进入 `state_reconciliation`，公开链路与设计重入测试已覆盖。 | 在 L4 用独立设计逐项对照设计 ID、任务、实际文件、验证产物。 |
| G03 | 结果校验、同 Action 修复、资源等待有界（D47/D56/D67–D69/D75–D77） | **本地已证实**。R01–R20 全过，含拒绝、恢复、代际绑定、终态与错误分流。 | 保留原断言。真实运行须补验证覆盖与未验证项，见 G08。 |
| G04 | 原生 Hook 完整加载、Worker wait/结果/停止可观察 | **部分**。桌面普通补丁确实收到 `PreToolUse` 拒绝。无法由此确认本次产品会话的 SessionStart 绑定、Worker 原生观察、PostToolUse/Stop；T1534 还有普通补丁被误拦的记录。 | 普通编辑和受保护编辑均按实际目标判断；用桌面标准入口取得完整、同 Action 的事件证据。 |
| G05 | 受控中断后接续设计驱动任务（D54/D56） | **部分**。本地 `test_host_adapter_design_reentry.py` 已把设计重入、已记录 Architect outcome、正式 Stop Report、同 Action 无二次 spawn 和一次 ResultAccepted 放在同一公开 CLI 轨迹；2026-12-03 新鲜串行复验 3/3 通过，未记录 outcome 也保持安全停等。T1568/T1569 的真实 Codex CLI 受控恢复到 `LoopCompleted`，较早 T1540 已证明 Claude CLI 可行；两者不是同一当前 Build 的双宿主完整验收，桌面 Codex 也未覆盖。 | 本地组合缺口已关闭；下一步固化同一新 Build 的双宿主真实恢复场景，逐项检查原 Action/Worker 未重复执行、原始结果和终态；桌面入口单独证明。 |
| G06 | 原协调者和未完成 Worker 的终止证明（恢复设计 §7.1/§7.5/§7.7） | **部分**。T1533 验证适配器 SIGKILL 后旧子进程退出，新 CLI 仍安全停等，不发二次启动许可。适配器活着时已有受控退出报告。 | 查明宿主能否给出跨会话权威终态。任何未确认的旧 Worker 保留等待，逐个结清之后才允许升代。 |
| G07 | 私有业务结果首次提交有来源证明（D71/D79/D80） | **部分**。Host 回写绑定路径、句柄、代际与围栏，记录后内容冲突会拒绝；T1569 的真实 Codex CLI 证明完成时绑定及跨会话复用，却没有首次写入身份与不可改写回执。macOS 独占目录原型仍不是生产协议。 | 分开证明首次正式发布和完成时原生身份；核验跨平台崩溃恢复并保护旧在途 Action，不从最终文件补造历史。 |
| G08 | 同 Build 双宿主 L3/L4 与单命令到 `TERMINAL`（D45/D48/A008） | **缺完整交付**。T1558 真 Claude 及 T1569 真 Codex CLI 各自到 `LoopCompleted`，但并非同一 Build 的完整桌面/CLI 产品验收。T1570 修复绑定纯文本结果的误拒后，Codex 旧现场仍因现行 `wait_attempt >= 2` 门槛被拒；Claude 正常终态无自然 Architect 拒绝而被拒。当前源码无双宿主 L3/L4 通过证据。 | 审定可重复的正常、负向、恢复与受控二次等待证据；按同一新 Build 跑通 Codex 桌面与 Claude，再分别跑 L4。 |
| G09 | Windows 原生运行及独立产品验收 | **缺完整交付**。本机定向检查的四项 Windows 原生测试均跳过；工作区有未提交的 Windows CI。Runbook 明确只有 macOS 产品安装签名核验路径。 | Windows CI 真跑进程和锁；若交付 Windows 产品，验证官方宿主签名与独立安装并跑真实宿主。 |
| G10 | 构建、验收与发布刚性绑定（D5/D23/D26/D45） | **缺完整交付**。GitHub `bab6356e` 的 CI 失败，两个平台在规则同步步骤停止，四个 Host contract job 在测试步骤失败。发布工作流构建并冒烟后即可创建 Release，未运行真实验收器。 | CI 恢复、独立候选字节有据可查；真实合格证据绑定发布对象，缺证即停。 |

### 证据基线与限制

- 11 月 24 日本工作区实跑 `make check-gate` 34 项通过，R01–R20 20/20。`uv run ruff check .` 和 `uv run mypy auto_engineering` 通过（303 个源码文件）。另跑 10 个定向测试文件，118 通过、4 个 Windows 原生用例跳过。全量 `3986 passed / 5 skipped`、覆盖率 `90.58%` 是 T1530 的历史记录，本轮未重跑全量。基线读 `pyproject.toml [tool.auto-engineering.baseline]`，覆盖率门槛按项目 90%。
- 远端 CI 是已完成的失败运行。已获取失败步骤，具体日志请求超时。当前已提交的 `lint-and-test` 在安装 uv 前调用 uv，是源码可见的顺序问题；另有 Host contract 失败，尚不能归为同一根因。本地未提交工作流修正顺序并加入 Windows job，不能算远端结果。[GitHub CI 运行](https://github.com/qianminjian/Auto-engineering/actions/runs/45111309547)
- `make check-gate` 有行数债务上限。当前 `tick_orchestrator.py` 3403 行、`action_builder.py` 1729 行、`execution_assembler.py` 1262 行，`scripts/product_acceptance.py` 2506 行。它们是可维护性风险；只有新增场景迫使分支交叉或同一校验被复制时，才沿这次改动边界拆分。静态扫描和全局覆盖率不能判断真宿主协议是否可靠。
- 依据包括 [BEACON](BEACON.md)、[主 Agent 与宿主恢复设计](v5.8-Main-Agent-Coordinator-Recovery-Design.md)、[五层验证规格](v5.6-Design-Loop.md)、[真实宿主 Runbook](v5.8-Real-Host-Acceptance-Runbook.md)、[T1530–T1536 记录](2026-10-27-loop-followup-tracker.md)及现有源码和测试。本轮的审计范围是目标到产品证据的关键路径，未做逐行全库审查。

## 2. 方案选择

| 方案 | 如何实施 | 优点 | 代价与判断 |
|---|---|---|---|
| A：保留现有单轮 L3 语义 | 固定有效设计正常运行，仍要求该轮自然产生 Architect 同 Action 修复。结构 Gate 另按 Runbook 中“独立执行”的文字做负向检查。 | 采集器、验收器、L3 artifact 兼容性成本低。 | 自然拒绝仍不可安排。历史上跑到终态和出现自然修复各有证据，但无法据此形成可重复的发布路径。持续重跑会产生费用与时间，也违背现有停止纪律。适合保留为诊断轨迹。 |
| B：正常、结构负向、恢复分场景，发布时合验 | 同 Build、同宿主各自完成正常终态、独立结构拒绝和独立受控恢复；L4 仍需独立黄金项目。另保留对 Coordinator 同 Action 拒绝修复的独立证明。 | 每个场景的输入、触发点和失败原因明确；可回放，可比较两宿主差异。 | 需要先证明宿主触发与接续，再走验收合同审批。必须新增防跨根、跨 Build、结果重写以及历史证据混用的校验。**建议推进。** |

不建议重建一套 Loop。现有单 Tick 和事实链有本地回归，主要缺口集中在宿主边界、证据强度及发布。推荐的方案 B 要先用一个组合回归消除 T1535/T1536 的验证断层。如果组合回归已通过，优先使用新宿主会话接回 Core；只有现有入口无法满足证据合同，才新增控制接口。Claude 本机短诊断已经证明重复 `--session-id` 会失败，`--resume` 可回到旧聊天；设计要求的恢复对象是 Loop Action 与已记录的结果，重新接回旧聊天没有被证明是产品前提。

《Runbook》§4 同时写了“结构预检独立执行”和把它列入 Canary 最低清单，应显式消除歧义。固定有效输入不能体现结构拒绝。当前采集器明确要求自然的 Architect 修复，这与结构清单歧义是两个问题。另一个必须保持的区分是：**进程中断恢复证明已记录 Worker 的接续，不能证明 Architect 的错误 Result 被拒绝并修正**。若分场景评审批准用前者作为恢复案例，仍须明确后者的独立回归和证据层级；不能以一次 SIGTERM 替换全部恢复能力。

## 3. 执行顺序与验收合同

### 阶段 0 · 固定候选与 CI 基线（0.5–1 工程日）

- [ ] 登记源码 SHA、工作区状态、uv/Python、测试基线、候选归档 SHA 和 Build ID。始终使用同一归档做一轮两宿主对照。收集报告记录精确提交；仓库里的未提交 CI 改动由工作区所有者核对归属。
- [ ] 在最新 GitHub CI 的失败 job 获取首条错误，按 runner 和宿主分别归因。获用户对 CI 变更的授权后，处理 `.github/workflows/ci.yml` 中 uv 顺序并修复已复现的 Host contract 失败。命令从工作流矩阵取，修复后须在同一新提交看到每个矩阵 job 为绿色。
- [ ] 串行运行下列本地命令。成功快照随命令、退出码、运行环境和时间一起保留。

```bash
uv run python scripts/sync_agent_instructions.py --check
uv run python scripts/check_project_metadata.py
uv run ruff check .
uv run mypy auto_engineering
make check-gate
uv run pytest tests/ --cov=auto_engineering --cov-report=term-missing --cov-fail-under=90 -q --timeout=120
```

**阶段退出条件**：本地质量门通过，已知 CI 失败有可复核归因；需要改 CI 的步骤可与阶段 1、2 的本地验证并行准备。一个 CI job 失败后以该 job 证据定位，避免用全量重跑代替定位。

**2026-12-01 本地基线**：HEAD `bab6356e88152a50c31eed1cd14d18993283245e`，工作区有未提交的 Loop 实现、测试、设计文档及既有 CI 修改；环境为 macOS、Python 3.13.13、uv 0.11.12。`sync_agent_instructions.py --check`、`check_project_metadata.py`、`ruff check .`、`mypy auto_engineering`（307 个源文件）、`make check-gate`（34/34）均退出 0；串行全量 pytest 4037 通过、5 跳过、覆盖率 90.29%，退出 0；`git diff --check` 退出 0。此为本地脏工作树基线，不能归属于 HEAD 提交或旧归档。远端 CI 已知失败仍未复验，当前修改后的候选归档、同字节安装和双宿主真验收均待后续阶段，不据此关闭阶段 0。

**T1564 候选归档补证**：同一工作树打出 `.local/loop-t1564-candidate.tar.gz`，SHA-256 `acbfb30aae0cf2379ad99e38c9b07a00fa8be4a613640fb370f0ad8d53aa57cd`，Build ID `5.8.0-rc.5+sha256.f62ed0ae07fa074c`；Claude 与 Codex 的 `install_acceptance.py` 均在此同一文件上退出 0，并报告相同摘要和 Build ID。两份报告的 `product_install.status` 均为 `not_run`；该证据只支持归档冒烟，不支持真实产品安装或 L3/L4。后续代码变更使此候选成为旧版时，重新构建并重新验收，不转借旧报告。

**T1565 安装补证**：同一 T1564 归档已通过两套官方本地安装器，均报告 `installed` 与一致 Build ID。独立 `probe_installed_plugin` 对 Codex 和 Claude 均通过，登记 schema 1.1，实际插件路径和宿主 CLI 严格签名核验成立。Codex 安装器的 `hook_activation.status=not_verified`，尚无当前候选桌面标准入口 Hook 事件和 L3/L4；这些不能由安装登记替代。

**2026-12-02 CI 新鲜只读核验**：GitHub 最新 `ci.yml` 仍是 [run 45111309547](https://github.com/qianminjian/Auto-engineering/actions/runs/45111309547)，提交 `bab6356e`，结论失败，之后没有新 CI。该 run 的 macOS Host contract 日志列出三项失败：Codex 最小 Tick 链、`uv` 安装顺序、独立双宿主矩阵。对这三项精确测试在当前本地工作树执行 `--no-cov --timeout=60`，结果 3/3 通过；此结果只证明本地未提交源码和已有工作流差异的定向行为，不能说远端已修复。`.github/workflows/ci.yml` 属受保护 CI 配置，尚未得到本轮明确授权时保持原样；待授权后再以真实远端 job 证明 Linux/macOS/Windows 矩阵。

### 阶段 1 · 补齐设计驱动恢复及真实宿主触发点（2–4 工程日）

- [x] 在 `tests/test_host_adapter_design_reentry.py` 增加组合用例，参考 `tests/host_runtime/trajectory_runner.py` 的公开轨迹与 `tests/test_host_adapter_controlled_recovery.py` 的回写顺序。让带固定设计的真实 `ae-host-run`＋假宿主经公开 CLI 完成前置 Action，一直走到 Architect Worker；记录完成事实并确认当前仍是同一 `CONTINUE` Action。对测试专属适配器中断一次，核对正式 Stop Report，再从相同设计的入口重入。核对旧 Action 的 thread/message/generation、原 outcome 摘要、`spawn_permitted=false`、前后启动次数及最终旧 Action 的 `ResultAccepted`。加入一个前置证据缺失的对照，不允许变成成功或第二次 spawn。T1537 已通过；证据层级为 L2。
- [x] 首次运行上述用例记录**真实失败原因**。若 `--init --design-doc` 和 `--resume` 的恢复投影不一致，在 `auto_engineering/cli/dev_loop.py` 与 `host_action_runtime.py` 复用既有投影；保留设计来源检查、唯一活动 thread、WAIT_USER、活动 owner 和旧 Build 的拒绝分支。组合用例在有效 Architect 产物下通过，未改生产代码；全量测试暴露测试进程继承 `SIGTERM=SIG_IGN`，已在隔离启动器恢复默认信号处理。
- [x] 评估公开状态并实现真实中断触发的只读候选。`dev-loop --status --format json` 在项目、Build、thread、Action、generation、宿主会话、lease、预期 Worker 正式结果及未接受 Coordinator Result 均一致时返回 `recovery_cutpoint.ready=true`；控制器只对自己持有的适配器句柄发一次信号，并在之后核对正式 Stop Report。缺事实、候选漂移或 Action 已推进时不补发信号。T1538 的 L2 测试与 T1540 的真 Claude 触发已验证此路径；Codex 可重复性仍单列待办。
- [ ] 在独立根完成真实双宿主受控恢复可行性试验。Claude 已在 T1540 的真实新根通过 Architect 切点、绑定 Stop Report、第二会话同 Action 接受与 `LoopCompleted`；该旧候选不计当前 L3。Codex 的 T1557 新根已通过 Setup/Gap，到 Architect 后服务端 TLS 断流，原 Worker 终态未知，保留 `WAIT_RESOURCE` 且不重复同类尝试。下一次 Codex 试验需先有可验证的服务连接恢复或桌面标准入口证据；两宿主与当前候选都具备可重复的完整证据后，再提交阶段 3 合同变更评审。

**2026-11-24 阶段事实更新**：真实 Claude 在新 Build `5.8.0-rc.5+sha256.dc42ebf322756c6b` 的独立根命中 Architect 切点，第二个原生会话接续后，原 Action 的 `ResultAccepted` 恰一次，最终 `LoopCompleted` / `done/APPROVE`；测试项目四项业务命令通过。正式 L3 采集因单运行回执合同报 `ADAPTER_RUN_RECEIPT_MISSING`，需先完成 T1541 的[多运行证据合同](2026-11-24-multi-run-product-evidence.md)并以新 Build/新根复验。Codex Hook 与真实恢复仍未验证；此事实只关闭 Claude 的可行性问题，不关闭 L3/L4。

**2026-12-02 阶段 1 更新**：T1567 新 Codex CLI 原生只读探测已完成，旧 T1557 的 TLS 断流未复现。T1568/T1569 在当前已安装候选的新根取得正式 Architect 切点、Stop Report、第二会话同 Action 接续和 `LoopCompleted`；原 Action 还自然出现一次拒绝后接受。阶段 1 的 Codex CLI 恢复可行性因此已有真实证据，桌面 Codex Hook 事件和 L3/L4 仍未证明。T1570 修复绑定纯文本原生回包的采集与复核；源码已变化，旧候选不可代替新候选验收。旧现场重采的下一个阻断是三名 Worker 都在首次真实 wait 后完成，而当前 L3 要求至少一名 Worker 等待两次；具体取舍见[验收设计评审](2026-11-23-loop-acceptance-design-review.md)。未经批准不调整该门槛，不重复真宿主抽样凑次数。

**EARS**：While 原 Action 的 Worker 正式结果已记录且退出报告绑定有效, when 新宿主用原设计启动, the Loop shall 接续同一 Action，使用原结果并且不重复启动原 Worker。While 触发事实缺失或已过期, when 控制器评估中断, the controller shall 不发出中断请求并记录原因。

```bash
uv run pytest tests/test_host_adapter_design_reentry.py tests/test_host_adapter_controlled_recovery.py tests/test_host_adapter_public_cli_handoff.py tests/test_host_adapter_hard_crash_owner.py --no-cov --timeout=60 -q
```

### 阶段 2 · 补生产保护与运行边界（5–10 工程日，部分与阶段 1 并行）

- [ ] **Hook 误拦截（G04，T1534）**。经权限策略授权后，在 `auto_engineering/host/native_launch_guard.py`、`native_launch_contract_policy.py` 统一补丁目标提取，覆盖 Add/Update/Delete/Move 的源和目标；验证项目根、真实路径及链接边界，解析含糊时拒绝。普通补丁正文引用运行路径应通过。`tests/test_native_launch_guard.py` 覆盖普通目标、有保护目标、Move、无有效头、相对/绝对路径、同会话无 Worker、租约缺失和 Worker 自有路径；`native_launch_messages.py` 给出可定位拒绝原因。若修复改变候选，重新按标准流程安装与完成桌面 Hook 验证，再跑真实 L3。
- [ ] **硬崩溃（G06）**。先用 `tests/test_host_adapter_hard_crash_owner.py` 和 `test_host_process_exit.py` 保证无证据只能等待，再做宿主能力核验。候选 A 是原生宿主跨会话权威查询，由宿主返回 owner 和逐 Worker 的终止状态；候选 B 是当前真实子进程控制器完成等待后，记录可持久化的退出事实，由恢复器和原身份核对。优先采用能提供可复查事实且保留单一协调者的路径。候选 B 可证明它直接持有的子进程，不能代替未知远端 Worker 的终态。预期代码入口 `host/process_exec.py`、`host/process_exit.py`、`host/stop_report_recovery.py`、`cli/host_worker_ownership.py`。无权威查询或控制器也被杀时，保持 WAIT_RESOURCE，明确需要的证据，不因 PID 消失、锁过期或 fence 拒绝旧回写而放行重跑。
- [ ] **首次来源（G07）**。依 [既有可行性设计](2026-10-27-worker-outcome-provenance-feasibility.md)先验证两个真实宿主是否有可靠 Worker 身份与受限写入口。若严格身份可得，优先绑定单 Worker；若仅两段式可用，准备阶段只形成候选，由可信宿主独立关联身份与原生结果后正式发布。两段式无法提供独立绑定时保持未通过。通过可行性评审后再定义版本化结果包，沿 `host/action_mapper.py` 发放合同、`execution_assembler.py` 接收、`worker_artifact_repair.py` 校验修复、`worker_artifact_inspector.py` 读取，按版本区分旧在途 Action。最小回归包括错 Worker、错代际、不同内容并发、同内容幂等、准备中断、发布后中断、目录链接、D79 修复、D80 事件乱序。目录原语仅在当前卷及目标平台证明独占和耐久后开放；平铺两文件中断或缺第一份回执时不补造来源。
- [ ] **Windows（G09）**。拿到 CI 授权后审查现有 Windows job，执行 `uv run pytest tests/test_windows_runtime.py tests/test_lease_lock.py --no-cov --timeout=60 -q`，四项目标原生用例须实际执行，保留 Windows runner 的系统和原生进程证据。产品层另按 Runbook §2 核实官方可执行文件签名、安装来源、路径及运行目录；当前 `scripts/host_cli_signature.py` 与 `scripts/product_acceptance.py` 的 macOS 约束是明确缺口。Windows 产品如纳入交付，增加 Authenticode 发布者验证和错误发布者/签名失效测试，再走真实安装和产品场景。

**EARS**：While Stop Report 或任何 Worker 终态未知, when 新会话尝试接管, the Loop shall 保持原 Action、不给新 Worker 启动许可。While 同一 Worker 代际已经正式提交, when 后续提交字节不同, the Host shall 拒绝覆盖并保全原证据。While 补丁真实目标受保护或无法安全判断, when 工具提交补丁, the Hook shall 拒绝写操作并给出可定位的原因。

### 阶段 3 · 定型分场景验收与采集器（2–4 工程日，依赖阶段 1）

- [ ] 将场景输入、判决与样例交用户审批。正常轨迹必须保持固定 `tests/fixtures/golden/l3_canary_design.md` 字节。结构拒绝用独立新根。恢复用第三个根。真实恢复场景保留中断原因、原始 attempt、正式退出报告、恢复后同 Action 的接受及终态事件。若真实宿主触发不可重复，保持旧验收，重审触发合同。
- [ ] 获批后先在 `tests/test_product_evidence_collector.py`、`tests/test_product_acceptance.py`、`tests/test_real_host_runbook_contract.py` 写正反合约。并列覆盖：三场景成功、漏场景、复制或链接别名根、错宿主/版本、混合 Build、Stop Report 错绑、拒绝历史缺失或被修改、关键 Worker 重启、终态后非法事件、文件摘要漂移、缺原生 wait 或 usage、结构 Gate 意外启动 Worker。
- [ ] 单独审定 Codex 等待门槛：正常 Worker 首次真实 wait 即完成的 `completed/1` 应按绑定观察、原生结果与回执核验；首次未完成后继续 wait 的行为保留独立受控证据。旧版本及现行 `>= 2` 判定在获批前不变，不能用重跑抽样凑第二次等待。
- [ ] 修改 `scripts/collect_product_evidence.py`、`scripts/canary_recovery.py`、`scripts/product_acceptance.py` 与 Runbook。给证据组合明确版本；旧单场景证据继续按旧规则解析，不能用旧断言通过新版发布。每个案例保存 `scenario`、host、Build ID、归档摘要、归一化项目根、thread/Action、原始证据引用与摘要。单一验证器重读各自原始事实，检查独立性和原始因果链。L4 继续独立验证设计、测试、lint、类型、构建、用量、终态和验证覆盖。

**EARS**：While 任一场景缺失、身份不一致或只提交汇总字段, when 产品验收执行, the verifier shall 拒绝通过并返回具体缺项。While 正常场景到终态且未自然出现拒绝, when 使用已获批的新合同评估, the verifier shall 仍验证正常场景全部证据，并独立要求恢复和负向场景通过。

```bash
uv run pytest tests/test_product_evidence_collector.py tests/test_product_acceptance.py tests/test_real_host_runbook_contract.py --no-cov --timeout=60 -q
```

### 阶段 4 · 同一制品双宿主真实验收（2–5 工程日，依赖阶段 2、3 的放行结果）

- [ ] 从通过质量门的一份源码，执行 `uv run python scripts/build_release.py --root . --output <新候选归档路径>`。对单一归档分别运行 `scripts/install_acceptance.py`，随后按 Runbook 用 `scripts/install_codex_local.py --archive ...` 与 `scripts/install_claude_local.py --archive ...` 登记原生安装来源，并对照完整 Build Identity。安装变动按适用授权执行。
- [ ] 在用户指定的 Voice Clone 测试目录下开新的隔离子目录，原工程保留。为 Codex / Claude 分配互异的正常、负向、恢复、L4 根。Codex 从桌面插件标准入口，核对实际 Hook 与真实 wait/原生回包；Claude 从标准插件命令启动，保留原始 stream/attempt。按批准的 Runbook 提交真实证据，使用 `scripts/collect_product_evidence.py` 采集并以 `scripts/product_acceptance.py` 双宿主合验。两宿主 L3 均过后才做 L4。固定 Canary 验证 Loop 最小纵向轨迹，Voice Clone 的业务压力场景只补充 Loop 对复杂输入的表现。
- [ ] 为每条轨迹写明退出状态与原因，核对最后一个 Action、`LoopCompleted`、各适用 Gate、设计覆盖、Worker 认证结果、用量与人工协议修复记录。验收受环境、Host 能力或合同失败阻断时，保留原根和原始证据，按根因登记；修复后从新根复验，禁止用旧包的成功填新包缺项。
- [ ] 给两宿主生成可比较的运行卡片：按阶段记录进入与离开时间、Action/Worker 数、恢复次数、用量、首个异常和终态。各记录来源标明 EventStore、宿主原始流或正式退出报告。先以首次合格轨迹建立性能参考线；后续只优化有数据支撑的空闲误判、重复上下文、证据读取或启动开销。验收硬上限与生产默认软预算分别记录。

**EARS**：While 候选已完成真实产品安装, when 两宿主各执行一次设计驱动入口, the Loop shall 无非预期人工介入地到达可审计终态；双宿主 L3/L4 均须由当前候选及其独立根证明。在 Runbook 的硬性上限内无法得到终态，就保留未完成状态与原始现场。

### 阶段 5 · 让发布流程强制验收（2–4 工程日，可提前准备接口）

T1562 实测：同一工作树间隔两秒连续运行 `build_release.py`，两份归档 SHA-256 分别为 `1ed90eea0bc13385bca63ca7bed9d2d1da06bce1588440674250b90d68edd098` 和 `3af17b642840a61ddbc9188e98716c85cce149e902c735f144c37753cd10e051`。现行发布工作流重新打包，即使源码和 Build ID 一致，也不能据此声称发布字节已通过真机验收。实施时应由可信构建流程保存候选归档，双宿主验收其原始字节；发布任务从可信来源领取这份归档并在写入 Release 前重新计算 SHA-256。若不能保证归档可传递且不可替换，保持发布阻断。

- [ ] 先在现有产品验收环境跑最终验证并形成可验证的候选证明。现有验收会重读真实根，也依赖 macOS 宿主签名与安装路径，不能直接在 Ubuntu 假定可移植。首选在独立验收环境完成复核，发布只消费经可信流程生成并可核验的验收结论；备选是由可访问原证据与真实安装环境的受管 runner 直接执行验证。两者都要绑定源码 SHA、Build ID、归档 SHA-256、证据摘要和两宿主结果。可信验收环境及证明格式由发布负责人审批；本地手写的 pass JSON 不具备权限。
- [ ] 在发布工作流变更获授权后，为 `.github/workflows/release.yml` 接入验收步骤，发布同一经验证的归档字节，并在写 Release 之前验证它。准备隔离的工作流合同用例：缺验收、错 tag/commit、错 Build 或归档摘要、验收源无授权、任一宿主缺项、旧证据版本均不能进入发布；两宿主证据齐全且内容一致才能进入原有签名清单和发布流程。完成空跑验证后再走独立的发布批准。
- [ ] 对照 G01–G10 更新证据矩阵和 Tracker，核对历史验收与当前候选的归属，保留未验证项的真实状态；将复现入口、报告位置和首个失败层留给维护者。一项没有相称的原始证据，就保留该项未关闭。

**EARS**：While 发布任务持有候选归档, when 任一宿主证据缺失或与候选字节不匹配, the release workflow shall 停在写入 GitHub Release 前。While 原始证据可复查且双宿主合验通过, when 发布任务读取验收结论, the workflow shall 只接受它绑定的归档。

## 4. 排期、风险和完成判断

| 依赖 | 优先级与承担者 | 产出 | 失败时如何处理 |
|---|---|---|---|
| 0 和 1 首先开展 | P0；Loop 维护者，CI 负责人配合 | 新鲜基线，第一条组合恢复轨迹，真宿主触发证据 | 无触发点先补可观察性，禁止用放宽验收或盲目真跑掩盖。 |
| 2 可分线准备 | P1；Host/平台维护者，用户决定权限策略 | Hook、崩溃、来源、Windows 的正反测试与原始记录 | 权限策略待批时继续做本地复现和独立能力验证。缺权威终止证据时保持等待。 |
| 3→4 串联 | P0；验收负责人、两宿主操作者 | 已审定的证据合同，同一候选双宿主真验收 | 先定位到 Core、宿主、证据或环境，记录唯一下一步。无明确修复依据不重开旧案例。 |
| 5 联调后收口 | P0；CI/发布负责人 | 可信证据到发布归档的强制联系 | 无可验证证据或复验环境即保持发布阻断。 |

粗估 **14–28 工程日**，包含本地回归、产品运行与验证，不包括审批等待、外部宿主能力缺失或平台签名取证时间。首个里程碑是阶段 1 的组合测试和真实触发可行性。若证实当前宿主无法提供跨会话逐 Worker 终态或可靠提交身份，应当以能力缺口和可证明的等待行为交付评审，由用户决定支持范围或新增能力；这类边界不按固定工期承诺关闭。

| 运行结果 | 下一步 |
|---|---|
| `CONTINUE` 且原 owner/lease 匹配 | 由当前宿主按现有合同推进；外部观察超时先查原进程句柄。 |
| `WAIT_USER` | 展示原决策 Gate 和必要信息，等用户选择。 |
| `WAIT_RESOURCE` | 保留 Action，等待对应能力或所有权证明；证据未变时不反复调用恢复。 |
| `ERROR` 或硬上限 | 保存首个错误及原始事实。在新的隔离根验证已定位的修复。 |
| `TERMINAL` | 读回终态和验证覆盖，通过该场景采集器后再参与产品合验。 |

**完成判定**：源代码质量门和公开 CLI 恢复回归通过。真实 Codex 与 Claude 的标准入口在同一独立候选上提供完整 L3/L4，重复启动与证据冲突在负向场景被拒绝。所有承诺平台具备原生证据，首次提交和硬崩溃按审定边界验证。候选、证据和发布物逐项绑定，验证器能拒绝人为拼接或缺失。达到这些条件后，按真实证据关闭 A008 与对应 Tracker 项。
