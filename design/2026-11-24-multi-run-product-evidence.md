# 受控恢复的多运行产品证据合同

> 2026-11-24｜T1541 合同设计时快照；T1543 后续取得真实 Claude 接续终态。本文的“现有采集器”描述指 T1541 修改前，不代表当前源码。真实宿主可行性不等同 L3/L4 通过。

## 已证实的缺口

T1543 旧候选的真实 Claude 根 `loop-t1543-claude-recovery` 在 Architect Worker 正式回写后，由测试控制器使首次适配器受控退出 130，留下绑定的 HostProcessExit Stop Report。第二个原生会话用 `--resume-existing` 接续原 Architect Action，原结果恰好接受一次，Loop 最终 `done/APPROVE`，设计要求的 pytest、Ruff、mypy、uv build 均通过。

T1541 修改前的采集器只接受首次 `project-start.json` 的 `run_nonce` 与单个 `adapter-run.json` 匹配且退出码为 0。受控中断没有正常结束回执；第二次适配器为保全首次证据没有写该路径。因此当时正式采集报 `ADAPTER_RUN_RECEIPT_MISSING`。这不是 Loop 终态失败，而是单运行证据模型不能描述恢复轨迹。旧 Build 现场保持原样，不补写回执。

## 两种路径与决定

| 路径 | 优点 | 缺点与判断 |
|---|---|---|
| A. 把第二次完成回执写成首次 `adapter-run.json` | 只改适配器，现有采集器改动少 | `run_nonce` 与首次开始时间不属于第二次进程；会伪装“一次连续运行”，破坏原门槛，拒绝。 |
| B. 保留首次起始证明，独立记录每次适配器的开始、结果及前次停止引用 | 可复查中断和新会话各自事实；原单运行合同保留 | 需同步改适配器、采集器、验收器和用量来源；采用。 |

## 推荐的最小合同

1. 首次启动沿用 `project-start.json`、`build-identity.json`。首次被中断时，以原 `run_nonce` 写独立的中断回执，记录退出码 130、原输出相对路径、Stop Report 文件相对路径及 SHA-256；只能在适配器确认退出证明之后原子创建，不能写到现有正常结束回执路径。
2. 显式接续在宿主启动前生成新的随机 `run_nonce` 和接续开始回执。它包含首次 Build、原 `project-start` 摘要、上次中断回执摘要、Stop Report 的 thread/Action/宿主会话身份；同时要求原 owner 不再持有 lease。接续仍由 Core 决定原 Action 能否执行，不能靠回执授权新 Worker。
3. 第二次适配器正常退出时生成独立完成回执，绑定本次 nonce、开始时间、输出路径及退出码 0。所有回执使用不可覆盖的新路径；若同一项目连续多次中断，形成显式有界链，不复用旧 nonce 或覆盖旧文件。
4. 采集器区分**单运行**和**多运行**：单运行继续执行原有严格校验；多运行读取所有链上原始文件并校验哈希、Build、项目、先后顺序、唯一原 Action 的 `ResultAccepted` 和最终 `LoopCompleted`。Claude 成本从链上每次原生输出及其逐尝试 manifest 汇总，不能只取最后一次输出；任一输出或尝试缺失即不完整。
5. 验收器必须从项目根重新读取每份证据，复算哈希及身份绑定。采集器报告本身不是证明。首次正常结束回执缺失在多运行链中是预期，单运行链中仍失败。任何断链、错 Build、错 Action、重复接受、坏 Stop Report、输出缺失或非终态都失败。

**EARS**：While 首次原生运行在活动 Action 处被受控中断, when 退出证明已落盘, the adapter shall 创建不可覆盖的中断回执并保留首次项目证据。While 同一 Build 的新原生会话显式接续, when 原 owner 退出证明与项目起始证明匹配, the adapter shall 创建新的运行身份并把恢复权交给 Core。While 多运行链到达 `LoopCompleted`, when 采集器与验收器读取原始证据, they shall 校验每次开始/退出/输出、原 Action 恰好接受一次和完整用量；证据不全时不得宣称 L3/L4。

## 实施顺序

1. 先写适配器的中断/接续/完成正反测试：不可覆盖、错 Build、缺 Stop Report、旧 owner 活动、断链、重放，以及单运行合同不变。
2. 实现逐次回执后，在隔离假宿主复现完整两次运行，再修改采集器和验收器的多运行分支与用量汇总；测试红绿顺序执行。
3. 全量质量门槛通过后，从**新 Build 和新隔离项目**重复真实 Claude 验证；保留旧根证据。Codex 还需桌面 Hook 实际激活证明，不能用 Claude 结果代替。L4 另需独立业务报告与分场景恢复审查。
