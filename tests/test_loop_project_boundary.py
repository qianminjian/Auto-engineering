"""从宿主调用入口验证项目边界与结果提交。"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from auto_engineering.host import HostPlatform
from auto_engineering.host.native_launch_guard import (
    NativeLaunchGuardError,
    guard_active_native_tool_call,
)


def guard(root: Path, name: str, **arguments: str) -> None:
    guard_active_native_tool_call(
        {"tool_name": name, "tool_input": arguments},
        project_root=root, platform=HostPlatform.CODEX,
    )


@pytest.mark.parametrize("operation", ["Add File", "Delete File", "Update File", "Move to"])
@pytest.mark.parametrize("target", ["../tests/a.py", "link/not-yet/a.py", "sibling"])
def test_rejects_any_external_patch_member(tmp_path: Path, operation: str, target: str) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / "link").symlink_to(tmp_path, target_is_directory=True)
    if target == "sibling":
        target = str(tmp_path / " project" / "pyproject.toml")
    patch = f"*** Begin Patch\n*** Update File: safe.py\n*** {operation}: {target}\n*** End Patch"
    with pytest.raises(NativeLaunchGuardError, match="NATIVE_WRITE_OUTSIDE_PROJECT"):
        guard(root, "apply_patch", patch=patch)


@pytest.mark.parametrize("arguments", [{}, {"file_path": "ok", "path": "../outside"}])
def test_rejects_missing_or_conflicting_write_paths(tmp_path: Path, arguments: dict[str, str]) -> None:
    with pytest.raises(NativeLaunchGuardError, match="AE_STATE_MUTATION_UNPARSEABLE"):
        guard(tmp_path, "Write", **arguments)


def test_keeps_relative_writes_and_body_text_inside_project(tmp_path: Path) -> None:
    guard(tmp_path, "apply_patch", patch="*** Begin Patch\n*** Add File: src/a b.py\n+../x\n*** End Patch")


def test_external_directory_entry_linking_back_to_project_is_rejected(tmp_path: Path) -> None:
    root = tmp_path / "app"
    root.mkdir()
    link = tmp_path / "outside"
    link.symlink_to(root / "inside")
    with pytest.raises(NativeLaunchGuardError, match="NATIVE_WRITE_OUTSIDE_PROJECT"):
        guard(root, "Write", file_path=str(link))


def test_raw_patch_and_nested_input_are_checked(tmp_path: Path) -> None:
    patch = "*** Begin Patch\n*** Add File: ../escape\n+x\n*** End Patch"
    for value in (patch, {"input": patch}):
        with pytest.raises(NativeLaunchGuardError, match="NATIVE_WRITE_OUTSIDE_PROJECT"):
            guard_active_native_tool_call(
                {"tool_name": "apply_patch", "tool_input": value},
                project_root=tmp_path, platform=HostPlatform.CODEX,
            )


@pytest.mark.parametrize("name", ["Bash", "shell", "command_execution"])
def test_wrong_submit_rejected_before_core(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setattr(
        "auto_engineering.host.runtime_driver.HostRunLeaseStore.load",
        lambda _: SimpleNamespace(platform="codex", disposition="CONTINUE", action_message_id="a"),
    )
    work = ".ae-state/host-runtime/work/a/"
    cmd = "scripts/ae-run dev-loop --tick --result "
    with pytest.raises(NativeLaunchGuardError, match="NATIVE_SUBMIT_INTERMEDIATE"):
        guard(tmp_path, name, command=cmd + work + "outcomes.json")
    guard(tmp_path, name, command=cmd + work + "result.json")


def test_codex_evidence_rejects_external_changes_even_after_completion(tmp_path: Path) -> None:
    from scripts.l3_host_output import L3HostOutputError, _codex_jsonl

    def stream(target: str) -> bytes:
        events = [
            {"type": "thread.started", "thread_id": "t"},
            {"type": "turn.started"},
            {"type": "item.completed", "item": {
                "type": "file_change", "status": "completed",
                "changes": [{"path": "src/a.py"}, {"path": target}],
            }},
            {"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}},
        ]
        return b"\n".join(json.dumps(event).encode() for event in events)

    assert _codex_jsonl(stream("tests/a.py"), completed=True, root=tmp_path) == ("t",)
    with pytest.raises(L3HostOutputError, match="L3_CODEX_WRITE_OUTSIDE_PROJECT"):
        _codex_jsonl(stream("../tests/a.py"), completed=True, root=tmp_path)
