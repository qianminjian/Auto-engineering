# design/ 资产索引

> 更新：2026-10-21｜源码全量 `3847 passed/5 skipped`、覆盖率91%，`make check-gate`34/34、R01–R20 20/20、Ruff通过。Controller 存活和进程身份模块分别覆盖100%、99%。候选 `5.8.0-rc.5+sha256.4b97f6ebe57d17bc` 双宿主 archive smoke 与本机安装通过，Codex Hook 仍 `not_verified`。此前 Claude Canary 到 `LoopCompleted`，但 L3 缺自然 Architect 同 Action 修复证据；最新源码尚无真实 L3。双宿主 L4、Windows 实机、硬崩溃恢复及发布闸门未完成。自动测试与 archive smoke 不等于产品验收。

## 当前唯一运行与实施权威

以下文件组成当前唯一有效的设计闭环，优先级依次为：

1. `BEACON.md`：北方之星、批准决策和发布阻断条件。
2. `v5.8-Main-Agent-Coordinator-Recovery-Design.md`：主 Agent 唯一 Coordinator、Worker 所有权和恢复边界。
3. `v5.8-Scheme-A-Convergence-Plan.md`：方案 A 的实现映射、EARS、公开 CLI 矩阵和 A008 发布门禁。
4. `v5.8-Host-Runtime-Convergence-Design.md`：Host Runtime、原子 Worker 证据和 Gate 处置
   的共用支撑规范；与上位设计冲突时以前三者为准。

旧 Phase 设计、T533 Supervisor 方案和事故文档只用于理解演进与审计，不能作为运行时实现依据；它们统一保留在下面的索引中，不代表当前代码入口。

## 设计资产索引（含历史）

- [2026-12-15 Loop 产品发布差距与执行计划](2026-12-15-loop-release-plan.md) — 方案 B、REL-01 至 REL-24、验收顺序和停止条件。进展见 [实施记录](2026-10-27-loop-followup-tracker.md)。

