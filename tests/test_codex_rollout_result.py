"""仅采集已正式观察且可唯一绑定的 Codex 原始回复。"""
import json
from pathlib import Path
from uuid import uuid4

import pytest

from auto_engineering.host.action_mapper_contracts import worker_fencing_token
from auto_engineering.host.host_run_lease import HostRunLease, HostRunLeaseStore
from auto_engineering.host.path_contract import worker_native_result_path, worker_outcome_path
from auto_engineering.host.worker_observation import WorkerObservationRecord


@pytest.mark.parametrize("case", [
    "valid", "parent", "project", "path", "generation", "ambiguous", "content", "unbound",
    "symlink", "nonterminal", "wrong_fence", "repeated", "plain",
])
def test_rollout_requires_unique_bound_original(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str,
) -> None:
    from auto_engineering.host.codex_rollout_result import capture_completed_rollout

    project = tmp_path / "project"
    project.mkdir()
    home = tmp_path / "codex"
    monkeypatch.setenv("CODEX_HOME", str(home))
    parent, child = str(uuid4()), str(uuid4())
    store = HostRunLeaseStore(project)
    store.save(HostRunLease("1.0", "thread", "action", "codex", parent, "build", "CONTINUE", True, False))
    lease = store.load()
    assert lease is not None
    record = WorkerObservationRecord(
        "1.1", "action", "dev", 1, worker_fencing_token("action", "dev", 1),
        "2026-12-20T12:00:00Z", "running" if case == "nonterminal" else "completed",
        1, True, "/agent/dev", "a" * 64 if case == "wrong_fence" else lease.fencing_token,
    )
    day = home / "sessions/2026/12/20"
    day.mkdir(parents=True)
    ref = worker_outcome_path("action", "dev", 1)
    private = project / ref
    private.parent.mkdir(parents=True)
    body = {"status": "completed", "worker_id": "dev", "payload": {"n": 1}, "summary": "完成"}
    private.write_text(json.dumps(body))
    if case == "content":
        body["payload"] = {"n": True}
    raw = "completed" if case == "plain" else " " + json.dumps(body, ensure_ascii=False) + "\n"
    meta = {"thread_source": "subagent", "id": child,
            "parent_thread_id": "other" if case == "parent" else parent,
            "cwd": str(tmp_path if case == "project" else project),
            "agent_path": "/other" if case == "path" else "/agent/dev"}
    call = {"type": "custom_tool_call", "name": "exec", "status": "completed",
            "input": "apply_patch " + (ref.replace("g1", "g2") if case == "generation" else ref)}
    events = [("session_meta", meta), ("response_item", call),
              ("event_msg", {"type": "task_complete", "last_agent_message": raw})]
    if case == "unbound":
        events.pop(1)
    if case == "repeated":
        events.append(events[-1])
    text = "".join(json.dumps({"type": kind, "payload": value}) + "\n" for kind, value in events)
    path = day / f"rollout-time-{child}.jsonl"
    if case == "symlink":
        path.symlink_to(tmp_path / "outside")
    path.write_text(text)
    if case == "ambiguous":
        (day / f"rollout-other-{child}.jsonl").write_text(text)
    capture_completed_rollout(project, record)
    target = project / worker_native_result_path("action", "dev", 1)
    if case == "valid":
        assert target.read_bytes() == raw.encode()
        assert Path(str(target) + ".capture.json").is_file()
    else:
        assert not target.exists()
