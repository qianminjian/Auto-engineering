"""设计驱动任务在受控宿主退出后仍从原 Action 接续。"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from scripts.recovery_cutpoint_controller import attempt_recovery_interrupt
from tests.subprocess_env import build_test_subprocess_env


@pytest.mark.skipif(os.name == "nt", reason="ae-host-run 是 POSIX 脚本")
def test_design_entry_reuses_action_after_controlled_host_exit(tmp_path: Path) -> None:
    """新会话用相同设计入口时不创建第二个任务。"""

    repository = Path(__file__).parents[1]
    project = tmp_path / "project"
    project.mkdir()
    (project / "src").mkdir()
    (project / "tests").mkdir()
    (project / "pyproject.toml").write_text(
        "[project]\nname='design-entry-recovery'\n", encoding="utf-8"
    )
    shutil.copyfile(
        repository / "tests" / "fixtures" / "golden" / "l3_canary_design.md",
        project / "design.md",
    )

    requirement = "按 design.md 验证受控退出后的设计驱动接续"
    host_driver = tmp_path / "fake_host_driver.py"
    host_driver.write_text(
        """import json
import subprocess
import sys
import time
from pathlib import Path

root = Path.cwd()
runner, requirement = sys.argv[1:3]
completed = subprocess.run(
    [runner, "dev-loop", "--init", requirement, "--design-doc", "design.md",
     "--project-root", str(root)],
    capture_output=True, text=True, check=True,
)
action = json.loads(completed.stdout.strip().splitlines()[-1])
(root / "initial-action.json").write_text(json.dumps(action))
(root / "host-ready").write_text("ready")
while True:
    time.sleep(1)
""",
        encoding="utf-8",
    )

    adapter = repository / "scripts" / "ae-host-run"
    runner = repository / "scripts" / "ae-run"
    process = subprocess.Popen(
        [
            sys.executable, "-c",
            "import os, signal, sys; signal.signal(signal.SIGTERM, signal.SIG_DFL); "
            "os.execv(sys.argv[1], sys.argv[1:])",
            str(adapter), "--project-root", str(project),
            "--output", str(project / "host-stream.jsonl"),
            "--auto-resume", "--max-resumes", "1",
            "--", sys.executable, str(host_driver), str(runner), requirement,
        ],
        cwd=project,
        env=build_test_subprocess_env({
            "AE_HOST_PLATFORM": "claude-code",
            "CLAUDE_CODE_SESSION_ID": "design-old-session",
        }),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 15
        while not (project / "host-ready").exists() and time.monotonic() < deadline:
            assert process.poll() is None, "适配器在首个 Action 前已退出"
            time.sleep(0.05)
        assert (project / "host-ready").exists()
        original = json.loads((project / "initial-action.json").read_text())
        assert original["action"] != "error"
        assert process.poll() is None

        process.send_signal(signal.SIGTERM)
        process.wait(timeout=35)
        assert process.returncode == 130
        bridge_result = json.loads(
            (project / "host-stream.jsonl.stop-report.json").read_text()
        )
        assert bridge_result["reason_code"] == "HOST_PROCESS_INTERRUPTED"

        resumed = subprocess.run(
            [
                str(runner), "dev-loop", "--init", requirement,
                "--design-doc", "design.md", "--project-root", str(project),
            ],
            cwd=project,
            env=build_test_subprocess_env({
                "AE_HOST_PLATFORM": "claude-code",
                "CLAUDE_CODE_SESSION_ID": "design-new-session",
            }),
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        assert resumed.returncode == 0, (resumed.stdout, resumed.stderr)
        action = json.loads(resumed.stdout.strip().splitlines()[-1])
        assert action["thread_id"] == original["thread_id"]
        assert action["message_id"] == original["message_id"]
        assert action.get("execution_generation") == original.get("execution_generation")
        assert action["action"] == original["action"]

        with (project / "design.md").open("a", encoding="utf-8") as stream:
            stream.write("\n- 受控测试追加的设计变更。\n")
        changed = subprocess.run(
            [
                str(runner), "dev-loop", "--init", requirement,
                "--design-doc", "design.md", "--project-root", str(project),
            ],
            cwd=project,
            env=build_test_subprocess_env({
                "AE_HOST_PLATFORM": "claude-code",
                "CLAUDE_CODE_SESSION_ID": "design-new-session",
            }),
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        assert changed.returncode == 0, (changed.stdout, changed.stderr)
        gate = json.loads(changed.stdout.strip().splitlines()[-1])
        assert gate["thread_id"] == original["thread_id"]
        assert gate["action"] == "gate"
        assert gate["gate"]["id"] == "state_reconciliation"
    finally:
        if process.poll() is None:
            process.send_signal(signal.SIGTERM)
            process.wait(timeout=35)


@pytest.mark.skipif(os.name == "nt", reason="ae-host-run 是 POSIX 脚本")
@pytest.mark.parametrize("record_outcome", [True, False])
def test_design_entry_accepts_recorded_architect_after_adapter_exit(
    tmp_path: Path, record_outcome: bool,
) -> None:
    """设计驱动的已记录 Architect 在新会话复用并接受原 Action。"""
    repository = Path(__file__).parents[1]
    project = tmp_path / "project"
    project.mkdir()
    (project / "src").mkdir()
    (project / "tests").mkdir()
    (project / "pyproject.toml").write_text("[project]\nname='design-recovery'\n")
    (project / "design.md").write_text(
        "## B1 音色克隆\n\n### C1 上传\n明确上传契约。\n", encoding="utf-8"
    )
    requirement = "按 design.md 完成设计驱动恢复验证"
    host_driver = tmp_path / "design_host.py"
    host_driver.write_text(
        """import json
