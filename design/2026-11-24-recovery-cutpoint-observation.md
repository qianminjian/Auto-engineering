# 真实宿主恢复切点：只读观测合同

> 2026-11-24｜T1538 实施设计与 L2 验证，未作为新的 BEACON 决策；本文件不改变发布验收定义。

## 问题与当前证据

T1537 已用真实 `ae-host-run` 和隔离假宿主证明：设计驱动 Architect 的正式 Worker 回写后，受控退出与新会话重入可接续同一 Action。真实宿主验收仍缺一个可重复命中的中断时刻。要证明恢复，控制器必须在 Worker 全部完成且 Coordinator Result 尚未被 Core 接受时，仅对自己持有的适配器发一次停止请求。

当前 `dev-loop --status` 在 `run_tick_status` 中对活动 Action 使用 `_map_bound_action_for_host`，再经 `status_action_summary` 裁剪。它不读取完整 Worker outcomes，也不同时核对当前宿主会话租约和 ResultAccepted。`native_outcomes_ready` 由 `_prepare_action_for_host` 在恢复准备时生成，该入口可能创建工作文件目录、恢复结果文件、登记宿主运行义务，不能直接复用为只读探针。`record-worker-outcome` 的成功响应证明某次回写成功，但单条响应不能证明预期 Worker 集合齐备、Action 未推进或租约仍属原会话。文件存在和修改时间更弱。

因此，**现有公开状态不足以授权真实中断**。T1537 的测试标记只适用于它自己控制的假宿主，不能代替真实宿主切点。

## 候选方案

| 方案 | 做法 | 判断 |
|---|---|---|
| A：重复查询现有 `status`、文件和日志 | 控制器拼接多个非事务读取 | 无法精确绑定正式回写与宿主 lease，容易把旧 Action 或部分 Worker 当作完成；不采用。 |
| B：在现有 CLI 增加只读切点观测 | 从当前 EventStore Action、正式 outcomes、HostRunLease 及当前 Build 计算一份绑定候选；控制器在发信号前复核一次，发信号后再以 Stop Report 和事件链验收 | 推荐。保持 Coordinator、Worker 回写及停止控制边界不变，新增的观察字段不授予 Worker 启动权。 |
| C：让每次 Worker 回写强制停止宿主 | 在产品路径插入故障触发 | 改变真实 Worker 运行行为，增加发布场景耦合；不采用。 |

## 观测与控制合同

1. 探针只读。返回 `ready=false` 时给出稳定原因，例如无活动 Action、无租约、宿主会话不匹配、Build 不匹配、Worker 未齐、结果已接受或数据损坏。不得据此修补事实或隐式恢复。
2. `ready=true` 必须同时绑定规范化项目根、当前 Build、宿主平台与会话、lease 的 thread/Action/generation/fence、EventStore 当前 Action、Action 所列预期 Worker 集合、正式共享 outcomes 的对应集合和摘要。结果文件已提交或 EventStore 中已有该 Action 的 `ResultAccepted` 时不返回 ready。
3. 读取不是跨 SQLite、租约文件与 outcomes 文件的一笔事务。探针先读 EventStore、lease、正式 outcomes，再复读活动 Action/lease；任一身份或摘要变化就返回 `ready=false`。即使两次读取一致，候选仍只是**发信号前的条件证据**，不是恢复成功证明。
4. 测试控制器必须保存自己启动的适配器 `Popen` 句柄及目标身份，只允许一次信号。信号前立即重取并核对相同候选；失配或进程已退出就记录“未命中切点”，不补打一枪。信号后核对适配器退出码、正式 Stop Report、原 Action、原 Worker 摘要及后续 EventStore；若 Action 已推进，标记本次未命中，不把它当作恢复证据。
5. 未完成 Worker、已接受 Result、错 Build、错会话、错 fence、坏文件、旧代际、查询失败均不得宣称 ready。未知旧 owner 或硬崩溃无 Stop Report 时仍遵守原有安全等待规则。

**EARS**：While 活动 Action 和租约身份一致且预期 Worker 已全部正式回写, when 控制器查询只读切点, the Loop shall 返回绑定所有关键身份与结果摘要的候选；while 任一身份、集合或接受状态改变, when 控制器复核, the controller shall 不发中断并保留原因。While 控制器已发出一次停止请求, when 恢复证据不完整, the verifier shall 不计该轮为合格恢复。

## 实施与验证顺序

1. 在 `tests/` 增加公开 CLI 正反测试：正式回写齐全、只存在私有文件、部分 Worker、Result 已接受、租约/会话/Build/fence 失配、查询无副作用。
2. 只在 `cli/action_status.py` 邻近加入观测投影；读取正式结果沿用 `host/execution_assembler.py` 的验证口径，读取 lease 沿用 `HostRunLeaseStore`，不新增第二套完成判断。若无法保证只读，改用独立探针，不调用 `_prepare_action_for_host`。
3. `scripts/recovery_cutpoint_controller.py` 已在测试控制器中使用进程句柄做一次性受控信号；隔离假宿主的真实适配器退出与绑定 Stop Report 已验证。失败保持原现场；真实 Claude 和 Codex 的有界可行性试验仍待执行。控制器当前提供可导入函数，真实宿主启动与状态轮询入口尚待接入。

此合同仅解决**何时尝试受控中断**。它不证明真实宿主逐 Worker 终态、首次私有结果来源、自然 Architect 修复或 L3/L4 通过。
