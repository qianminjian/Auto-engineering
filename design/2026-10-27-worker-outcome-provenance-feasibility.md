# Worker 私有结果首次提交：可行性核验与分阶段设计

> 状态：用户已确认分阶段可行性核验；2026-10-27。本文不翻转 BEACON D54、D71、D79、D80，不视为双宿主真实验收、协议切换或发布批准。

## 目标和边界

- 目标：防止 Loop 正常宿主流程中，Worker 私有结果被误写到其他 Worker 路径，或被后续工具调用改写后仍当作首次结果接受。
- 范围 A：正常流程的误写、串写、重复写；不承诺抵御同一系统用户下的恶意进程、绕过 Hook 的外部文件修改或操作系统级攻击。
- Voice Clone 仅是 Loop 的验收场地；不修改其业务设计，不以该项目的终态替代 Loop 的双宿主 L3/L4。

## 现状与原设计

现有设计让 Worker 优先原子写入自己的四字段 `outcome_path`，再由 Host 在 `record-worker-outcome` 边界合并原生句柄、模型、隔离等事实。其价值是：宿主会话消失后，已落盘结果仍可恢复；Codex 原生 wait 只有完成状态而没有正文时，仍可读取私有结果。损坏的私有结果可在绑定的原生正文有效时按 D79 修复。

当前 `native_launch_guard._validate_worker_outcome_mutation` 接受当前 Action 全部 Worker 的结果路径，却只以 Hook 中是否存在 `agent_id`/`agentId` 判定 Worker 环境，没有把该 ID 唯一绑定到其中一个 Worker。`record_worker_outcome` 读取记录时的文件字节；原生结果的 write-once 回执不能替代私有结果首次写入回执。T1511 原生流观察到 Critic 重写私有结果，但 L3 失败还涉及独立的自然 Architect 修复缺口，不能据此归因于单一问题。

2026-10-27 的只读/不落盘核验：相关 Hook/守卫测试 `164 passed`；模拟同一 Action 有 Worker A/B，带 `worker_context=True` 的调用写向 B 的已绑定路径时，守卫返回成功，而调用参数本身没有携带可验证的 A/B 身份。这个反例证明**守卫无法阻止跨 Worker 路径写入**，不证明真实生产曾发生跨 Worker 写入。

继续核对 T1511 原生流第 8200、8211 行（只提取工具类型和命令结构，不输出脚本正文）：两次改写均为 Bash 调用 `python3` heredoc，在脚本内 `open(...)` / `json.dump(...)` 写私有路径，而非 `Write`、`apply_patch`、`cp` 或 Shell 重定向。把这两条原始 `command` 仅传入现有 `validate_native_tool_call` 做纯校验，结果均为 `ALLOWED`，没有执行命令。现有 Shell 守卫以有限的命令名和重定向符判断 mutation，无法识别这条已发生的写入路径；只给现有路径检查加“文件已存在就拒绝”，不会覆盖真实反例。

## 三条路径及判断

| 路径 | 收益 | 代价或不能证明的事 | 当前判断 |
|---|---|---|---|
| 保留任意直写，只强化现有 Hook 守卫 | 表面改动较小；保留提前落盘和 D54 恢复 | 已发生的 Python heredoc 写入根本没有被 mutation 分支识别；补几个命令名仍无法可靠解析任意脚本；首次身份也未绑定 | **不再推荐作为独立实施阶段**；不能用局部绿灯冒充防护 |
| Worker 向 Host 提交四字段，Host 写入一次并留回执 | 集中写入边界；可拒绝不同内容的重复正式提交；保留提前持久化的可能 | 新 CLI/运行器交付；身份时序、崩溃一致性、D79 修复、status-only 和双宿主兼容均待证明 | 候选长期方案；条件未满足前不得替换直写协议 |
| 只使用 Worker 结束后的原生正文 | 数据入口较少 | Codex 可能只有完成状态而无正文；丢失提前落盘的跨会话恢复能力 | 不作为通用方案 |

## 宿主接收方案的未通过门槛