| 文件 | 用途 |
|---|---|
| `BEACON.md` | 北方之星、范围、批准决策与下一步（≤80 行） |
| `BEACON-HIS.md` | 从 BEACON 归档的设计演进摘要；不作为当前决策或运行状态源 |
| `IMPLEMENTATION-TRACKER-HIS.md` | Phase 64–84 历史任务摘要；完整逐项状态由 Git 追溯 |
| `v5.6-Design-Loop.md` | 历史协议与 CLI 参考；旧 checkpoint 模型不属于当前运行路径 |
| `v5.7-Protocol-Kernel-Design.md` | 历史协议内核演进记录；旧迁移 façade 不属于当前运行路径 |
| `v5.7-Protocol-Kernel-PLAN.md` | Phase 52-56 可执行实施计划 |
| `v5.7-Prompt-Contract-Design.md` | Phase 60 Prompt Contract 与多 Agent 交付设计 |
| `v5.7-Prompt-Contract-PLAN.md` | Phase 60 T280-T287 TDD 实施计划 |
| `v5.8-Protocol-Kernel-Convergence-Design.md` | Phase 80 历史目标设计；仅用于演进与审计，不作为当前规范 |
| `v5.8-Protocol-Kernel-Convergence-PLAN.md` | Phase 80 T403-T412 分波次 TDD 实施计划 |
| `v5.8-Effective-Design-Authority-Projection.md` | T554-T557 批准事务、单一权威投影、收敛不变量与四层验收 |
| `v5.8-State-Reconciliation-Design.md` | Phase 81 历史状态冲突与任务续作设计；不属于当前运行规范 |
| `v5.8-State-Reconciliation-PLAN.md` | Phase 81 T423-T430 逐步 TDD 实施计划 |
| `v5.8-Gap-Review-Wizard-Design.md` | T432 单项 Gap 向导、计划路由、事件恢复与新项目证据设计 |
| `v5.8-Real-Host-Closure-Design.md` | Phase 82 严格 SpawnPlan、设计决策账本、四层验收与发布门禁 |
| `v5.8-Real-Host-Closure-PLAN.md` | T434-T446 实施计划；T435-T439 为基础，T440-T446 闭合生产路径 |
| `v5.8-Real-Host-Acceptance-Runbook.md` | 同一 archive 的双宿主 L3/L4 执行、证据和发布校验手册 |
| `v5.8-Host-Runtime-Convergence-Analysis.md` | Phase 83 根因、目标架构、实现映射、证据分层与防退化分析附件 |
| `v5.8-Host-Runtime-Convergence-Design.md` | Phase 83 Host Runtime、原子证据、事件投影与设计权威目标设计 |
| `v5.8-Host-Runtime-Convergence-PLAN.md` | Phase 83 历史实施与产品验收计划；主控权以 Phase 85 权威设计为准 |
| `v5.8-Scenario-Audit-and-Resilience-Design.md` | 2026-08-29 全场景审计、跨边界不变量与剩余发布门禁 |
| `v5.8-Compact-Host-Control-Plane-Design.md` | T525 Canonical Action 与 compact 宿主控制视图 |
| `v5.8-Digest-Bound-Worker-Launch-Design.md` | T528 只传路径/摘要/权限的原生 Worker 启动合同 |
| `v5.8-Small-Project-Assurance-Fusion-Design.md` | T529 LEAF 小项目独立验收 Worker 融合设计 |
| `v5.8-Thin-Coordinator-and-Developer-Worker-Design.md` | T530-T532 历史薄协调器、Developer Worker 与成本验收设计 |
| `v5.8-Thin-Coordinator-and-Developer-Worker-PLAN.md` | T530-T533 历史 TDD 实施与条件决策计划；T533 后备路径已取消 |
| `v5.8-T533-Architecture-Decision-Review.md` | T533 历史架构决策记录与 T537-T544 待办 |
| `v5.8-Action-Scoped-Host-Context-Spec.md` | T533 条件后备的 Action-scoped Supervisor Spec |
| `v5.8-Main-Agent-Coordinator-Recovery-Design.md` | Phase 85 权威设计：主 Agent 唯一协调、Worker 所有权、异常恢复、预算 soft 和旧 Supervisor 退役 |
| `v5.8-Scheme-A-Convergence-Plan.md` | 方案 A 收敛设计：分层所有权、最佳实践映射、实施计划、EARS 与 E2E 发布门禁 |
| `v5.8-Automatic-Context-Governance.md` | Phase 70 自动 compaction、有界增量上下文与成本治理权威设计 |
| `v5.8-Session-Decoupling-Design.md` | Phase 64-67 历史状态恢复设计；日常 rollover 已由 Phase 70 纠偏，不属于当前运行规范 |
| `v5.8-Session-Decoupling-PLAN.md` | Phase 64-70 T302-T350 可执行实施计划 |
| `v5.8-Deep-Audit-Remediation-PLAN.md` | Phase 74 T368-T376 深度审计修复计划 |
| `v5.8-Deep-Audit-Report-2026-08-02.md` | Phase 75 自动门禁、风险和真实宿主准入证据 |
| `v5.8-Architecture-Baseline-and-Repair-Design.md` | Phase 78 架构事实、Gate 转移、义务覆盖与修复控制权威设计 |
| `v5.8-Architecture-Baseline-and-Repair-PLAN.md` | Phase 78 T387-T396 TDD 实施计划 |
| `incidents/2026-07-29-claude-146-tick-long-run.md` | 146-Tick 真跑事故事实、根因、任务映射与关闭标准 |
| `incidents/2026-07-30-claude-rc1-partial-run.md` | rc.1 部分真跑的跨进程状态、Gate、Usage 与成本缺陷 |
| `incidents/2026-07-30-claude-9-tick-evidence-chain.md` | 9-Tick 真跑的旧版本识别、Debug 编号、进度与版本溯源缺陷 |
| `incidents/2026-08-05-rc5-15-tick-architecture-gate-failure.md` | rc.5 15-Tick 的 Gate fail-open、架构事实丢失与错误修复路由事故 |
| `incidents/2026-08-09-hidden-state-stale-resume.md` | 隐藏 `.ae-state` 覆盖显式设计文档并错误恢复旧 B2 的事故 |
| `incidents/2026-08-11-gap-review-wizard-real-run.md` | Gap 批量决策、计划标识、Critic replay 与新项目证据事故及关闭证据 |
| `incidents/2026-08-24-critic-result-double-serialization.md` | Critic 嵌套字段二次序列化、宿主类型边界与停止报告缺口 |
| `incidents/2026-08-28-gate-disposition-chain.md` | Gate 处置映射遗漏导致人工 Gate 被错误执行的跨阶段断链 |
| `incidents/2026-08-28-outcome-journal-conflict-stall.md` | 同一 Action 重复回执、Outcome Journal 冲突与 Supervisor 停滞事故 |
| `incidents/2026-08-29-product-acceptance-boundary.md` | 终态验收边界、Gap 审批策略与浏览器能力预检 |
| `incidents/2026-08-30-worker-empty-output.md` | Worker 无结构化产出、失败映射与自动重试闭环 |
| `incidents/2026-08-30-supervisor-research-closure.md` | Supervisor 终态、Research 结果契约与纵向恢复闭环事故 |
| `incidents/2026-09-02-t719-native-result-bridge.md` | 原生 Worker 回包暂存、Build Identity 漂移与当前 L4 阻断证据 |
| `incidents/2026-09-03-real-host-l4-closure.md` | 候选 Build 双宿主真实 L4 终态与发布 evidence artifact 待补记录 |
| `incidents/2026-09-28-generation-reuse-boundary.md` | 跨会话 Worker generation 复用、空 native artifact 与租约清理后的恢复边界 |
| `IMPLEMENTATION-TRACKER.md` | 当前任务状态、优先级与 EARS 验收 |
| `2026-10-27-loop-followup-tracker.md` | T1519 起的 Worker 结果来源、宿主崩溃、L3 验收、并发发布与结构门禁明细；主 Tracker 分页，不改当前权威顺序 |
| `2026-11-23-loop-acceptance-design-review.md` | T1531 复核固定 L3 Canary 的同轮验收矛盾、分场景候选与切换前必须证明的真实宿主恢复路径；尚未改发布门槛 |
| `2026-11-24-loop-gap-analysis-and-execution-plan.md` | 当前十项差距、双宿主验收方案对比、六阶段执行计划与发布退出条件 |
| `2026-11-24-recovery-cutpoint-observation.md` | T1538 真实宿主受控恢复的只读切点观测合同与正反验收条件 |
| `2026-11-24-multi-run-product-evidence.md` | T1541 受控中断与新会话终态的多运行产品证据合同，现处实施设计阶段 |
| `2026-09-29-loop-design-implementation-audit.md` | 当前设计、代码分层、事故修复与未闭环发布证据的对照审计 |
| `2026-10-03-loop-comprehensive-remediation-plan.md` | T913 全面审计、证据驱动修复、L2 与双宿主真实 L3/L4 实施计划 |
| `HISTORY.md` | 历史里程碑与 Git 追溯入口 |

## 解释顺序

1. Phase 85 的宿主主控权、Worker 生命周期、预算和旧 Supervisor 退役以 Main Agent Coordinator Recovery Design 为准；与旧 T533 冲突时，本设计优先。
2. Phase 80、v5.6 和 v5.7 资产只用于历史演进审计；旧 checkpoint、Round、Supervisor 和迁移
   façade 不属于当前运行输入。当前实现以 D78 约束、EventStore/Reducer 和最新测试证据为准，
   不得从历史文档恢复已删除入口。
3. 上下文与日常会话行为以 Automatic Context Governance 为准；恢复语义再读取
   Session Decoupling，冲突时前者优先。
4. 实施顺序和任务状态以 PLAN 与 Tracker 为准。
5. 历史争议以 Git 记录追溯，不把旧报告继续保存在活动工作区。
6. 真实产品验收必须独立记录 `product_install`；archive smoke 通过不等于宿主产品通过。

## 维护规则

1. 修改架构前同步 BEACON、目标设计、计划和 Tracker。
2. 完成任务后记录新鲜验证，不用历史通过替代。
3. 被替代设计、测试报告和临时分析删除后由 Git 或外部备份承担恢复。
4. 设计与代码不一致时默认补齐代码，不通过降低设计标准消除差异。
