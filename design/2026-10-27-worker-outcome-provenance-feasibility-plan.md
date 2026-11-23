# Worker 私有结果来源核验 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. 本项目内联执行，避免并行进程扫描参考源码；未经用户请求不创建分支或提交。

**Goal:** 固定已发生的私有结果改写反例，并判定“同 Build 受限首次提交入口”能否安全取代现有 Worker 直写；本计划不切换产品协议。

**Architecture:** 第一阶段只增无副作用的守卫诊断测试，准确记录当前漏洞而非伪装已修复。第二阶段沿现有 Action→宿主启动→Worker→原生观察→Assembler 链核对身份时序、运行器可达性与旧 Action 兼容，给出可执行/不可执行判定；任何关键条件未证实，不进入 D71 切换。

**Tech Stack:** Python 3.11+、pytest、现有 `native_launch_guard`/Host Adapter/CLI；16G 内存约束下串行定向测试。

---

## 文件职责与边界

- 创建 `tests/test_worker_outcome_provenance_diagnostic.py`：仅验证当前守卫的可观察行为；永不执行其中的 Python 命令或写真实私有结果。
- 修改 `design/2026-10-27-worker-outcome-provenance-feasibility.md`：记录通过/未通过门槛与证据，维持 D54/D71/D79/D80 原决策。
- 修改 `design/IMPLEMENTATION-TRACKER.md`：先登记 T1519 进行中，验证后写入实际结果。
- 不改 `auto_engineering/host/native_launch_guard.py`、`action_mapper.py` 或 Assembler；不改用户测试项目、CI/CD、安装包及 BEACON 决策。

## Task 1：固定真实脚本形态与跨 Worker 误写

- [x] **Step 1: 创建无副作用诊断测试**

在 `tests/test_worker_outcome_provenance_diagnostic.py` 写入：

```python
"""诊断旧直写协议可观察的私有结果路径缺口；不执行工具命令。"""

from pathlib import Path

import pytest

from auto_engineering.host.native_launch_guard import validate_native_tool_call


@pytest.mark.parametrize("platform", ["claude-code", "codex"])
def test_python_heredoc_direct_write_is_currently_not_detected(
    tmp_path: Path, platform: str
) -> None:
    relative = ".ae-state/host-runtime/worker-outcomes/action-a-g1.json"
    command = (
        "python3 - <<'PY'\n"
        "import json\n"
        f"with open({str(tmp_path / relative)!r}, 'w') as target:\n"
        "    json.dump({'worker_id': 'a'}, target)\n"
        "PY"
    )
    validate_native_tool_call(
        platform=platform,
        tool_name="Bash",
        tool_input={"command": command},
        workers=[{"worker_id": "a", "outcome_path": relative}],
        project_root=tmp_path,
        worker_context=True,
    )
    assert not (tmp_path / relative).exists()


@pytest.mark.parametrize("platform", ["claude-code", "codex"])
def test_worker_context_currently_accepts_other_workers_bound_path(
    tmp_path: Path, platform: str
) -> None:
    a = ".ae-state/host-runtime/worker-outcomes/action-a-g1.json"
    b = ".ae-state/host-runtime/worker-outcomes/action-b-g1.json"
    validate_native_tool_call(
        platform=platform,
        tool_name="Write",
        tool_input={"file_path": str(tmp_path / b), "content": "{}"},
        workers=[
            {"worker_id": "a", "outcome_path": a},
            {"worker_id": "b", "outcome_path": b},
        ],
        project_root=tmp_path,
        worker_context=True,
    )
    assert not (tmp_path / b).exists()
```

这里的通过表示“当前守卫有缺口”，不是安全要求已实现。不得把测试改成 `xfail`、跳过或执行命令。其后若真正完成协议迁移，再把断言改为拒绝并先见红灯。

- [x] **Step 2: 串行运行诊断**

运行：`uv run pytest tests/test_worker_outcome_provenance_diagnostic.py -v --no-cov --timeout=60`。预期 4 passed；若不是，先核对项目当前守卫行为，再更新设计事实，不修改生产守卫凑绿。

- [x] **Step 3: 静态检查**

运行：`uv run ruff check tests/test_worker_outcome_provenance_diagnostic.py` 与 `git diff --check`。预期退出码 0。检查新文件无实际 `exec`/`subprocess`/`open(..., 'w')` 调用；命令字符串只作为守卫参数。

## Task 2：核对身份时序与提交入口交付

- [x] **Step 1: 沿单组件读取绑定链**

按顺序阅读 `auto_engineering/host/action_mapper_contracts.py` 的 Worker 启动提示、`auto_engineering/host/native_launch_runtime.py` 的 active Worker 投影、Codex/Claude Hook 的 spawn/Agent 观察写入点；每次只定位一处。运行：

```bash
rg -n 'native_worker_launch_prompt|native_worker_handle|agent_id|agentId|PostToolUse|PreToolUse' auto_engineering/host scripts/ae-host-run
```

仅阅读命中路径的相关 50–200 行，不扫描迁出的 `references/`。记录“首次可验证 native identity”在 Worker 首次工具调用之前还是之后；若只有 Worker 自报 ID，则身份门槛未过。

- [x] **Step 2: 核对运行器和恢复合同**

运行：

```bash
rg -n '__AE_BUNDLED_RUNNER__|AE_RUNNER|record-worker-outcome|native-status-only|worker_artifact_repair' auto_engineering/host scripts/ae-host-run scripts/build_release.py
```

判定 Worker 实际是否收到绑定当前 Build、仅能提交四字段的绝对命令模板；同时逐项核对旧 active Action、D79 修复、D80 早到事件、Codex status-only、提交数据与回执分步崩溃。任何一项无代码/真实宿主证据即标记“未证明”，不能推断通过。

- [x] **Step 3: 写入决策证据**

在 `design/2026-10-27-worker-outcome-provenance-feasibility.md` 的“宿主接收方案的未通过门槛”后追加一个简短表格，逐项列出文件行号/真实宿主证据、`已证明/未证明/不满足`、对切换的影响。若身份或运行器条件未满足，结论明确为“保留现有直写合同，暂不切换 D71”；只有全部条件满足，才另拟生产迁移计划并按 BEACON 审批。

## Task 3：更新状态并复核范围

- [x] **Step 1: 更新 T1519**：只写实际测试结果、证据路径与未过门槛；不要把诊断 4 passed 记为安全修复或 L3/L4 通过。
- [x] **Step 2: 复核**：`git diff --check`；`git status --short -- design/ tests/test_worker_outcome_provenance_diagnostic.py`；确认没有改生产协议、用户测试项目、CI/CD 或插件安装。

## 自检与后续门禁

本计划覆盖阶段一的两个已观察反例，以及阶段二的**现有代码静态核验**；未做隔离原型或真实宿主首次提交时序实验，因此不能宣称整个阶段二可行性已验收。阶段三生产切换仍受可行性门禁和新审批约束。D71 不降级，L3 自然 Architect 修复、L4 和 Codex 桌面 Hook 均仍是独立发布门禁。若后续隔离实验发现技术上不可唯一绑定首次提交，停止迁移，不用无穷重试或增加 Hook 命令关键词冒充解决。
