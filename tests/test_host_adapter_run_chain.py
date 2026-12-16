"""真实适配器进程的中断回执与独立接续回执。"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from auto_engineering.build_identity import current_build_identity
from tests.subprocess_env import build_test_subprocess_env
from tests.test_ae_host_run_preflight import _prepare_adapter


@pytest.mark.skipif(os.name == "nt", reason="ae-host-run 是 POSIX 脚本")
@pytest.mark.parametrize("early_interrupt", [False, True])
def test_adapter_records_interrupted_first_run_and_distinct_resume(
    tmp_path: Path, early_interrupt: bool,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    adapter, _, _ = _prepare_adapter(project)
    # 在测试副本中让首次中断确定发生于进程身份登记前。
    if early_interrupt:
        script = adapter.read_text(encoding="utf-8")
        register = '    if ! load_host_identity; then'
        assert script.count(register) == 1
        adapter.write_text(script.replace(register, """
    if [ "$RESUME_EXISTING" -eq 0 ]; then
        n=0
        while [ ! -f "$PROJECT_ROOT/host-ready" ]; do
            n=$((n + 1))
            [ "$n" -lt 300 ] || exit 75
            sleep 0.05
        done
        kill -TERM "$$"
    fi
""" + register), encoding="utf-8")
    build_id = current_build_identity()
    host_driver = tmp_path / "lease_host.py"
    host_driver.write_text(
        "import json, os, time\n"
        "from pathlib import Path\n"
        "from auto_engineering.host.host_run_lease import HostRunLease, HostRunLeaseStore, fencing_token_for\n"
        "from auto_engineering.loop.event_store import SQLiteEventStore\n"
        "from auto_engineering.loop.events import LoopEvent, LoopEventType\n"
        "root = Path.cwd()\n"
        "session = os.environ['CLAUDE_CODE_SESSION_ID']\n"
        "HostRunLeaseStore(root).save(HostRunLease(\n"
        "    schema_version='1.0', thread_id='thread-1', action_message_id='action-1',\n"
        "    platform='claude-code', host_session_id=session,\n"
        "    build_id=os.environ['AE_REQUIRED_BUILD_ID'], disposition='CONTINUE',\n"
        "    continuation_required=True, yield_allowed=False,\n"
        "    fencing_token=fencing_token_for('action-1', session, 1),\n"
        "))\n"
        "with SQLiteEventStore(root / '.ae-state/events.db') as store:\n"
        "    store.append([LoopEvent.create(thread_id='thread-1', sequence=0,\n"
        "        event_type=LoopEventType.ACTION_ISSUED,\n"
        "        payload={'action':{'message_id':'action-1','action':'architect'}},\n"
        "        correlation_id='thread-1')])\n"
        "(root / 'host-ready').write_text('ready')\n"
        "print(json.dumps({'type':'result','session_id':session,'is_error':True,"
        "'terminal_reason':'interrupted','stop_reason':'tool_use'}), flush=True)\n"
        "while True: time.sleep(1)\n",
        encoding="utf-8",
    )
    env = build_test_subprocess_env({
        "FAKE_BUILD_ID": build_id,
        "AE_HOST_PLATFORM": "claude-code",
        "CLAUDE_CODE_SESSION_ID": "first-session",
    })
    first_output = project / "first.jsonl"
    process = subprocess.Popen(
        [sys.executable, "-c",
         "import os,signal,sys; signal.signal(signal.SIGTERM,signal.SIG_DFL); "
         "os.execv(sys.argv[1],sys.argv[1:])",
         str(adapter), "--project-root", str(project),
         "--output", str(first_output), "--expect-build-id", build_id,
         "--", sys.executable, str(host_driver)],
        cwd=project, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        deadline = time.monotonic() + 15
        while not (project / "host-ready").exists() and time.monotonic() < deadline:
            assert process.poll() is None
            time.sleep(0.05)
        assert (project / "host-ready").exists()
        if not early_interrupt:
            process.send_signal(signal.SIGTERM)
        process.wait(timeout=35)
        assert process.returncode == 130, process.stderr.read()
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=35)

    evidence = project / ".ae-state/product-evidence"
    interrupt = json.loads((evidence / "adapter-interrupt.json").read_text())
    assert interrupt["run_nonce"] == json.loads(
        (evidence / "project-start.json").read_text()
    )["run_nonce"]
    assert interrupt["action_message_id"] == "action-1"
    assert interrupt["exit_code"] == 130
    assert not (evidence / "adapter-run.json").exists()

    second = subprocess.run(
        [str(adapter), "--project-root", str(project),
         "--output", str(project / "second.jsonl"),
         "--expect-build-id", build_id, "--resume-existing",
         "--", "/usr/bin/true"],
        cwd=project,
        env=build_test_subprocess_env({
            "FAKE_BUILD_ID": build_id,
            "AE_HOST_PLATFORM": "claude-code",
            "CLAUDE_CODE_SESSION_ID": "second-session",
        }),
        capture_output=True, text=True, timeout=35, check=False,
    )
    assert second.returncode == 0, second.stderr
    starts = list((evidence / "resume-runs").glob("*.start.json"))
    assert len(starts) == 1
    resume_start = json.loads(starts[0].read_text())
    assert resume_start["run_nonce"] != interrupt["run_nonce"]
    finish = evidence / "resume-runs" / f"{resume_start['run_nonce']}.finish.json"
    assert json.loads(finish.read_text())["exit_code"] == 0
