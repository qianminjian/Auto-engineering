# Auto-Engineering 实施跟踪历史

> 从 `design/IMPLEMENTATION-TRACKER.md` 归档的历史阶段摘要。当前任务和状态以当前 Tracker 为准；完整逐项 EARS、验证数字和状态变化以 Git 为准。

| P1 | T1384 | 产品验收按唯一的 Action/Provider Context 关联用量回执，拒绝重复键覆盖 | While product acceptance reconciles Action usage receipts with EventStore usage facts, when more than one receipt maps to the same `(action_message_id, provider_context_id)`, it shall reject the evidence instead of silently overwriting one receipt. | ✅ TDD RED/GREEN；产品验收定向测试 83 项、全量 3753 passed/5 skipped、覆盖率 90%；重复映射稳定拒绝，未改 L3/L4 门槛。 |
| P2 | T1385 | 双宿主发布验收缺少 Canary 根目录时返回稳定错误，不发生裸 KeyError | While release acceptance validates both hosts, when the required Canary project roots are absent, it shall reject the evidence with a stable acceptance error before indexing the mapping. | ✅ TDD RED/GREEN；产品验收 84 项；全量 3754 passed/5 skipped、覆盖率 90%；Ruff 和该模块 mypy 通过；未改验收门槛。 |
| P2 | T1386 | Windows 归档验收通过受支持的 shell 启动 POSIX runner，缺少 shell 时明确失败 | While archive acceptance runs on Windows, when a bundled runner is a POSIX shell script, it shall invoke that runner through an available POSIX shell and shall return a stable diagnostic if no supported shell exists. | ✅ 新增 Windows 命令映射与缺失 shell 回归 2 项；归档验收/发布包定向 35 项；全量 3756 passed/5 skipped、覆盖率 90%；check-gate 34/34、R01–R20 20/20、Ruff 通过。Windows 实机仍未运行；单独 mypy 检查被脚本双导入名冲突阻断，未计通过。 |
| P1 | T1387 | AuditGate 不得把未能读取的源码文件计作成功扫描 | While the audit scope contains source files, when a file cannot be read or is skipped by the size limit, the AuditGate shall report it as unscanned and fail the gate instead of passing an incomplete audit. | ✅ 读取失败/大小超限回归先 RED 后 GREEN；AuditGate 定向 57 项、全量 3758 passed/5 skipped、覆盖率 90%；Ruff、mypy、行数门禁通过。 |
| P2 | T1388 | 恢复读取不得把事件存在但 Action 快照丢失误判为无状态 | While `load_action_snapshot` reads an unknown thread, it shall preserve the `None` result; when the thread has an event stream but its Action snapshot is missing, it shall raise `ACTION_SNAPSHOT_MISSING` instead of reporting no Action. | ✅ 删除已提交 Action 快照的恢复回归先 RED 后 GREEN；EventStore 定向 32 项、全量 3759 passed/5 skipped、覆盖率 90%；Ruff、mypy、恢复场景与 check-gate 通过。未知 thread 仍返回 `None`。 |

## Phase 64–75

| 阶段 | 任务范围 | 主要结果 | 遗留去向 |
|---|---|---|---|
| Phase 64–68 | T302–T336 | 真实运行止血、会话解耦、ArtifactRef、Usage、结果预检与跨进程恢复 | 真实宿主终态统一转 P0-E2E |
| Phase 69–72 | T337–T358 | 配置初始化、上下文治理、证据链和位置无关Runner | 成本治理由Phase 85默认soft规则修订 |
| Phase 73 | T359–T367 | Init Engineering运行时解耦、ProjectProfile与空项目setup | 双宿主真实轨迹转P0-E2E |
| Phase 74–75 | T368–T380 | 深度审计、准入门禁、真实宿主分层证据协议 | 产品证据转Phase 85 L3/L4 |

## Phase 76–84

| 阶段 | 任务范围 | 主要结果 | 未闭环或后续取代 |
|---|---|---|---|
| Phase 76 | T381–T386 | 设计文档全量/范围入口、路径、批量Gap与Gate可观测性 | 已完成，回归证据保留 |
| Phase 78 | T387–T396 | 架构基线、Gate fail-closed、Research义务、Critic路由和Spawn证明 | 产品复验统一转P0-E2E |
| Phase 79 | T397–T402 | PlanPatch、增量执行树与Contract激活 | 自动门禁完成，真实复验转后续阶段 |
| Phase 80 | T403–T421 | 协议内核、领域事件、纯ActionCompiler、跨版本与Build Identity | 旧宿主主控路径由Phase 85纠偏 |
| Phase 81 | T422–T433 | 状态冲突协调、任务续作、Gap和Repair | 自动验收完成，真实宿主门禁未闭环 |
| Phase 82 | T434–T459 | 严格SpawnPlan、设计权威、Hermetic Release与真实宿主证据基础 | Fake Host不能替代真实L3/L4 |
| Phase 83 | T460–T562 | Host Runtime、原子证据、Result修复、Gap/批准/终态边界 | Action-scoped Supervisor默认主控由Phase 85取代 |
| Phase 84 | T563–T602 | 跨平台、异常续作、超时、outcome采集、Supervisor纵向回放 | 真实Worker生命周期仍未覆盖，转T603–T621 |

