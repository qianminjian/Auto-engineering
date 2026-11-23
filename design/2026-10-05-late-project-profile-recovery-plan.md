# 开发前项目能力复检与恢复计划（2026-10-05 已获用户确认）

## 目标和证据

目标仍是 Auto-Engineering Loop 一次启动持续运行到真实终态，不是修测试项目的业务代码。2026-10-05 Claude L3 Canary 在独立项目完成 Architect、启动 Developer 并写出代码和测试后，因新建 `src/tagkit/__init__.py` 而触发 `python_packaging` 缺口；`TickOrchestrator._restore_loaded_state` 抛出 `PROJECT_PROFILE_REVALIDATION_REQUIRED`，外层宿主适配器退出 75。开发结果未获 Core 接受，不能算 L3 通过。现场在 `/Users/minjianq/Documents/06-Mi-Model-Rule/ae-loop-acceptance-2026-10-05/claude-canary/`。

原因：初始 Setup 时还没有 regular package，ProjectProfile 因而允许缺少 `[build-system]`；Architect 随后把 `src/tagkit/__init__.py` 列入开发计划，但进入 Developer 前没有按计划预检包装能力。Worker 建包后，跨进程恢复才发现缺口；恢复入口既没有返回可修复 Action，也不能继续验证原 Result。

## 方案比较

| 方案 | 做法 | 优点 | 风险与代价 |
|---|---|---|---|
| A（推荐） | Architect 计划确定后、签发 Developer Worker 前，按计划文件目标识别将创建的 Python regular package。若尚无有效 PEP 517 包装配置，沿现有单 Tick/EventStore 路径签发 `project_setup_required`；Setup 只补工程能力和包初始化标记，通过真实 `uv build` 后回到未开始的 Developer。对意外晚出现的缺口返回带缺失项的稳定诊断，保留 Action/Worker 证据，不重启 Worker。 | 满足现有设计“业务 Worker 前补齐打包能力”，修复此次真跑路径；不建立第二个 Loop。 | 涉及阶段返回与 EventStore 事件，需要覆盖幂等、恢复、Setup 范围和已完成 Worker 保护。 |
| B | 只强化 Developer Worker 提示，要求建包时顺手补齐 `[build-system]` 并执行 `uv build`。 | 改动小。 | 依赖模型遵守提示；同类遗漏仍会卡住，不满足一次启动可靠闭环，不能作为最终方案。 |

不采用删除包初始化文件、手工改 Canary、跳过 ProjectProfile 校验或把旧 profile 当作新能力的办法；这些会降低验证标准。

## 计划变更范围

1. `tests/test_project_setup_protocol.py` 与必要的 CLI 回归：先复现“Architect 计划包目标→Developer 前签发 Setup→Setup 完成后回到同一开发批次”；再覆盖不建包的脚本项目、未完成 Setup 的重复恢复、晚出现缺口不误报成功。
2. `auto_engineering/loop/tick_orchestrator.py`、`auto_engineering/loop/project_setup_service.py` 和必要的 ProjectProfile/Action 构建代码：只增加计划感知预检及既有阶段恢复，不另建调度器；EventStore 仍是唯一事实源。
3. 若跨进程返回阶段必须持久化，再改 `auto_engineering/engine/state.py` 及相应 EventStore/Reducer 测试；不能只靠进程内变量或重新解析聊天历史。
4. 定向 RED→GREEN、串行全量测试和覆盖率、Ruff/mypy/L2；重新构建同一候选制品并分别安装，使用两个全新的独立 Canary 项目复验。旧失败现场只作诊断，不当成功证据；双宿主 L3 通过后才进入 L4。

## EARS 验收标准

- While Architect 已接受的计划包含新的 Python package `__init__.py`, when Core 准备签发首个 Developer Action, the system shall 在原生 Worker 启动前验证 PEP 517 配置；缺失时签发唯一 `project_setup_required`，不得先启动业务 Worker。
- While 计划触发的 Setup 正在执行, when 宿主提交完成 Result, the system shall 重新探测 ProjectProfile 并执行真实构建门禁；通过后以 EventStore 事实返回原开发批次，不重复 Architect 或重置任务。
- While Setup 未通过或重复恢复, when 宿主再次请求 Action, the system shall 保留原 Setup 身份或按既有有界失败规则签发下一 Action，不凭文本声明放行 Developer。
- While Developer 已产生原生 Worker 结果, when 项目后来出现未规划的能力缺口, the system shall 保留当前 Action、私有/native 证据及原始缺失项，返回稳定可诊断状态；不得抛无界 traceback、丢弃结果或重启同一 Worker。
- While 同一 Build 在独立 Codex/Claude Canary 项目运行, when 两边完成真实宿主 L3, the system shall 用 EventStore、Worker 回执和宿主原生输出证明连续终态；archive smoke 或测试项目手工修复均不能替代。