import subprocess
import sys
import time
from pathlib import Path

root = Path.cwd()
runner, requirement, record_outcome = sys.argv[1:4]
def call(*args):
    completed = subprocess.run(
        [runner, 'dev-loop', *args, '--project-root', str(root)],
        capture_output=True, text=True, check=True, timeout=15,
    )
    return json.loads(completed.stdout.strip().splitlines()[-1])

gap = call('--init', requirement, '--design-doc', 'design.md')
files = gap['host_execution']['work_files']
payload = root / files['coordinator_result']
payload.parent.mkdir(parents=True, exist_ok=True)
payload.write_text(json.dumps({
    'gaps': [], 'section_findings': [{
        'section_ref': '§C1', 'verdict': 'clear',
        'evidence': ['上传契约明确且可验证。'],
    }],
}, ensure_ascii=False))
call('--finalize-result', str(payload), '--output-result', str(root / files['result']))
call('--validate-result', str(root / files['result']))
action = call('--tick', '--result', str(root / files['result']))
worker = action['host_execution']['workers'][0]
assert action['stage'] == 'architect'
private = root / worker['outcome_path']
private.parent.mkdir(parents=True, exist_ok=True)
plan = {
    'plan': ('按原设计完成上传组件的实现、测试、契约验证、类型检查、'
             '构建验收、最终交付审计，并保留完整可重放的审计证据。'),
    'batch_plan': [{
        'batch_id': 'B1', 'component': '上传',
        'design_item_refs': ['C1-1'],
        'tasks': [{
            'id': 'B1-T1', 'description': '实现上传组件',
            'kind': 'implementation', 'module_ref': '上传',
            'file_targets': ['src/upload.py'], 'depends_on': [],
        }],
    }],
    'file_list': ['src/upload.py'], 'contracts': {},
}
private.write_text(json.dumps({
    'worker_id': worker['worker_id'], 'status': 'completed',
    'payload': plan, 'summary': 'isolated Architect completed',
}, ensure_ascii=False))
if record_outcome == 'yes':
    call('--record-worker-outcome', '--worker-id', worker['worker_id'],
         '--worker-status', 'completed', '--native-worker-handle', 'design-native-1',
         '--actual-model', 'fake-host-model', '--isolation-evidence', 'fresh_context')
(root / 'initial-action.json').write_text(json.dumps(action))
(root / 'architect-plan.json').write_text(json.dumps(plan, ensure_ascii=False))
(root / 'worker-spawns').write_text('1')
(root / 'worker-recorded').write_text('ready')
while True:
    time.sleep(1)