## 历史状态解释

- `✅` 只表示当时任务规定的自动或局部证据已满足，不等于当前产品可发布。
- `◐` 的真实宿主、双宿主终态和成本问题均由当前 `P0-E2E` 与 Phase 85承接。
- T533/D13、D37和D50的后续修订以BEACON D53–D56及Phase 85权威设计为准。
- 历史测试数字只作时间点证据，不能替代当前Build的新鲜验证。

## 追溯入口

- 当前任务：`design/IMPLEMENTATION-TRACKER.md`
- 当前决策：`design/BEACON.md`
- 决策演进：`design/BEACON-HIS.md`
- 项目里程碑：`design/HISTORY.md`
- 完整逐项历史：`git log -- design/IMPLEMENTATION-TRACKER.md`

## T724–T749：已完成阶段归档

以下条目从活动跟踪表归档，原文保留；完整变更与更早验证仍可由 Git 历史追溯。

```text
| P2 | T724-T749 | Host Evidence、Outcome Recovery、Result Contract、Worker Failure、单 Tick 边界、独立验收入口、浏览器能力、状态校验、设计文档解析、TaskOutcome、ProgressTree、BatchState 编解码、Action 响应模型、Convergence 值对象、ReducerRegistry、EventStore 编解码与 schema、Host Action 映射编译器、Design Stage 辅助、Result 校验、Tick 证据、Stage Action 编译、Worker 路径、Host Action 运行时、CLI 恢复投影与旧 Action 迁移 Gate 单一归属 | While Host records, collects, recovers, finalizes or reports a Worker outcome, when it resolves evidence, Journal facts, Result fields, failure attempts, TaskOutcome models, ProgressTree identity helpers, BatchState codecs, Action response models, Convergence value objects, ReducerRegistry/legacy adapter boundaries, EventStore persistence codecs/schema, Result validators or CLI recovery projections, and while Python exposes the public CLI, release acceptance entrypoints, browser capability discovery, EngineState validation or DesignDoc parsing, when an operation executes, the system shall use canonical service boundaries, one Core Tick and repository-root-independent script bootstrapping without a Python-owned long-running Coordinator | ✅ Host/Failure/E2E/Gap/Install/ProjectProfile/State/DesignDoc/TaskFactory/ProgressTree/BatchState/Action/Convergence/Reducer/EventStore/Host Adapter/Design Stage/Result/CLI recovery/legacy recovery 定向回归、静态检查、mypy、compileall、check-gate、全量回归和覆盖率通过；最新全量 `2868 passed, 1 skipped`、覆盖率 `90%`，文件行数门禁已通过；最终候选 Build `5.8.0-rc.5+sha256.660e29ec47c3616c` 的 Codex/Claude archive smoke 通过，真实产品 L3/L4 仍待复验 |
```

## T723：Project Setup 服务拆分归档

以下已完成条目从活动 Tracker 归档，原 EARS 与验证原文保留；完整变更仍可从 Git 追溯。

```text
| P2 | T723 | TickOrchestrator 的 Project Setup 边界拆分 | While Core validates a `project_setup` Result, when it resolves the profile, checks capability-only scope, runs setup gates or schedules setup retry, the system shall delegate that policy to one Project Setup service without changing active Action identity or Tick semantics | ✅ `ProjectSetupService` 与 `project_setup_scope` 已提取；Project Setup 定向 `36 passed`、全量 `2836 passed/1 skipped`、覆盖率 `90%`；其余大文件继续按职责逐项拆分 |
| P2 | T1381 | 场景覆盖门禁只将测试实际执行的产品 CLI 轨迹计为 L2+，不接受未调用的嵌套 helper 中的 CLI 代码 | While the scenario coverage checker evaluates a test for L2 or above, it shall count product CLI use only when the test body reaches that invocation and shall ignore unused nested function bodies. | ✅ TDD RED/GREEN；场景覆盖单测 22/22；全量测试 3746 passed/5 skipped；check-gate 34/34、恢复场景 20/20、Ruff/mypy 通过；Build 1e9ec8a95416cfa2 双宿主 archive smoke 通过。 |
| P1 | T1382 | 恢复与原生 Worker 入口必须校验 Action 快照与 EventStore 规范事件流一致 | While `--resume` or a native Worker entry loads an Action, when the stored snapshot differs from the ActionIssued event or its sequence, the system shall reject it before recovery or worker-template use. | ✅ TDD RED/GREEN；定向 120/120；全量 `3749 passed/5 skipped`、覆盖率 90%；check-gate 34/34、R01–R20 20/20、Ruff/mypy 294 源文件通过；双宿主同 Build archive smoke `cd85eeabb9eb0d66` 通过（product_install 未运行）。 |
| P1 | T1383 | 场景覆盖门禁仅将测试运行时通过的证据断言计为已验证 | While an L2+ scenario test declares required evidence, when the test reports evidence to the gate, the gate shall count only declared IDs whose supplied condition evaluated true during that test; marker declarations alone shall not count. | ✅ 37/37 个场景证据声明已迁移到真实运行时断言；marker-only 回归验证会失败。场景门禁 34/34、全量 `3752 passed/5 skipped`、覆盖率 90%、`make check-gate`、Ruff、门禁脚本 mypy 均通过。 |
```