1. Claude `PreToolUse:Agent` 的 running observation 尚无原生 Worker handle；Codex spawn `PostToolUse` 能记录 handle，但现有代码没有证明它先于并行 Worker 第一次提交。提交时若只凭 Worker 自报 ID、确定性 fencing token 或可重复的 `prompt_ref`，均不能称作原生身份认证。
2. `record-worker-outcome` 需要完成后的宿主事实，Worker 不能提前复用它；若新增业务提交入口，须明确同 Build 的运行器如何进入两个宿主的 Worker 环境，且不能把业务提交误说成原生完成证明。
3. 首次提交回执只能证明“第一次经过该入口的正式提交”。数据文件和回执分步写入时，必须定义崩溃后的幂等补全、冲突拒绝和跨会话恢复，不得生成第二事实源。
4. Codex `--native-status-only`、D79 损坏 artifact 修复及 D80 早到的 Claude SubagentStop 都必须保持原语义。仅在有可解析原生业务正文时，才可把它作为独立内容对照。
5. Codex 桌面真实 Hook 尚未完成验收；离线测试不能代替双宿主首次提交时序证据。
6. Release 包已包含 `bin/ae-run` 与 `scripts/ae-run`，但现行 `native_worker_launch_prompt` 没有任何 runner/提交命令字段；`__AE_BUNDLED_RUNNER__` 只存在于主 Agent 的 `record/finalize/validate/tick` 模板中。`ae-host-run` 的 `AE_RUNNER` 是本地 Shell 变量，未构成 Worker 可继承的双宿主合同。因此不能假定测试项目有 `scripts/ae-run`、PATH 中有 `ae`，或 Worker 知道插件根。若向 Worker 交付路径，应是绑定当前安装 Build、仅可用于提交四字段结果的受限命令模板；不得使 `may_drive_loop=false` 的 Worker 获得任意 Loop 驱动权限。跨会话插件路径变化时必须重新验证 Build/路径，不复用陈旧绝对路径。
7. 新的回执校验只能作用于明确选择新交接协议的 Action；此前已发出的直写 Action 没有首次提交回执。不能升级后倒逼旧 active Action 补造回执或丢弃 D54 恢复事实；必须设计可验证的版本边界、同 Build 续作或显式安全迁移。D79 若由有效 native result 修复损坏私有文件，回执应标明 Host-native 修复来源，不得伪称 Worker 首次正式提交。

### T1519 阶段一/二核验记录（2026-10-27）

| 门槛 | 代码或运行证据 | 结论及影响 |
|---|---|---|
| 已发生的脚本形态可拦截 | `tests/test_worker_outcome_provenance_diagnostic.py` 用脱敏 Python heredoc 模拟 `open/json.dump`，Codex/Claude 各通过一次；`native_launch_guard.py:96-124` 只按重定向/命令名判断 mutation | **不满足**。4 项测试通过表示当前调用被放行，未执行脚本；不能宣称守卫已防二次改写。 |
| Worker 唯一对应自己的路径 | 同一诊断文件的两个多 Worker 用例通过；`native_launch_guard.py:136-166` 把整批路径作为 allowed set，`:284-288` 仅用非空 `agent_id` 判定上下文 | **不满足**。守卫没有“此原生身份→此 worker_id”的一对一关系。 |
| 首次提交前有可验证原生身份 | Claude `claude_hook_dispatch.py:90-114` 的 `PreToolUse:Agent` 只记录 `owner_known=False/native_worker_handle=None`；Codex `codex_hooks.py:217-233` 在 spawn `PostToolUse` 才固化 handle；`native_launch_runtime.py:130-165` 的缺失观察按 `None` 返回 | **未证明**。尚无双宿主“唯一绑定先于首次 Worker 提交”的时序证据；不得把 Worker 自报 ID/fence 当身份认证。 |
| Worker 拿到同 Build 受限入口 | `action_mapper_contracts.py:41-77` 的 Worker 启动提示仅有 `outcome_path`，无提交命令；`action_mapper.py:198-216` 的 `__AE_BUNDLED_RUNNER__` 只在 Coordinator 的记录命令中；`scripts/ae-host-run:24` 的 `AE_RUNNER` 是脚本局部变量 | **不满足**。没有可交付的绝对受限入口，不可假定测试项目或 PATH 自带 runner。 |
| 旧 Action、D79 与 Codex status-only 兼容 | `action_mapper.py:205-213` 保留 `--native-status-only`；`execution_assembler.py:401-469` 从当前私有字节读取、缺失时可从原生结果创建、损坏时可修复 | **当前直写行为已见代码，迁移兼容未证明**。首次正式提交回执、协议版本与 Host-native 修复来源均尚无实现；不能强迫旧 active Action 补造回执。 |
| 提交/回执崩溃一致性与 D80 早到事件 | 当前没有专用首次提交入口；`claude_hook_dispatch.py:217-320` 的 SubagentStop 是独立生命周期回执 | **未证明**。不能据现有完成回执推断首次业务提交可恢复。 |
| 产品门禁 | T1511 的 Claude LoopCompleted 缺自然 Architect 同 Action 恢复；Codex 桌面 Hook 激活未真验 | **未通过**。这两项与本地 4 项诊断测试互不替代。 |

