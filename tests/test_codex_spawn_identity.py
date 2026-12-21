import json
from pathlib import Path
from uuid import uuid4

import pytest


@pytest.mark.parametrize("case", ["valid", "parent", "child", "project", "duplicate", "sender"])
def test_resolve_only_unique_native_identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    from scripts.codex_spawn_identity import resolve_handles

    parent, child = str(uuid4()), str(uuid4())
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    day = tmp_path / "sessions/2026/12/21"
    day.mkdir(parents=True)
    meta = {"thread_source": "subagent", "id": "wrong" if case == "child" else child,
            "cwd": str(tmp_path if case == "project" else root), "agent_path": "/agent/dev",
            "parent_thread_id": "wrong" if case == "parent" else parent}
    data = json.dumps({"type": "session_meta", "payload": meta})
    (day / f"rollout-test-{child}.jsonl").write_text(data)
    if case == "duplicate":
        (day / f"rollout-other-{child}.jsonl").write_text(data)
    result = resolve_handles(root, [(parent, "wrong" if case == "sender" else parent, child)], {"/agent/dev"})
    assert result == (("/agent/dev",) if case == "valid" else (child,))
