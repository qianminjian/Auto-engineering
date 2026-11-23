"""跨宿主用户文档的当前入口契约。"""

from pathlib import Path

import pytest

_ROOT = Path(__file__).parents[1]
_CURRENT_DOCS = (
    "README.md",
    "docs/USER_GUIDE.md",
    "docs/api-reference.md",
    "docs/PRODUCT-TRAINING-GUIDE.md",
)


@pytest.mark.parametrize("relative", _CURRENT_DOCS)
def test_current_docs_explain_both_host_entries(relative: str) -> None:
    content = (_ROOT / relative).read_text(encoding="utf-8")

    assert "Claude Code" in content
    assert "Codex" in content
    assert "/auto-engineering:dev-loop" in content
    assert "/ae:" not in content
    assert "$auto-engineering" in content


@pytest.mark.parametrize("relative", _CURRENT_DOCS)
def test_current_docs_include_doctor_and_minimal_tick(relative: str) -> None:
    content = (_ROOT / relative).read_text(encoding="utf-8")

    assert "ae-run doctor" in content
    assert 'ae-run dev-loop --init "需求"' in content


def test_current_capability_sections_do_not_advertise_retired_paths() -> None:
    readme = (_ROOT / "README.md").read_text(encoding="utf-8")
    user_intro = "\n".join(
        (_ROOT / "docs/USER_GUIDE.md").read_text(encoding="utf-8").splitlines()[:55]
    )
    api_intro = "\n".join(
        (_ROOT / "docs/api-reference.md").read_text(encoding="utf-8").splitlines()[:45]
    )
    training_intro = "\n".join(
        (_ROOT / "docs/PRODUCT-TRAINING-GUIDE.md")
        .read_text(encoding="utf-8")
        .splitlines()[:120]
    )

    assert "standalone_driver.py" not in readme
    assert "ae gate-check" not in readme
    assert "/ae:checkpoint" not in readme
    assert "v7.0 双驱动架构" not in user_intro
    assert "v5.5 Orchestrator" not in api_intro
    assert "Driver B" not in training_intro
    assert "Standalone 模式可直接嵌入流水线" not in training_intro


@pytest.mark.parametrize("relative", _CURRENT_DOCS)
def test_current_docs_contain_no_retired_command_examples(relative: str) -> None:
    content = (_ROOT / relative).read_text(encoding="utf-8")

    for retired in (
        "ae gate-check",
        "ae agent ",
        "ae checkpoint",
        "ae progress",
        "--standalone",
        "//auto-engineering:dev-loop",
    ):
        assert retired not in content


def test_skill_and_command_use_one_strict_spawn_algorithm() -> None:
    skill = (_ROOT / "skills/auto-engineering/SKILL.md").read_text(encoding="utf-8")
    command = (_ROOT / "commands/dev-loop.md").read_text(encoding="utf-8")

    for content in (skill, command):
        assert "action.spawn.invocations[]" in content
        assert "action.host_execution.workers" in content
        assert "action.host_execution.work_files" in content
        assert "--finalize-result" in content
        assert "work_files.outcomes" in content
        assert "丢弃上一 Action" in content
        assert "禁止重复输出全量 diff" in content
    assert "单 Worker 使用 `action.subagent_prompt`" not in command
    assert "action.spawn.agents[i].prompt_ref" not in command
    assert "action.spawn.agents[i].receipt_path" not in command


def test_skill_does_not_define_retired_legacy_action_import_path() -> None:
    skill = (_ROOT / "skills/auto-engineering/SKILL.md").read_text(encoding="utf-8")

    assert "历史 Action 只能由显式" not in skill
    assert "历史 Action 只能由当前" in skill
    assert "不得增加 replay/import 迁移入口" in skill
    assert "不得自动改写、丢弃或绕过唯一事实链" in skill


@pytest.mark.parametrize("relative", ("skills/auto-engineering/SKILL.md", "commands/dev-loop.md"))
def test_host_docs_recover_late_profile_gap_without_losing_active_action(
    relative: str,
) -> None:
    content = (_ROOT / relative).read_text(encoding="utf-8")

    assert "PROJECT_PROFILE_REVALIDATION_REQUIRED" in content
    assert "missing_capabilities" in content
    assert "state_preserved" in content
    assert "重新验证 ProjectProfile" in content
    assert "同一" in content
    assert "message_id" in content
    assert "resume_active_action" in content
    assert "重置 EventStore" in content


def test_skill_and_command_finalize_every_result_and_resolve_bundled_runner() -> None:
    skill = (_ROOT / "skills/auto-engineering/SKILL.md").read_text(encoding="utf-8")
    command = (_ROOT / "commands/dev-loop.md").read_text(encoding="utf-8")

    for content in (skill, command):
        assert "非 spawn" in content
        assert "operations.finalize.argv" in content
        assert "__AE_BUNDLED_RUNNER__" in content
        assert "operations.validate.argv" in content
        assert "operations.submit.argv" in content
        assert "不得调用裸 `ae-run`" in content
        assert "bundled runner" in content
    assert "AE_HOST_PLATFORM=<host-platform>" in skill
    assert "Codex 使用 `codex`" in skill
    assert "Claude Code 使用 `claude-code`" in skill
    assert "AE_HOST_PLATFORM=claude-code" in command


def test_action_gate_is_scoped_to_running_user_projects_not_plugin_maintenance() -> None:
    expected_scope = "维护 Auto-Engineering 本身时，不要求 Loop 给自己派单"
    for relative in ("skills/auto-engineering/SKILL.md", "commands/dev-loop.md"):
        content = (_ROOT / relative).read_text(encoding="utf-8")
        assert expected_scope in content


def test_recovery_design_does_not_treat_lease_expiry_as_owner_termination() -> None:
    design = (_ROOT / "design/v5.8-Main-Agent-Coordinator-Recovery-Design.md")
    content = design.read_text(encoding="utf-8")
    recovery_wait = content.split("### 7.1 等待到期", maxsplit=1)[1].split(
        "### 7.2 Worker 明确失败", maxsplit=1
    )[0]
    crash_recovery = content.split("### 7.5 `/clear`、宿主崩溃或任务彻底结束", maxsplit=1)[
        1
    ].split("### 7.6 外部资源不可用", maxsplit=1)[0]
    owner_lost_ears = content.split("## 12. EARS 验收条件", maxsplit=1)[1].split(
        "## 13. 实施顺序", maxsplit=1
    )[0]

    assert "租约过期本身不证明 owner 已终止" in recovery_wait
    assert "不得单独授权重跑" in recovery_wait
    assert "不得升代或重新执行缺失 Worker" in crash_recovery
    assert "租约过期、缺少心跳或 session id 变化本身不得作为该证明" in owner_lost_ears


def test_ci_installs_uv_before_first_uv_command() -> None:
    workflow = (_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    lint_job = workflow.split("  lint-and-test:", maxsplit=1)[1]
    setup_index = lint_job.index("- name: Install uv")
    first_uv_command = lint_job.index("uv run")

    assert setup_index < first_uv_command