阶段二当前判定：**保留现有直写合同，不切换 D71**。这不是放弃缺口，而是身份先后与受限入口的前提尚不成立；按现行已确认门槛，隔离原型须先证明这两项，再设计提交/回执原子性、旧 Action 版本边界及 D79/D80。下方的 B 路径若获批准，将改变其中的身份门槛；获批前不得按 B 实施。不得重复同一 Canary 碰运气，也不得把补齐 Hook 关键词当成首次来源证明。

### 首次提交身份门槛的复核与待审批取舍（2026-10-27）

上表把“提交时唯一绑定当前 invocation”和“提交时已取得原生 Worker handle”合并成了一个前提，**这可能过强，也可能误导实施**。两种证明应分开：前者回答本次正式提交应该落到哪个私有路径；后者回答宿主最终观察到哪个原生 Worker 完成。当前 `claude_hook_dispatch.py:103-115` 的 Agent 启动前观察明确写入 `native_worker_handle=None`，定向测试 `test_pre_tool_records_native_agent_running_observation` 通过；Codex `codex_hooks.py:220-232` 在 spawn `PostToolUse` 才记录 handle，定向测试 `test_codex_spawn_agent_keeps_handle_out_of_native_result_path` 通过。两项测试共 3/3，但**它们不是原生事件时序保证**。T1511 原生流第 4654 行启动 Critic Agent、8200/8211 行出现同一 Agent 下的 Python 脚本改写；当前最终 observation 只有 completed 状态，不含首次提交时的 handle 绑定证据。不得把最终状态倒推为“首次写入前已绑定”。

可行路径的比较如下；以下仅为设计备选，**尚未批准或实施**：

| 路径 | 如何处理首次提交 | 优点 | 代价与边界 |
|---|---|---|---|
| A：严格要求原生 handle 先绑定 | 只有宿主能证明 handle→当前 invocation 先于 Worker 首次工具调用，才允许提交 | 身份证明最强，符合原方案表述 | 现有 Claude 启动前观察没有 handle；Codex spawn PostToolUse 与并行 Worker 首次工具调用的先后无证明。若宿主不给保证，原型无法通过，不能靠等待最终 observation 补造。 |
| B：Host 签发 invocation 专用、无目标路径参数的提交模板；原生完成事实后验合并 | Worker 仅收到自己的提交标识和同 Build 受限命令，Host 从当前 Action/generation 映射唯一结果路径并只接受首次正式提交；`record-worker-outcome` 仍须另行验证宿主原生 handle、状态与隔离 | 与 D54 提前持久化和 Codex status-only 相容；能挡正常流程串路径及不同内容的重复正式提交，不需要假定 spawn Hook 一定先于 Worker 工具调用 | 提交标识在同系统用户/Coordinator 可读环境下不是恶意进程身份认证；只能证明“经该绑定入口正式提交”，不能证明“原生 handle 在提交前已认证”。须另证运行器交付、直接写入先占冲突、回执崩溃恢复、旧 Action 与 D79/D80。采用它需先批准把原门槛改为“提交 invocation 绑定 + 完成时原生身份绑定”两段式，不得偷换成同一证明。 |
| C：等原生 Worker 完成后只用返回正文 | 最终绑定 handle 后再产出业务结果 | 实现入口较少 | Codex status-only 可能无正文，也丢失 D54 提前落盘的跨会话恢复；与当前目标冲突，不推荐。 |

