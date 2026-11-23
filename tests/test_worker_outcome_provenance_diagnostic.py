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