""",
        encoding="utf-8",
    )
    runner = repository / "scripts" / "ae-run"
    process = subprocess.Popen(
        [sys.executable, "-c",
         "import os, signal, sys; signal.signal(signal.SIGTERM, signal.SIG_DFL); "
         "os.execv(sys.argv[1], sys.argv[1:])",
         str(repository / "scripts" / "ae-host-run"),
         "--project-root", str(project), "--output", str(project / "host-stream.jsonl"),
         "--auto-resume", "--max-resumes", "1", "--", sys.executable,
         str(host_driver), str(runner), requirement,
         "yes" if record_outcome else "no"],
        cwd=project,
        env=build_test_subprocess_env({
            "AE_HOST_PLATFORM": "claude-code",
            "CLAUDE_CODE_SESSION_ID": "design-worker-old-session",
        }),
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True,
    )
    try:
        deadline = time.monotonic() + 20
        while not (project / "worker-recorded").exists() and time.monotonic() < deadline:
            assert process.poll() is None, "Architect 结果记录前宿主已退出"
            time.sleep(0.05)
        assert (project / "worker-recorded").exists()
        original = json.loads((project / "initial-action.json").read_text())
        worker = original["host_execution"]["workers"][0]
        original_hash = hashlib.sha256(
            (project / worker["outcome_path"]).read_bytes()
        ).hexdigest()
        from auto_engineering.loop.event_store import SQLiteEventStore

        with SQLiteEventStore(project / ".ae-state" / "events.db") as events:
            before_events = len(events.load_stream(original["thread_id"]))

        observed = subprocess.run(
            [str(runner), "dev-loop", "--status", "--format", "json",
             "--project-root", str(project)],
            cwd=project,
            env=build_test_subprocess_env({
                "AE_HOST_PLATFORM": "claude-code",
                "CLAUDE_CODE_SESSION_ID": "design-worker-old-session",
            }),
            capture_output=True, text=True, timeout=15,
        )
        assert observed.returncode == 0, observed.stderr
        cutpoint = json.loads(observed.stdout.strip().splitlines()[-1])[
            "recovery_cutpoint"
        ]
        assert cutpoint["ready"] is record_outcome
        if record_outcome:
            assert cutpoint["action_message_id"] == original["message_id"]
            assert cutpoint["execution_generation"] == original["execution_generation"]
            assert cutpoint["worker_ids"] == [worker["worker_id"]]
            wrong_session = subprocess.run(
                [str(runner), "dev-loop", "--status", "--format", "json",
                 "--project-root", str(project)],
                cwd=project,
                env=build_test_subprocess_env({
                    "AE_HOST_PLATFORM": "claude-code",
                    "CLAUDE_CODE_SESSION_ID": "another-session",
                }),
                capture_output=True, text=True, timeout=15,
            )
            assert wrong_session.returncode == 0, wrong_session.stderr
            assert json.loads(wrong_session.stdout.strip().splitlines()[-1])[
                "recovery_cutpoint"
            ]["ready"] is False
        with SQLiteEventStore(project / ".ae-state" / "events.db") as events:
            assert len(events.load_stream(original["thread_id"])) == before_events
        assert hashlib.sha256((project / worker["outcome_path"]).read_bytes()).hexdigest() == original_hash

        if record_outcome:
            def observe_again() -> dict:
                result = subprocess.run(
                    [str(runner), "dev-loop", "--status", "--format", "json",
                     "--project-root", str(project)],
                    cwd=project,
                    env=build_test_subprocess_env({
                        "AE_HOST_PLATFORM": "claude-code",
                        "CLAUDE_CODE_SESSION_ID": "design-worker-old-session",
                    }),
                    capture_output=True, text=True, timeout=15,
                )
                assert result.returncode == 0, result.stderr
                return json.loads(result.stdout.strip().splitlines()[-1])[
                    "recovery_cutpoint"
                ]

            interruption = attempt_recovery_interrupt(
                process=process, candidate=cutpoint, observe=observe_again,
                project_root=project, adapter_output=project / "host-stream.jsonl",
            )
            assert interruption["status"] == "stop_confirmed"
        else:
            interruption = attempt_recovery_interrupt(
                process=process, candidate=cutpoint,
                observe=lambda: cutpoint,
                project_root=project, adapter_output=project / "host-stream.jsonl",
            )
            assert interruption["status"] == "missed"
            assert process.poll() is None
            process.send_signal(signal.SIGTERM)
            process.wait(timeout=35)
        assert process.returncode == 130
        bridge = json.loads((project / "host-stream.jsonl.stop-report.json").read_text())
        report = json.loads((project / bridge["stop_report_path"]).read_text())
        assert report["action_message_id"] == original["message_id"]
        assert report["thread_id"] == original["thread_id"]
        assert report["lease_cleared"] is True

        env = build_test_subprocess_env({
            "AE_HOST_PLATFORM": "claude-code",
            "CLAUDE_CODE_SESSION_ID": "design-worker-new-session",
        })
        def call(*args: str) -> dict:
            completed = subprocess.run(
                [str(runner), "dev-loop", *args, "--project-root", str(project)],
                cwd=project, env=env, capture_output=True, text=True, timeout=15,
            )
            assert completed.returncode == 0, (completed.stdout, completed.stderr)
            return json.loads(completed.stdout.strip().splitlines()[-1])

        resumed = call("--init", requirement, "--design-doc", "design.md")
        assert resumed["thread_id"] == original["thread_id"]
        assert resumed["message_id"] == original["message_id"]
        assert resumed["execution_generation"] == original["execution_generation"]
        if not record_outcome:
            assert resumed["host_execution"]["recovery"]["status"] != "native_outcomes_ready"
            assert resumed["host_execution"]["recovery"]["spawn_permitted"] is False
            assert (project / "worker-spawns").read_text() == "1"
            from auto_engineering.loop.event_store import SQLiteEventStore

            with SQLiteEventStore(project / ".ae-state" / "events.db") as events:
                stream = events.load_stream(original["thread_id"])
            assert not any(
                event.event_type.value == "ResultAccepted"
                and event.causation_id == original["message_id"]
                for event in stream
            )
            return
        assert resumed["host_execution"]["recovery"]["status"] == "native_outcomes_ready"
        assert resumed["host_execution"]["recovery"]["spawn_permitted"] is False
        assert "workers" not in resumed["host_execution"]
        assert (project / "worker-spawns").read_text() == "1"
        assert hashlib.sha256((project / worker["outcome_path"]).read_bytes()).hexdigest() == original_hash

        files = resumed["host_execution"]["work_files"]
        coordinator = project / files["coordinator_result"]
        coordinator.parent.mkdir(parents=True, exist_ok=True)
        coordinator.write_text((project / "architect-plan.json").read_text())
        result = project / files["result"]
        finalized = call("--finalize-result", str(coordinator), "--output-result", str(result))
        assert finalized["causation_id"] == original["message_id"], {
            "message_id": finalized.get("message_id"),
            "action": finalized.get("action"),
            "stage": finalized.get("stage"),
            "rejection": finalized.get("result_rejection"),
        }
        call("--validate-result", str(result))
        next_action = call("--tick", "--result", str(result))
        assert next_action["message_id"] != original["message_id"]
        after_acceptance = call("--status", "--format", "json")
        assert after_acceptance["recovery_cutpoint"]["ready"] is False

        with SQLiteEventStore(project / ".ae-state" / "events.db") as events:
            stream = events.load_stream(original["thread_id"])
        assert sum(
            event.event_type.value == "ResultAccepted"
            and event.causation_id == original["message_id"]
            for event in stream
        ) == 1
        assert sum(
            event.event_type.value == "ActionIssued"
            and event.payload["action"]["message_id"] == original["message_id"]
            for event in stream
        ) == 1
        assert (project / "worker-spawns").read_text() == "1"
    finally:
        if process.poll() is None:
            process.send_signal(signal.SIGTERM)
            process.wait(timeout=35)