**建议待确认：**在范围 A（正常误写、串写、重复写）下，优先验证 B 的隔离原型；A 继续作为较强但尚无宿主时序证据的备选。B 的提交标识不是密码或原生身份认证，绝不以它替代最终 Host attestation。原型只在隔离根测试，不改当前 Action、D71、BEACON、安装包或 Voice Clone 业务；若其受限入口、首次提交原子性和旧 Action 兼容任一失败，停止迁移。此建议改变了已确认设计中的身份门槛，必须由用户明确批准后才可实施。

**补充核验（2026-10-27，未实施）：** 曾考虑在 Worker 第一次读取专属 `prompt_ref` 时，用 Hook 将原生 `agent_id` 绑定到 invocation。当前 `native_launch_contract_policy.py:145-179` 的 `Read` 守卫仅区别 Worker/Coordinator，并没有记录唯一绑定；`tests/test_native_launch_guard.py:395-405` 只证明 Worker 可读绑定文件。更关键的是，Codex 官方 [Hooks 文档](https://learn.chatgpt.com/docs/hooks) 的 `PreToolUse` 输入表列出 `turn_id/tool_name/tool_use_id/tool_input`，没有承诺逐工具事件提供 `agent_id`；`SubagentStart` 虽有 `agent_id`，却没有 invocation/prompt 绑定字段。文档也明确部分专用工具路径可绕开默认 Hook。因此即使给 `Read` 加映射，也不能凭当前公开合同证明 Codex 每个 Worker 都在首次写入前被唯一识别，不能据此回到 A 方案。Claude 路径有 `agent_id` 的本地测试也不能代替双宿主证明。官方文档是当前能力说明，不是本机桌面 Hook 实际激活证据；本轮桌面界面工具再次拒绝访问 Codex，仍记 `not_verified`。当前源码的 `make check-gate` 新鲜运行 34/34、R01–R20 20/20，只覆盖本地门禁，不改变 L3/L4 发布阻断。

**2026-12-02 新证据的边界：** T1568/T1569 的真实 Codex CLI 已在 Architect outcome 正式落盘后受控中断，第二会话复用原 Action 到 `LoopCompleted`；同根的原生结果捕获回执存在，T1570 使采集器能够校验精确 `completed` 字节与绑定回执。这些事实证明“完成时的原生结果可绑定、已落盘结果可恢复”，仍不能倒推“第一次写入私有 outcome 前已有不可伪造的 Worker 身份”。目录里最终文件及回执的存在也不能证明其首次创建顺序或排除后续改写。因此 G07 继续标为首次来源未通过；若评审 B 路径，应分别提供首次正式提交的原子回执和完成时原生身份绑定，不能借 T1569 的终态代替前者。

对同一现场两段原生 JSONL 只读取事件类型、字段名和工具名：第一段 72 行含 `spawn_agent`/`wait` 各一次，第二段 69 行含各两次；`collab_tool_call` 的 `receiver_thread_ids` 在 spawn 完成记录中出现，wait 也有接收线程，但该主会话流没有逐 Worker 首次写文件的工具事件或提交回执。因此这些线程 ID 只能帮助核对原生启动与完成，不能单独确立私有结果首次写入者或写入先后。未读取或复制提示词、工具命令正文。

### 正式提交的崩溃原子性复核（2026-10-27，设计分析，未批准）

当前 `worker_evidence_io.py:20-37` 先 `fsync` 临时文件，再 `os.replace` 目标；它保证单个文件不会出现半截内容，却**允许替换已有结果**，也没有首次提交回执。`native_result_capture.py:65-111` 的原生回包先 `_write_once` 内容，再 `_write_once` 回执；如果第二步前崩溃，只有内容没有回执。该原生回包入口可用再次取得的同一原生 `raw_envelope` 做字节对照，而 Worker 私有结果不能因为当前磁盘字节恰好匹配，就事后补造“首次正式提交”证明。直接复制这套双文件顺序不满足本方案的来源要求。

| 中断点 | 扁平双文件做法的磁盘状态 | 安全处理 |
|---|---|---|
| 写结果前 | 两文件均无 | 可按当前 invocation 重新正式提交。 |
| 结果落盘后、回执前 | 有四字段结果，无回执 | 不能把现存文件当作已证明的首次提交；若无更早的持久化提交意图，只能 fail-closed，不能从文件现值补回执。 |
| 回执落盘后 | 两文件均有 | 仍须校验 Action/Worker/generation/Build 绑定及精确摘要；不同内容重复提交拒绝。 |
| 旧直写 Action 升级后 | 只有旧四字段结果 | 必须保留旧版恢复边界或显式版本隔离，不能用新版回执要求倒逼旧 Action。 |

可选的**单次原子发布单位**比较（均未实施）：

1. **版本化结果目录一次发布（优先验证）**：新 Action 的 `outcome_path` 指向版本化目录内的 `outcome.json`；受限入口在同一临时目录准备四字段结果与仅含来源/摘要的回执，写入并持久化两文件后，以同卷目录改名一次发布其父目录。最终目录若已存在，不覆盖；同内容重复提交只读核对后幂等返回，不同内容报冲突。这样回执不是第二份业务事实，D54 仍能从结果文件恢复，但新增目录形态、路径合同版本、并发竞态、目录持久化及 Windows 语义都必须经隔离进程崩溃实验和双宿主验证。D79 修复需要保留原目录并以 `host_native_repair` 来源另行发布，不得伪称 Worker 原始提交。不能只因 POSIX 上改名成功就宣称 Windows 已通过。
2. **扁平结果先写、回执后写**：改动范围相对小，但上述中断点会留下无法证明来源的孤儿结果。若只安全停等，可能无法达到 BEACON 的无人值守到 `TERMINAL`；若从孤儿文件补回执，则违反首次来源规则。不推荐作为完整产品方案。
3. **EventStore 事务保存首次提交，四字段文件作为投影**：事务可把身份和字节放在单一提交边界，也能重建投影；但会把 D54 的私有文件事实迁入 EventStore，扩大 Core/Host 边界改动，必须另行审批，不作为最小原型。

**隔离原型纠错（2026-10-27）：** `tests/test_worker_outcome_directory_publish_diagnostic.py` 在本机 macOS 证明：普通 `os.rename` 会替换已存在的**空**目标目录，只有目标非空时才拒绝。故上文方案 1 的“最终目录已存在则不覆盖”不是普通目录改名天然提供的性质；若并发参与者能使目标为空，先检查再改名也有竞态。方案 1 须找到同卷、跨进程、崩溃后可恢复且真正禁止覆盖的发布原语，并分别验证 macOS、Linux、Windows；在此之前不得实施为产品首次提交入口。此诊断只证伪该原语假设，未验证两段式身份、完整目录持久化或崩溃恢复。

**本机进一步实测（2026-10-27）：** macOS SDK `sys/stdio.h` 提供 `renamex_np` 的 `RENAME_EXCL` 标志，系统手册限定在支持该能力的文件系统上，目标存在时返回 `EEXIST`。[Apple 官方说明](https://developer.apple.com/documentation/foundation/urlresourcekey/volumesupportsexclusiverenamingkey)也要求按卷判断支持情况。隔离测试 `tests/test_worker_outcome_exclusive_publish_diagnostic.py` 本机 5/5：已存在的空目录和悬空链接均保留；不存在时结果与回执目录一同出现；发布进程在改名后 `SIGKILL`，外层仍能看见两文件；双进程竞争结果见下。**这只证明本机文件系统的可见性与禁止覆盖行为，不证明断电持久性或生产身份绑定。** Linux 的 [原生 `renameat2(RENAME_NOREPLACE)`](https://man7.org/linux/man-pages/man2/rename.2.html)同样受底层文件系统支持限制；Windows [MoveFileW](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-movefilew)要求目标不存在且目录同盘，但本项目尚无 Windows 原生实测或崩溃耐久性证据。若未来采用目录方案，必须按平台与文件系统选择真正禁止覆盖的调用，能力缺失时 fail-closed，绝不能回退普通 `os.rename` 或“先检查再改名”。

**并发补充（T1526）：** 同一测试文件的两个隔离子进程分别准备不同的结果/回执，通过启动屏障后竞争同一目标；本机单次实测恰有一个发布成功，另一个收到 `EEXIST` 且保留原准备目录，公开的两文件属于同一获胜进程。这说明本机原语能抗该竞争，不证明真实 Worker 调用者身份、Host 受限入口、Linux/Windows 行为或断电恢复。原型不接入正式 Action。

**发布前中断补充（T1528）：** 同一隔离测试文件新增两个真实子进程 `SIGKILL` 场景：仅准备 `outcome.json` 后中断，以及结果与回执均已准备、但未执行目录发布时中断。本机 7/7 诊断通过；两种场景的正式目录都不存在，准备目录仍保留对应文件。因而恢复边界必须只把完成独占发布的目录视为候选正式提交；准备目录无论是否凑齐两文件，都不能直接当作已提交事实。此测试没有调用产品恢复器，也没有模拟断电或证明目录 `fsync` 耐久性，不能据此将 D71 或 L3/L4 标为通过。

### 接入当前 Loop 的联动边界（T1524，只读源码核对）

| 当前代码事实 | 若采用版本化目录必须解决的问题 |
|---|---|
| `path_contract.py:22-45` 生成以 `.json` 结尾的 Action/Worker/generation 文件；`action_mapper.py:148-151,190-240` 把它同时给 invocation、Host 映射和 Worker 启动合同 | 新 Action 必须有显式协议版本与独立目录路径；旧 active Action 的文件路径、启动文本和恢复资格不能被新格式静默重写。目录内 `outcome.json` 的父目录是发布单位，不得先创建最终目录。 |
| `execution_assembler.py:254-256,406-413` 只按当前私有文件是否存在读写；缺失时可从绑定原生回包直接落盘 | 新版回写必须先验证同一发布单位内的来源回执、摘要和 Action/Worker/generation/Build，不能仅凭 `outcome.json` 存在接受；绑定原生回包的 Host 恢复是另一种来源，不能假装 Worker 首次提交。Codex status-only 仍须叠加现有原生 completed observation。 |
| `worker_artifact_repair.py:327-359` 对损坏的原文件做 hard-link 隔离，再移除 canonical 文件 | D79 新版修复不能只移走 `outcome.json`，留下孤立回执；须对整个发布单位定义隔离/修复来源，并保持已批准的同 Action、原生证据与不重新 spawn 边界。旧版仍按原文件合同运行。 |

以上是接口影响清单，不是迁移实施或兼容性通过证明。本机 `docker` 命令存在但 daemon 未运行，未启动系统服务；Linux/Windows 原生行为仍未实测。两段式提交令牌只可表达当前 invocation 路由，不能被写成原生 Worker 身份认证。发布原语单机测试通过不能替代运行器交付、真实 Hook 时序、双宿主 L3/L4 或 D71 审批。

这项复核进一步限定了上方 B 方案：**身份两段式获批仍不足以直接切换协议**；还须独立证明结果与回执的单次原子发布、进程中断恢复、路径版本与 D79/D80、Codex status-only 的兼容。以上是待用户复核的设计选项，不变更已确认 D54/D71，也不把原生回包 `_write_once` 误说成私有结果来源证明。

## 可执行的下一阶段设计

**阶段一：停止无效的局部守卫补丁，固定反例。** 将 T1511 两条命令结构转成不含原始业务内容的守卫回归：它们若仍被允许，任何“禁止二次写”宣称都不能成立。核对合法首次原子写入的具体形态。此阶段只产出设计和测试证据；不得仅对 `Write`/`apply_patch` 加文件存在检查就标记风险已缓解。

**阶段二：验证受支持的单一写入入口是否可行，不切换产品协议。** 候选做法是 Worker 可在私有临时文件准备四字段对象，但正式发布只能调用随同一 Build 交付的专用入口；入口校验当前 Action/Worker/generation/path，原子创建最终文件并留下首次正式提交回执。现有 `record-worker-outcome` 必须核对该回执与最终文件的精确摘要；没有回执或内容已变化则 fail-closed，不能由事后读文件补造“首次提交”。Hook 对**可观察到的**最终路径直写拒绝，但不能把 Hook 当成识别任意脚本副作用的保证。若未经正式提交的直接写入先占据最终路径，入口不得静默覆盖；须在当前 Action 明确报冲突或走既有 D79 合法修复。该候选比单纯 Hook 补丁大，且不能仅凭 Worker 自报 ID 声称原生身份认证。先在隔离根与真实宿主事件中证明：合法首次提交路径、调用者唯一绑定、运行器可达、相同提交幂等、不同提交 fail-closed、崩溃恢复、Codex status-only、Claude 早到结束事件均成立；同时确认不破坏 D54/D79。任何关键条件不成立，停止迁移并保留现有设计与发布阻断；不靠重复同一 Canary 碰运气。

**阶段三：仅在阶段二通过后改协议。** 将私有结果正式写入权交给 Host；保留 `record-worker-outcome` 作为原生宿主事实的唯一合并边界，并按项目决策审批流程更新 D71 等设计、Skill、Action 合同和双宿主回归。L3 自然 Architect 同 Action 修复及 L4 仍单独验收，不因本项通过而自动通过。

## 验收条件（EARS）

- While 同一 Action 存在多个 Worker，when 一个可唯一识别的 Worker 提交结果，the Host shall 仅允许其绑定路径的首次正式提交；身份不唯一时拒绝，不按顺序猜测。
- While 当前 generation 的私有结果已提交，when 再次提交相同内容，the Host shall 幂等返回；不同内容必须报冲突，不覆盖原字节。
- While `record-worker-outcome` 消费私有结果，when 首次正式提交回执缺失或其摘要与当前字节不符，the Host shall 拒绝接受该业务结果，不根据文件现值补造回执。
- While 旧版直写 Action 仍为 active，when 新版交接协议加载，the Host shall 保留原 Action 的恢复资格或显式 fail-closed 并给出可操作迁移路径，不要求凭空出现新版首次提交回执。
- While 提交或回执写入中断，when 同一 Action 恢复，the Host shall 从已持久化的唯一结果恢复或安全停等，不新建第二业务事实、不重启已完成 Worker。
- While Codex wait 只有 completed 状态且无正文，when 同一 Action 的原生观察和私有结果均有效，the Host shall 保留现有完成路径，不强制要求正文内容对照。
- While Worker 由独立安装制品启动，when 交付正式提交入口，the Host shall 提供当前 Build 绑定的受限绝对命令模板；Worker 不依赖测试项目内 `ae-run` 或 PATH，也不能借该入口驱动 Loop 的其他命令。
- While L3/L4 尚无真实双宿主证据，when 局部守卫或离线测试通过，the release process shall 仍标记产品验收未完成。

## 复核结论

已证实应修的守卫缺口；还证实“只查已存在文件”的过渡方案漏掉 T1511 真实写入路径。尚未证实可安全迁移到 Host 首次提交，因此当前不应修改 D71、实施局部守卫补丁或声称结果来源问题已解决。应先确认受支持的单一发布入口能在双宿主工作，再按设计审批推进协议迁移。
