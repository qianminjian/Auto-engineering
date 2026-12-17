# Auto-Engineering v5.8.0-rc.5

跨 Claude Code / Codex 的 Tick-Based Discrete Invocation Loop Engineering 调度脚手架。

团队内部分发 (5-20 用户本地安装) — 不是 SaaS，不是个人工具。

## 当前入口

Auto-Engineering 只有一套 Host-neutral Tick 核心，两个宿主仅入口不同：

| 平台 | 用户入口 |
|------|---------|
| Claude Code | `/auto-engineering:dev-loop "需求"` |
| Codex | `$auto-engineering`，随后描述需求 |

从 GitHub 安装插件（由宿主原生 Marketplace 管理缓存）：

```bash
codex plugin marketplace add qianminjian/Auto-engineering
codex plugin add auto-engineering@auto-engineering

claude plugin marketplace add qianminjian/Auto-engineering --scope user
claude plugin install auto-engineering@auto-engineering --scope user
```

### GitHub 安装验收（macOS）

发布前在开发目录外准备空目录，用系统 Python 运行验收脚本。将下方提交号替换为
GitHub 当前 main 的完整 40 位提交号，脚本路径指向该提交的验收工具。

```bash
cd /path/to/empty-test-directory
python3 -I /path/to/scripts/github_install_probe.py --parent . --commit <完整提交号>
```

每个宿主分别从 GitHub 下载并安装，使用独立的用户目录、插件缓存、uv 缓存和空项目。
脚本检查市场提交、安装文件、首次启动、循环入口、Python 环境及包加载路径。
每步限时 180 秒。各目录的 `probe.jsonl` 保存耗时、退出码及核验后的相对路径。
只有最后的 `doctor` 使用模拟宿主信号。该检查不验证真实模型会话或正式发布包。
真实任务须在独立项目启动，使用 GitHub 安装的插件，按实际版本标识分别采集证据。
禁止将本地开发目录、自建包或其他版本的结果计入该次 GitHub 验收。

开发者需要运行本地门禁时，再执行源码安装后的最小验证：

```bash
uv sync
scripts/ae-run doctor
scripts/ae-run dev-loop --init "需求"
```

Runner 会把唯一的 Python/uv 运行时创建在目标项目 `.ae-state/.ae-runtime`；已安装
Marketplace 插件目录保持只读，不依赖插件缓存的写权限，也不调用全局旧 `ae`。

`--init` 只产生首个 action JSON；当前宿主 Agent 按 action 执行后，使用
`scripts/ae-run dev-loop --tick --result <result.json>` 推进，直到 Python 输出
`{"action":"done"}`。Python 引擎不直接调用 LLM。

## 中断后如何恢复

回到原项目，先请宿主查看当前任务状态。如果原会话仍在运行，回到该会话继续处理。遇到下列等待提示时，不要重复启动同一任务。

| 等待原因 | 如何处理 |
|---|---|
| `OWNER_SESSION_OWNERSHIP_UNCERTAIN` | 宿主还无法确认原会话结束。等它写入与当前任务匹配的停止报告。 |
| `WORKER_OWNERSHIP_UNCERTAIN` | 有子任务缺少可信的结束记录。在原会话核对这些子任务，等待宿主记录各自状态。 |

记录齐全后，请宿主从原任务继续。若原会话崩溃且无法取得记录，保留项目中的 `.ae-state`，向维护人员提供错误码和脱敏后的任务状态。不要删除锁、手填结束记录或仅凭进程消失判定任务可以重跑。

## 环境要求

- Python >= 3.12
- uv >= 0.5.0
- git >= 2.40
- sqlite3 >= 3.42

## 从源码安装

```bash
git clone https://github.com/qianminjian/Auto-engineering.git
cd Auto-engineering
uv sync
scripts/ae-run doctor
```

发布包包含 Claude Code 与 Codex 两套 manifest、Hook、规则和 Skill/Command；
安装到宿主后仍通过顶部“当前入口”进入同一循环。

## 架构

```
Host Adapter 层
  .claude-plugin/ + commands/  ──→ Claude Code
  .codex-plugin/ + skills/     ──→ Codex
  scripts/ae-run               ──→ 共享 CLI resolver

Host-neutral Core (auto_engineering/)
  loop/tick_orchestrator.py  — v5.6 Tick 主引擎
  loop/stages/               — 唯一 Stage Handler 路由
  loop/state_lifecycle.py    — 跨阶段重试的状态清理
  loop/event_store.py        — EventStore 事实源与恢复
  loop/guardrail.py          — 9 Guardrail (含 REDGuardrail/FreshGuardrail/RegressionGuardrail)
  loop/convergence.py        — 4 级收敛判定
  gates/                     — 7+1 道 Gate (safety→lint→type_check→audit→contract→test→build)
  prompts/                   — B12 中央提示词管理 (9 角色 + 8 片段)
```

## 设计文档

| 文档 | 内容 |
|------|------|
| `design/BEACON.md` | 当前目标、范围、决策和下一步（≤80 行） |
| `design/v5.6-Design-Loop.md` | 当前 Tick、Host Adapter、验证与 Release 契约 |
| `design/v5.7-Protocol-Kernel-Design.md` | 已批准的协议内核目标设计 |
| `design/v5.7-Protocol-Kernel-PLAN.md` | Phase 52-56 实施计划 |
| `design/IMPLEMENTATION-TRACKER.md` | 当前里程碑和新鲜验证证据 |
| `design/HISTORY.md` | 历史里程碑与 Git 追溯入口 |

## 测试

```bash
uv run pytest tests/ --no-cov --timeout=120 -q
<!-- test-baseline --> 3902 passed / 5 skipped; coverage 90.76% (T1442 协议拒绝安全分类与摘要隐私回归通过；真实宿主 L3/L4 仍未终态)
```

## 环境变量

所有功能开关集中在 `auto_engineering/config/feature_flags.py` FeatureManifest SSOT。运行 `ae doctor` 查看完整面板。

| 变量 | 默认 | 说明 |
|------|------|------|
| `AE_PII_ENABLED` | 1 | PII 四层防护总开关 |
| `AE_METRICS` | 0 | AI Coding 度量与自进化体系 |
| `AE_AUDIT_LOG` | 0 | LLM 调用审计日志 (JSONL) |
| `AE_DEBUG` | 0 | DebugTracer 诊断轨迹 |
| `AE_OTLP_ENDPOINT` | — | OTLP 分布式追踪导出 |
| `AE_GATE_TIMEOUT` | — | Gate 执行超时秒数 |
| `AE_PRODUCTION` | 0 | 生产安全模式（严格 REDGuardrail） |
| `AE_TOKEN_TRACKING` | 0 | 逐 Tick Token JSONL 采集 |

完整 Manifest 通过 `ae doctor` 查看。

## 许可

MIT
