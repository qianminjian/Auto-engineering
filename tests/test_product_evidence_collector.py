"""真实产品证据采集器的事实绑定回归。"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from auto_engineering.engine.state import EngineState
from auto_engineering.host.action_mapper_contracts import worker_fencing_token
from auto_engineering.host.attempt_manifest import (
    attempt_manifest_path,
    finish_attempt,
    start_attempt,
)
from auto_engineering.host.host_run_lease import HostRunLease, fencing_token_for
from auto_engineering.host.native_result_capture import capture_bound_native_result
from auto_engineering.host.outcome_journal import OutcomeJournal
from auto_engineering.host.path_contract import worker_native_result_path
from auto_engineering.host.run_chain import (
    finish_resume,
    record_first_interrupt,
    start_resume,
)
from auto_engineering.host.stop_report import HostStopReport, HostStopReportStore
from auto_engineering.host.worker_observation import (
    WorkerObservationContract,
    WorkerObservationRecord,
    observation_relative_path,
)
from auto_engineering.loop.design_decision_ledger import (
    DecisionScope,
    DesignDecision,
    DesignDecisionLedger,
)
from auto_engineering.loop.event_store import SQLiteEventStore
from auto_engineering.loop.events import LoopEvent, LoopEventType
from auto_engineering.metrics.usage import UsageRecord
from scripts import build_release
from scripts.business_gate_contract import (
    BUSINESS_GATE_COMMANDS,
    BusinessGateContractError,
    validate_loop_source_root,
)
from scripts.canary_recovery import CanaryRecoveryError, validate_terminal_event_order
from scripts.collect_product_evidence import (
    EvidenceCollectionError,
    _native_result_manifest,
    _read_canary_evidence,
    _read_project_start_evidence,
    _unexpected_stop_report_count,
    _usage_receipts,
    collect_product_evidence,
)
from scripts.generate_business_evidence import (
    BusinessEvidenceGenerationError,
    generate_business_evidence,
)
from scripts.product_acceptance import (
    ProductAcceptanceError,
    evaluate_host_evidence,
    evaluate_release_evidence,
)
from tests.release_archive_fixtures import create_candidate_archive
from tests.test_run_chain import _first_run

_collector_module = importlib.import_module("scripts.collect_product_evidence")
_acceptance_module = importlib.import_module("scripts.product_acceptance")
_CANDIDATE_CONTENT_BY_BUILD_ID: dict[str, str] = {}


def test_collector_reads_two_run_start_proof_without_normal_first_receipt(
    tmp_path: Path,
) -> None:
    output, _, _ = _first_run(tmp_path)
    started = json.loads(
        (tmp_path / ".ae-state/product-evidence/project-start.json").read_text()
    )["captured_at_epoch"]
    record_first_interrupt(
        tmp_path, output, build_id="build-1", nonce="a" * 32,
        started_at=started,
    )
    second_output = tmp_path / "second.jsonl"
    start_resume(
        tmp_path, second_output, build_id="build-1",
        nonce="b" * 32, started_at=int(time.time()),
    )
    second_output.write_text("second native output\n", encoding="utf-8")
    finish_resume(tmp_path, nonce="b" * 32, exit_code=0)

    proof = _read_project_start_evidence(tmp_path, runtime_preflight={
        "source": {"path": ".ae-state/product-evidence/build-identity.json"},
        "build_id": "build-1",
    })

    assert proof["run_chain"]["mode"] == "two_run_recovery"
    assert proof["run_chain"]["host_outputs"] == [
        "host-output.jsonl", "second.jsonl",
    ]
    assert "run_receipt" not in proof


@pytest.mark.parametrize("post_terminal_event", [
    LoopEventType.LOOP_FAILED.value,
    LoopEventType.STAGE_ADVANCED.value,
])
def test_canary_rejects_non_usage_events_after_completion(
    post_terminal_event: str,
) -> None:
    with pytest.raises(CanaryRecoveryError, match="CANARY_EVENTS_AFTER_TERMINAL"):
        validate_terminal_event_order([
            LoopEventType.LOOP_INITIALIZED.value,
            LoopEventType.LOOP_COMPLETED.value,
            post_terminal_event,
        ])


def test_canary_allows_usage_after_completion() -> None:
    validate_terminal_event_order([
        LoopEventType.LOOP_INITIALIZED.value,
        LoopEventType.LOOP_COMPLETED.value,
        LoopEventType.USAGE_RECORDED.value,
    ])


def test_loop_fact_collector_opens_event_store_read_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = EngineState(thread_id="thread-evidence-readonly")
    database = tmp_path / ".ae-state" / "events.db"
    database.parent.mkdir(parents=True)
    with SQLiteEventStore(database) as store:
        store.append([LoopEvent.create(
            thread_id=state.thread_id,
            sequence=0,
            event_type=LoopEventType.LOOP_INITIALIZED,
            payload={"state": state.to_dict()},
            correlation_id=state.thread_id,
        )])

    original_store = _collector_module.SQLiteEventStore
    read_only_values: list[bool | None] = []

    def open_event_store(path: str | Path, **kwargs: Any) -> SQLiteEventStore:
        read_only_values.append(kwargs.get("read_only"))
        return original_store(path, **kwargs)

    monkeypatch.setattr(_collector_module, "SQLiteEventStore", open_event_store)
    thread_id, facts = _collector_module._read_loop_facts(tmp_path)

    assert thread_id == state.thread_id
    assert facts[0]["event_type"] == LoopEventType.LOOP_INITIALIZED.value
    assert read_only_values == [True]


def test_loop_fact_collector_rejects_state_directory_symlink_escape(
    tmp_path: Path,
) -> None:
    external_state = tmp_path / "external-state"
    external_state.mkdir()
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / ".ae-state").symlink_to(external_state, target_is_directory=True)

    with pytest.raises(
        EvidenceCollectionError,
        match="PROJECT_EVENT_STORE_PATH_INVALID",
    ):
        _collector_module._read_loop_facts(project_root)


def _fixture_installation_registry(
    root: Path,
    host: str,
    build_id: str,
    content_sha256: str,
) -> dict[str, str | int]:
    marketplace_root = root / f"registry/{host}/marketplace"
    if host == "codex":
        plugin_root = marketplace_root / "plugins/auto-engineering"
        source_kind = "local"
    else:
        plugin_root = root / f"registry/{host}/cache/auto-engineering"
        source_kind = "directory"
    marketplace_plugin_root = (
        plugin_root if host == "codex"
        else marketplace_root / "plugins/auto-engineering"
    )
    plugin_root.mkdir(parents=True, exist_ok=True)
    raw_build = json.dumps({
        "version": build_id.split("+", 1)[0],
        "build_id": build_id,
        "content_sha256": content_sha256,
    }).encode()
    (plugin_root / "build-info.json").write_bytes(raw_build)
    marketplace_root.mkdir(parents=True, exist_ok=True)
    if host == "claude-code":
        marketplace_plugin_root.mkdir(parents=True, exist_ok=True)
        (marketplace_plugin_root / "build-info.json").write_bytes(raw_build)
        manifest_root = marketplace_root / ".claude-plugin"
        manifest_root.mkdir(parents=True, exist_ok=True)
        (manifest_root / "marketplace.json").write_text(
            json.dumps({
                "name": "auto-engineering",
                "plugins": [{
                    "name": "auto-engineering",
                    "version": build_id.split("+", 1)[0],
                    "source": "./plugins/auto-engineering",
                }],
            }),
            encoding="utf-8",
        )
    return {
        "schema_version": "1.1",
        "host": host,
        "host_cli_path": str(
            (root / "fake-host-bin" / ("codex" if host == "codex" else "claude"))
            .resolve()
        ),
        "marketplace_name": "auto-engineering",
        "marketplace_source_kind": source_kind,
        "marketplace_root": str(marketplace_root.resolve()),
        "plugin_id": "auto-engineering@auto-engineering",
        "plugin_root": str(plugin_root.resolve()),
        "marketplace_plugin_root": str(marketplace_plugin_root.resolve()),
        "build_id": build_id,
        "content_sha256": content_sha256,
        "build_info_sha256": hashlib.sha256(raw_build).hexdigest(),
        "build_info_bytes": len(raw_build),
        "cli_signature": {
            "verification_status": "verified",
            "platform": "macos",
            "executables": [{
                "path": str(root / "fake-host-bin" / f"{host}-native"),
                "authority": (
                    "Developer ID Application: OpenAI OpCo, LLC (2DC432GLL2)"
                    if host == "codex"
                    else "Developer ID Application: Anthropic PBC (Q6L2SF6YDW)"
                ),
                "team_identifier": (
                    "2DC432GLL2" if host == "codex" else "Q6L2SF6YDW"
                ),
                "cdhash": "a" * 40,
            }],
        },
    }


@pytest.fixture(autouse=True)
def _stub_live_installation_probe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def probe(
        host: str,
        *,
        expected_build_id: str,
        expected_content_sha256: str,
        runner: object | None = None,
    ) -> dict[str, object]:
        return _fixture_installation_registry(
            tmp_path,
            host,
            expected_build_id,
            expected_content_sha256,
        )

    monkeypatch.setattr(_collector_module, "probe_installed_plugin", probe)


def _record(action_id: str, stage: str) -> UsageRecord:
    return UsageRecord(
        thread_id="thread-1",
        session_id="session-1",
        tick=2,
        stage=stage,
        worker="main",
        input_units=10,
        cache_read_units=5,
        cache_write_units=0,
        output_units=2,
        provider="openai",
        model="test-model",
        usage_source="codex-rollout",
        estimated=False,
        action_message_id=action_id,
        host_context_id=f"context-{action_id}",
        round_trips=1,
    )


def _record_single_claude_attempt(output: Path) -> None:
    raw = output.read_bytes()
    output.write_bytes(b"")
    start_attempt(output, index=0)
    output.write_bytes(raw)
    finish_attempt(output, index=0, exit_code=0)


def test_usage_receipts_reject_unbound_usage() -> None:
    record = replace(_record("action-1", "architect"), action_message_id=None)
    action = {
        "message_id": "action-1",
        "stage": "architect",
    }
    with pytest.raises(EvidenceCollectionError, match="USAGE_ACTION_BINDING_MISSING"):
        _usage_receipts(
            usage_records=[record],
            thread_id="thread-1",
            actions=[action],
            build_id="5.8.0-rc.5+sha256." + "a" * 16,
            host="codex",
            cost_usd=None,
        )


def test_usage_receipts_preserve_each_host_context_and_sum_round_trips() -> None:
    """同一 Action 的多 context usage 必须保留来源并可核对累计量。"""
    records = [
        replace(
            _record("action-architect", "architect"),
            input_units=11,
            output_units=2,
            host_context_id="host-context-main",
        ),
        replace(
            _record("action-architect", "architect"),
            input_units=17,
            output_units=3,
            host_context_id="host-context-worker",
        ),
        replace(
            _record("action-architect", "architect"),
            input_units=5,
            output_units=1,
            round_trips=2,
            host_context_id="host-context-main",
        ),
        replace(
            _record("action-developer", "developer"),
            input_units=23,
            output_units=5,
            host_context_id="host-context-developer",
        ),
        replace(
            _record("action-critic", "critic"),
            input_units=31,
            output_units=7,
            host_context_id="host-context-critic",
        ),
    ]

    receipts, totals = _usage_receipts(
        usage_records=records,
        thread_id="thread-1",
        actions=[
            {"message_id": "action-architect", "stage": "architect"},
            {"message_id": "action-developer", "stage": "developer"},
            {"message_id": "action-critic", "stage": "critic"},
        ],
        build_id="5.8.0-rc.5+sha256." + "a" * 16,
        host="codex",
        cost_usd=None,
    )

    assert {receipt["host_context_id"] for receipt in receipts} == {
        "host-context-main:action-architect",
        "host-context-worker:action-architect",
        "host-context-developer:action-developer",
        "host-context-critic:action-critic",
    }
    assert totals["input_tokens"] == 87
    assert totals["output_tokens"] == 18
    assert totals["host_context_count"] == 4
    assert totals["round_trips"] == 6
    assert sum(receipt["usage"]["round_trips"] for receipt in receipts) == 6
    main_receipt = next(
        receipt for receipt in receipts
        if receipt["provider_context_id"] == "host-context-main"
    )
    assert main_receipt["usage"]["input_tokens"] == 16
    assert main_receipt["usage"]["round_trips"] == 3


def test_usage_receipts_reject_action_without_usage_even_when_stage_is_covered() -> None:
    actions = [
        {"message_id": "action-architect", "stage": "architect", "spawn": {}},
        {"message_id": "action-developer-1", "stage": "developer", "spawn": {}},
        {"message_id": "action-developer-2", "stage": "developer", "spawn": {}},
        {"message_id": "action-critic", "stage": "critic", "spawn": {}},
    ]
    records = [
        _record("action-architect", "architect"),
        _record("action-developer-1", "developer"),
        _record("action-critic", "critic"),
    ]

    with pytest.raises(
        EvidenceCollectionError, match="USAGE_ACTION_COVERAGE_INCOMPLETE"
    ):
        _usage_receipts(
            usage_records=records,
            thread_id="thread-1",
            actions=actions,
            build_id="5.8.0-rc.5+sha256." + "a" * 16,
            host="codex",
            cost_usd=None,
        )


def test_usage_receipts_reject_record_for_unknown_action() -> None:
    actions = [
        {"message_id": "action-architect", "stage": "architect"},
        {"message_id": "action-developer", "stage": "developer"},
        {"message_id": "action-critic", "stage": "critic"},
    ]
    records = [
        _record("action-architect", "architect"),
        _record("action-developer", "developer"),
        _record("action-critic", "critic"),
        _record("action-not-issued", "developer"),
    ]

    with pytest.raises(EvidenceCollectionError, match="USAGE_ACTION_UNKNOWN"):
        _usage_receipts(
            usage_records=records,
            thread_id="thread-1",
            actions=actions,
            build_id="5.8.0-rc.5+sha256." + "a" * 16,
            host="codex",
            cost_usd=None,
        )


def test_native_manifest_discovers_private_result_when_event_action_is_canonical(
    tmp_path: Path,
) -> None:
    """宿主私有 worker path 不会被误要求出现在 Core canonical Action。"""

    from auto_engineering.host.path_contract import worker_native_result_path

    action = {
        "message_id": "architect-action",
        "stage": "architect",
        "spawn": {"invocations": [{"worker_id": "architect-0"}]},
    }
    native_path = tmp_path / worker_native_result_path(
        "architect-action", "architect-0", 2
    )
    native_path.parent.mkdir(parents=True, exist_ok=True)
    native_path.write_text(
        '{"worker_id":"architect-0","status":"completed",'
        '"payload":{}}\n',
        encoding="utf-8",
    )

    manifest = _native_result_manifest(tmp_path, [action])

    assert manifest == [{
        "action_message_id": "architect-action",
        "worker_id": "architect-0",
        "path": native_path.relative_to(tmp_path).as_posix(),
        "sha256": hashlib.sha256(native_path.read_bytes()).hexdigest(),
        "bytes": native_path.stat().st_size,
    }]


@pytest.mark.parametrize("generation", [1, 2])
def test_native_manifest_accepts_bound_plain_completion(
    tmp_path: Path, generation: int,
) -> None:
    from auto_engineering.host.action_mapper_contracts import worker_fencing_token
    from auto_engineering.host.native_result_capture import capture_bound_native_result

    message_id = "architect-action"
    worker_id = "architect-0"
    native_ref = worker_native_result_path(message_id, worker_id, generation)
    action = {
        "message_id": message_id,
        "spawn": {"invocations": [{"worker_id": worker_id}]},
    }
    capture_bound_native_result(
        tmp_path,
        action_message_id=message_id,
        worker_id=worker_id,
        execution_generation=generation,
        fencing_token=worker_fencing_token(message_id, worker_id, generation),
        native_result_ref=native_ref,
        raw_envelope=b"completed",
    )

    manifest = _native_result_manifest(tmp_path, [action])

    assert manifest[0]["sha256"] == hashlib.sha256(b"completed").hexdigest()
    assert manifest[0]["bytes"] == len(b"completed")

    (tmp_path / f"{native_ref}.capture.json").unlink()
    with pytest.raises(EvidenceCollectionError, match="NATIVE_RESULT_EVIDENCE_INVALID"):
        _native_result_manifest(tmp_path, [action])


def test_native_manifest_rejects_bound_path_drift(tmp_path: Path) -> None:
    action = {
        "message_id": "action-native-binding",
        "execution_generation": 2,
        "fencing_token": "f" * 64,
        "spawn": {"invocations": [{"worker_id": "worker-1"}]},
        "host_execution": {
            "workers": [{
                "worker_id": "worker-1",
                "native_result_path": ".ae-state/host-runtime/native-results/stale.json",
                "execution_generation": 2,
                "fencing_token": "f" * 64,
            }],
        },
    }
    stale = tmp_path / ".ae-state/host-runtime/native-results/stale.json"
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.write_text('{"verdict":"APPROVE"}', encoding="utf-8")

    with pytest.raises(EvidenceCollectionError, match="NATIVE_RESULT_EVIDENCE_BINDING_INVALID"):
        _native_result_manifest(tmp_path, [action])


def _create_candidate(path: Path) -> tuple[str, str]:
    archive, build_id, content_sha256 = create_candidate_archive(path)
    _CANDIDATE_CONTENT_BY_BUILD_ID[build_id] = content_sha256
    return str(archive), build_id


def _create_loop_candidate(path: Path) -> tuple[str, str]:
    source_root = Path(__file__).parents[1]
    archive = build_release.build_archive(source_root, path / "loop-candidate.tar.gz")
    identity = build_release._build_info(source_root)
    build_id = str(identity["build_id"])
    _CANDIDATE_CONTENT_BY_BUILD_ID[build_id] = str(identity["content_sha256"])
    return str(archive), build_id


def _fixture_gate_commands() -> dict[str, list[str]]:
    return {name: list(command) for name, command in BUSINESS_GATE_COMMANDS.items()}


def _stub_business_gate_runner(
    monkeypatch: pytest.MonkeyPatch,
    *,
    return_codes: dict[str, int] | None = None,
    observed_commands: list[list[str]] | None = None,
) -> list[Path]:
    import scripts.generate_business_evidence as generator

    observed_cwds: list[Path] = []
    codes = return_codes or {}
    calls = 0

    def run(command: list[str], *, cwd: Path, **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        nonlocal calls
        observed_cwds.append(Path(cwd))
        if observed_commands is not None:
            observed_commands.append(list(command))
        name = tuple(BUSINESS_GATE_COMMANDS)[calls]
        calls += 1
        output = f"{name}: test stub\n".encode()
        return subprocess.CompletedProcess(command, codes.get(name, 0), output, b"")

    monkeypatch.setattr(generator.subprocess, "run", run)
    return observed_cwds


def _set_business_gate_profile(
    root: Path, commands: dict[str, list[str]],
) -> None:
    source_package = root / "src" / "loop_fixture"
    source_package.mkdir(parents=True, exist_ok=True)
    (source_package / "__init__.py").write_text("", encoding="utf-8")
    (root / "tests").mkdir(parents=True, exist_ok=True)
    raw_commands = "\n".join(
        f"{profile_name} = {json.dumps(commands[gate])}"
        for gate, profile_name in (
            ("typecheck", "type_check"),
            ("unit_test", "test"),
            ("build", "build"),
        )
    )
    (root / "pyproject.toml").write_text(
        "[project]\nname = \"loop-fixture\"\nversion = \"0.1.0\"\n\n"
        "[build-system]\nrequires = [\"hatchling\"]\n"
        "build-backend = \"hatchling.build\"\n\n"
        "[tool.hatch.build.targets.sdist]\n"
        "exclude = [\"/.ae-state\", \"/.ae-runtime\", \"/.venv\", \"/dist\", "
        "\"/build\", \"/_scratch\", \"/**/__pycache__\"]\n\n"
        "[tool.hatch.build.targets.wheel]\npackages = [\"src/loop_fixture\"]\n\n"
        f"[tool.auto-engineering.commands]\n{raw_commands}\n",
        encoding="utf-8",
    )


def _create_project(
    root: Path,
    build_id: str,
    *,
    host: str = "codex",
    architect_recovery: bool = True,
    design_text: str = "# Fixture binding decision\n",
    single_run_receipt: bool = True,
    thread_id: str = "thread-1",
    bound_native_results: bool = False,
    extra_architect_recovery: bool = False,
    extra_critic_action: bool = False,
    omit_usage_stage: str | None = None,
    on_architect_issued: Callable[[Path, str], None] | None = None,
) -> None:
    _set_business_gate_profile(root, _fixture_gate_commands())
    state = root / ".ae-state"
    (state / "host-runtime" / "outcomes").mkdir(parents=True)
    product_evidence = state / "product-evidence"
    product_evidence.mkdir(parents=True)
    content_sha256 = _CANDIDATE_CONTENT_BY_BUILD_ID[build_id]
    (product_evidence / "build-identity.json").write_text(
        json.dumps({
            "version": build_id.split("+", 1)[0],
            "build_id": build_id,
            "source_kind": "packaged",
            "content_sha256": content_sha256,
        }),
        encoding="utf-8",
    )
    started_at = int(time.time())
    run_nonce = "0123456789abcdef0123456789abcdef"
    (product_evidence / "project-start.json").write_text(
        json.dumps({
            "schema_version": "2.0",
            "state_root_preexisting": False,
            "captured_at_epoch": started_at,
            "run_nonce": run_nonce,
        }),
        encoding="utf-8",
    )
    if single_run_receipt:
        (product_evidence / "adapter-run.json").write_text(
            json.dumps({
                "schema_version": "1.0",
                "run_nonce": run_nonce,
                "started_at_epoch": started_at,
                "finished_at_epoch": started_at + 1,
                "exit_code": 0,
            }),
            encoding="utf-8",
        )
    state_projection = EngineState(thread_id=thread_id, current_stage="architect")
    event_store = SQLiteEventStore(state / "events.db")
    actions = []
    sequence = 1
    design_source = root / "design.md"
    design_source.write_text(design_text, encoding="utf-8")
    design_digest = hashlib.sha256(design_source.read_bytes()).hexdigest()
    design_ledger = DesignDecisionLedger(
        (
            DesignDecision(
                decision_id="FIXTURE-D1",
                source_ref="design.md",
                scope=DecisionScope.CURRENT,
                statement="Keep fixture behavior deterministic",
                classification="binding",
                change_policy="explicit_user_approval",
            ),
        ),
        source_sha256=design_digest,
        source_ref="design.md",
    )
    (state / "design-decision-ledger.json").write_text(
        json.dumps(design_ledger.to_dict()), encoding="utf-8",
    )
    event_store.append([LoopEvent.create(
            thread_id=thread_id, sequence=0,
            event_type=LoopEventType.LOOP_INITIALIZED,
            payload={"state": state_projection.to_dict()},
            correlation_id=thread_id,
        )])
    action_specs = [("architect", "architect-action", "architect-0")]
    if extra_architect_recovery:
        action_specs.append(("architect", "architect-action-2", "architect-1"))
    action_specs.extend([
        ("developer", "developer-action", "developer-0"),
        ("critic", "critic-action", "critic-0"),
    ])
    if extra_critic_action:
        action_specs.append(("critic", "critic-action-2", "critic-0"))
    for stage, action_id, worker_id in action_specs:
        generation = 1
        fencing_token = worker_fencing_token(action_id, worker_id, generation)
        observation_path = observation_relative_path(
            action_id, worker_id, generation,
        ).as_posix()
        action = {
            "action": stage,
            "message_id": action_id,
            "stage": stage,
            "thread_id": thread_id,
            "extensions": {"ae": {"runtime_revision": {"engine_build_id": build_id}}},
            "spawn": {"invocations": [{"worker_id": worker_id}]},
            "worker_execution_identity": {
                "inherit_parent_context": False,
                "may_drive_loop": False,
                "may_spawn_workers": False,
                "role": "worker",
                "stage": stage,
            },
            "host_execution": {
                "worker_observation": WorkerObservationContract.for_platform(
                    host,
                ).to_dict(),
                "workers": [{
                    "worker_id": worker_id,
                    "execution_generation": generation,
                    "fencing_token": fencing_token,
                    "observation_path": observation_path,
                    "native_result_path": (
                        worker_native_result_path(
                            action_id, worker_id, generation,
                        )
                    ),
                }],
            },
        }
        if stage == "architect" and architect_recovery:
            action["host_execution"]["recovery"] = {
                "status": "worker_outcomes_committed",
                "spawn_permitted": False,
                "required_operation": "repair_coordinator_then_finalize",
            }
        actions.append(action)
        action_event = LoopEvent.create(
            thread_id=thread_id, sequence=sequence,
            event_type=LoopEventType.ACTION_ISSUED,
            payload={"action": action}, correlation_id=thread_id,
        )
        if stage == "architect":
            event_store.commit_tick(
                events=[action_event], state=state_projection, action=action,
            )
            if on_architect_issued is not None and action_id == "architect-action":
                on_architect_issued(root, action_id)
        else:
            event_store.append([action_event])
        sequence += 1
        rejection_sha256 = hashlib.sha256(
            f"fixture-rejection:{action_id}".encode()
        ).hexdigest()
        if stage == "architect" and architect_recovery:
            event_store.append([LoopEvent.create(
                thread_id=thread_id, sequence=sequence,
                event_type=LoopEventType.RESULT_REJECTION_RECORDED,
                payload={
                    "action_message_id": action_id,
                    "candidate_sha256": rejection_sha256,
                    "candidate_result_message_id": f"rejected-result-{action_id}",
                    "error_code": "ARCHITECT_PLAN_INVALID",
                    "violations": [],
                    "rejection_source": "core_result",
                },
                correlation_id=thread_id, causation_id=action_id,
            )])
            sequence += 1
        event_store.append([LoopEvent.create(
            thread_id=thread_id, sequence=sequence,
            event_type=LoopEventType.RESULT_ACCEPTED,
            payload={"result_message_id": f"result-{action_id}"},
            correlation_id=thread_id, causation_id=action_id,
        )])
        sequence += 1
        (state / "host-runtime" / "outcomes" / f"{action_id}.json").write_text(
            json.dumps({
                "schema_version": "1.1",
                "status": "accepted",
                "action_message_id": action_id,
                "attempt": 2 if stage == "architect" and architect_recovery else 1,
                "repairable": False,
                "fingerprint": f"fixture-{action_id}",
                "result": {
                    "message_id": f"result-{action_id}",
                    "causation_id": action_id,
                },
                "accepted_result_message_id": f"result-{action_id}",
                "rejection_history": ([{
                    "error_code": "ARCHITECT_PLAN_INVALID",
                    "violations": [],
                    "candidate_sha256": rejection_sha256,
                    "candidate_result_message_id": f"rejected-result-{action_id}",
                    "rejection_source": "core_result",
                }] if stage == "architect" and architect_recovery else []),
                "outcomes": [{
                    "worker_id": worker_id,
                    "execution_generation": generation,
                    "fencing_token": fencing_token,
                    "native_worker_handle": f"native-{action_id}-{worker_id}",
                    "status": "completed",
                }],
            }),
            encoding="utf-8",
        )
        native_path = root / worker_native_result_path(
            action_id, worker_id, generation,
        )
        native_raw = b'{"content": [{"type": "text", "text": "{}"}]}\n'
        if bound_native_results:
            capture_bound_native_result(
                root,
                action_message_id=action_id,
                worker_id=worker_id,
                execution_generation=generation,
                fencing_token=fencing_token,
                native_result_ref=worker_native_result_path(
                    action_id, worker_id, generation,
                ),
                raw_envelope=native_raw,
            )
        else:
            native_path.parent.mkdir(parents=True, exist_ok=True)
            native_path.write_bytes(native_raw)
        observation = WorkerObservationRecord(
            schema_version="1.0",
            action_message_id=action_id,
            worker_id=worker_id,
            execution_generation=generation,
            fencing_token=fencing_token,
            observed_at="2026-10-06T00:00:00Z",
            native_status="completed",
            wait_attempt=2 if host == "codex" else 0,
            owner_known=True,
            native_worker_handle=f"native-{action_id}-{worker_id}",
        )
        observation_file = root / observation_path
        observation_file.parent.mkdir(parents=True, exist_ok=True)
        observation_file.write_text(
            json.dumps(observation.to_dict()), encoding="utf-8",
        )
    event_store.append([LoopEvent.create(
        thread_id=thread_id,
        sequence=sequence,
        event_type=LoopEventType.ARCHITECTURE_BASELINE_ACCEPTED,
        payload={"baseline": {
            "baseline_id": "fixture-baseline",
            "design_decision_evidence": {
                "semantic_enforcement": "full",
                "source_ref": "design.md",
                "source_sha256": design_digest,
                "impacts": [{
                    "decision_id": "FIXTURE-D1",
                    "impact": "preserve",
                }],
            },
        }},
        correlation_id=thread_id,
    )])
    sequence += 1
    terminal = {
        "action": "done",
        "message_id": "done-action",
        "tick": 6,
        "verdict": "GOAL_ACHIEVED",
        "stage": "system_deep_audit",
        "extensions": {"ae": {"runtime_revision": {"engine_build_id": build_id}}},
        "acceptance_summary": {
            "scope": "core",
            "status": "core_verified_product_unverified",
            "release_eligible": False,
            "verified_checks": [
                "design_coverage", "system_deep_audit", "project_gates",
                "task_verification",
            ],
            "unverified_items": ["product_business_acceptance"],
            "coverage": {"verified": 4, "total": 4},
        },
    }
    event_store.append([LoopEvent.create(
        thread_id=thread_id, sequence=sequence,
        event_type=LoopEventType.ACTION_ISSUED,
        payload={"action": terminal}, correlation_id=thread_id,
    )])
    sequence += 1
    event_store.append([LoopEvent.create(
        thread_id=thread_id, sequence=sequence,
        event_type=LoopEventType.LOOP_COMPLETED,
        payload={"action": "done", "verdict": "GOAL_ACHIEVED", "tick": terminal["tick"]},
        correlation_id=thread_id, causation_id="done-action",
    )])
    sequence += 1
    for stage, action_id, _worker_id in action_specs:
        if omit_usage_stage in ("*", stage):
            continue
        record = _record(action_id, stage)
        event_store.append([LoopEvent.create(
            thread_id=thread_id, sequence=sequence,
            event_type=LoopEventType.USAGE_RECORDED,
            payload={"usage": {
                "session_id": record.session_id, "tick": record.tick,
                "stage": record.stage, "worker": record.worker,
                "input_units": record.input_units,
                "cache_read_units": record.cache_read_units,
                "cache_write_units": record.cache_write_units,
                "output_units": record.output_units,
                "provider": record.provider, "model": record.model,
                "usage_source": record.usage_source,
                "estimated": record.estimated,
                "core_payload_bytes": record.core_payload_bytes,
                "action_message_id": record.action_message_id,
                "host_context_id": record.host_context_id,
                "round_trips": record.round_trips,
                "host_contexts": [{
                    "host_context_id": record.host_context_id,
                    "input_tokens": record.input_units,
                    "cache_read_tokens": record.cache_read_units,
                    "cache_write_tokens": record.cache_write_units,
                    "output_tokens": record.output_units,
                    "model": record.model,
                    "round_trips": record.round_trips,
                }],
            }}, correlation_id=thread_id,
        )])
        sequence += 1
    event_store.close()


def _mutate_first_action(root: Path, mutate) -> None:
    """测试辅助：通过完整 payload hash 修改唯一 EventStore 事件。"""
    database = root / ".ae-state" / "events.db"
    connection = sqlite3.connect(database)
    row = connection.execute(
        "SELECT payload_json FROM loop_events "
        "WHERE event_type = 'ActionIssued' ORDER BY sequence LIMIT 1"
    ).fetchone()
    assert row is not None
    payload = json.loads(row[0])
    mutate(payload["action"])
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    connection.execute(
        "UPDATE loop_events SET payload_json = ?, payload_sha256 = ? "
        "WHERE event_type = 'ActionIssued' AND sequence = 1",
        (encoded, hashlib.sha256(encoded.encode("utf-8")).hexdigest()),
    )
    connection.commit()
    connection.close()


def _strip_host_execution_from_actions(root: Path) -> None:
    """模拟 D78：EventStore 仅保存 canonical Action，不保存宿主投影。"""
    database = root / ".ae-state" / "events.db"
    connection = sqlite3.connect(database)
    rows = connection.execute(
        "SELECT event_id, payload_json FROM loop_events "
        "WHERE event_type = 'ActionIssued'"
    ).fetchall()
    for event_id, raw_payload in rows:
        payload = json.loads(raw_payload)
        payload["action"].pop("host_execution", None)
        encoded = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        connection.execute(
            "UPDATE loop_events SET payload_json = ?, payload_sha256 = ? "
            "WHERE event_id = ?",
            (encoded, hashlib.sha256(encoded.encode("utf-8")).hexdigest(), event_id),
        )
    connection.commit()
    connection.close()


def _bind_outcome_journals_to_worker_observations(root: Path) -> None:
    """为 canonical Action 建立真实可用的 journal outcome 身份事实。"""
    outcome_root = root / ".ae-state" / "host-runtime" / "outcomes"
    for journal_path in outcome_root.glob("*.json"):
        journal = json.loads(journal_path.read_text(encoding="utf-8"))
        action_id = journal_path.stem
        if action_id not in {"architect-action", "developer-action", "critic-action"}:
            continue
        stage = action_id.removesuffix("-action")
        worker_id = f"{stage}-0"
        journal["outcomes"] = [{
            "worker_id": worker_id,
            "execution_generation": 1,
            "fencing_token": worker_fencing_token(action_id, worker_id, 1),
            "native_worker_handle": f"native-{action_id}-{worker_id}",
            "status": "completed",
        }]
        if stage == "architect":
            journal["rejection_history"] = [{
                "error_code": "ARCHITECT_PLAN_INVALID",
                "violations": [],
                "candidate_sha256": hashlib.sha256(
                    f"fixture-rejection:{action_id}".encode()
                ).hexdigest(),
                "candidate_result_message_id": f"rejected-result-{action_id}",
                "rejection_source": "core_result",
            }]
        journal_path.write_text(json.dumps(journal), encoding="utf-8")


def _mutate_first_result_causation(root: Path, causation_id: str) -> None:
    database = root / ".ae-state" / "events.db"
    connection = sqlite3.connect(database)
    connection.execute(
        "UPDATE loop_events SET causation_id = ? "
        "WHERE event_type = 'ResultAccepted' AND causation_id = 'architect-action'",
        (causation_id,),
    )
    connection.commit()
    connection.close()


def _append_duplicate_first_action(root: Path) -> None:
    database = root / ".ae-state" / "events.db"
    with SQLiteEventStore(database) as event_store:
        source = next(
            event for event in event_store.load_stream("thread-1")
            if event.event_type is LoopEventType.ACTION_ISSUED
            and event.sequence == 1
        )
        action = json.loads(json.dumps(source.to_dict()["payload"]["action"]))
        new_action_id = "duplicate-recovery-action"
        action["message_id"] = new_action_id
        for worker in action["host_execution"]["workers"]:
            worker_id = worker["worker_id"]
            generation = worker["execution_generation"]
            old_native = root / worker["native_result_path"]
            new_native_relative = worker_native_result_path(
                new_action_id, worker_id, generation,
            )
            new_native = root / new_native_relative
            new_native.parent.mkdir(parents=True, exist_ok=True)
            new_native.write_bytes(old_native.read_bytes())
            worker["native_result_path"] = new_native_relative
            old_observation = root / worker["observation_path"]
            record = json.loads(old_observation.read_text(encoding="utf-8"))
            record["action_message_id"] = new_action_id
            new_observation_relative = observation_relative_path(
                new_action_id, worker_id, generation,
            ).as_posix()
            new_observation = root / new_observation_relative
            new_observation.parent.mkdir(parents=True, exist_ok=True)
            new_observation.write_text(json.dumps(record), encoding="utf-8")
            worker["observation_path"] = new_observation_relative
        action_sequence = event_store.next_sequence("thread-1")
        duplicate_rejection_sha256 = hashlib.sha256(
            b"fixture-duplicate-rejection"
        ).hexdigest()
        event_store.append([
            LoopEvent.create(
                thread_id="thread-1",
                sequence=action_sequence,
                event_type=LoopEventType.ACTION_ISSUED,
                payload={"action": action},
                correlation_id="thread-1",
            ),
            LoopEvent.create(
                thread_id="thread-1",
                sequence=action_sequence + 1,
                event_type=LoopEventType.RESULT_REJECTION_RECORDED,
                payload={
                    "action_message_id": new_action_id,
                    "candidate_sha256": duplicate_rejection_sha256,
                    "candidate_result_message_id": "rejected-duplicate-result",
                    "error_code": "RESULT_REJECTED",
                    "violations": [],
                    "rejection_source": "core_result",
                },
                correlation_id="thread-1",
                causation_id=new_action_id,
            ),
            LoopEvent.create(
                thread_id="thread-1",
                sequence=action_sequence + 2,
                event_type=LoopEventType.RESULT_ACCEPTED,
                payload={"result_message_id": f"result-{new_action_id}"},
                correlation_id="thread-1",
                causation_id=action["message_id"],
            ),
        ])
    duplicate_journal = root / ".ae-state/host-runtime/outcomes" / f"{new_action_id}.json"
    original_journal = root / ".ae-state/host-runtime/outcomes/architect-action.json"
    duplicate_payload = json.loads(original_journal.read_text(encoding="utf-8"))
    duplicate_payload["action_message_id"] = new_action_id
    duplicate_payload["attempt"] = 2
    duplicate_payload["rejection_history"] = [{
        "error_code": "RESULT_REJECTED",
        "violations": [],
        "candidate_sha256": duplicate_rejection_sha256,
        "candidate_result_message_id": "rejected-duplicate-result",
        "rejection_source": "core_result",
    }]
    duplicate_payload["accepted_result_message_id"] = f"result-{new_action_id}"
    duplicate_payload["result"] = {
        "message_id": f"result-{new_action_id}",
        "causation_id": new_action_id,
    }
    duplicate_journal.write_text(json.dumps(duplicate_payload), encoding="utf-8")


def _create_business_evidence(root: Path, build_id: str) -> Path:
    evidence_root = root / ".ae-state" / "product-evidence"
    evidence_root.mkdir(parents=True, exist_ok=True)
    gates: dict[str, dict[str, object]] = {}
    for gate in ("typecheck", "unit_test", "build"):
        output = evidence_root / f"{gate}.log"
        output.write_text(f"{gate}: pass\n", encoding="utf-8")
        gates[gate] = {
            "status": "pass",
            "command": _fixture_gate_commands()[gate],
            "exit_code": 0,
            "evidence_path": output.relative_to(root).as_posix(),
            "evidence_sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
        }
    report = evidence_root / "business-evidence.json"
    report.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "scenario_id": "auto-engineering-loop-v1",
                "build_id": build_id,
                "gate_source": {
                    "project": "auto-engineering",
                    "build_id": build_id,
                    "content_sha256": _CANDIDATE_CONTENT_BY_BUILD_ID[build_id],
                },
                "gates": gates,
                "final_verdict": "pass",
            },
            ensure_ascii=False,
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    return report


def _set_fixture_acceptance_counts(
    evidence: dict[str, Any], artifact_path: Path, evidence_path: Path | None = None,
) -> None:
    """为聚焦其他验收分支的合成测试提供显式计数，不代表生产证据来源。"""
    payload = json.loads(artifact_path.read_text(encoding="utf-8"))
    payload["trajectory"]["manual_protocol_repairs"] = 0
    payload["machine_claims"]["manual_protocol_repairs"] = 0
    artifact_path.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    evidence["manual_protocol_repairs"] = 0
    evidence["unapproved_changes"] = 0
    evidence["evidence_artifact"]["sha256"] = hashlib.sha256(
        artifact_path.read_bytes()
    ).hexdigest()
    if evidence_path is not None:
        evidence_path.write_text(
            json.dumps(evidence, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )


def test_manual_protocol_repair_count_comes_from_explicit_journal_reopen(
    tmp_path: Path,
) -> None:
    journal = OutcomeJournal(tmp_path)
    for attempt in range(1, 4):
        journal.reject_assembly(
            "action-with-manual-repair",
            coordinator_payload={"attempt": attempt},
            error_code="HOST_EVIDENCE_INVALID",
        )
    journal.reopen_assembly_repair(
        "action-with-manual-repair", reason="正式人工恢复"
    )

    count = _collector_module._manual_protocol_repair_count(
        tmp_path,
        [
            {"message_id": "action-with-manual-repair"},
            {"message_id": "action-without-journal"},
        ],
    )

    assert count == 1


def test_collector_requires_structured_business_evidence(tmp_path: Path) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)

    evidence = collect_product_evidence(
        project_root=project,
        canary_project_root=project,
        host="codex",
        archive=Path(archive),
        runtime_root=tmp_path / "runtime",
        development_root=tmp_path / "development",
        source_ref="local-marketplace-fixture",
        output=tmp_path / "artifact.json",
        evidence_output=tmp_path / "evidence.json",
        business_evidence=_create_business_evidence(project, build_id),
    )
    assert evidence["golden_project"]["final_verdict"] == "pass"


@pytest.mark.parametrize("existing_name", ["artifact", "evidence"])
def test_collector_refuses_to_overwrite_existing_success_output(
    tmp_path: Path,
    existing_name: str,
) -> None:
    outputs = {
        "artifact": tmp_path / "artifact.json",
        "evidence": tmp_path / "evidence.json",
    }
    existing_path = outputs[existing_name]
    existing_path.write_text("keep prior evidence\n", encoding="utf-8")

    with pytest.raises(EvidenceCollectionError, match="EVIDENCE_OUTPUT_ALREADY_EXISTS"):
        collect_product_evidence(
            project_root=tmp_path / "project",
            canary_project_root=tmp_path / "project",
            host="codex",
            archive=tmp_path / "missing-candidate.tar.gz",
            runtime_root=tmp_path / "runtime",
            development_root=tmp_path / "development",
            output=outputs["artifact"],
            evidence_output=outputs["evidence"],
        )

    assert existing_path.read_text(encoding="utf-8") == "keep prior evidence\n"
    assert not outputs["evidence" if existing_name == "artifact" else "artifact"].exists()


def test_collector_rejects_missing_runtime_build_preflight(
    tmp_path: Path,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)
    (project / ".ae-state/product-evidence/build-identity.json").unlink()

    with pytest.raises(EvidenceCollectionError, match="RUNTIME_PREFLIGHT_MISSING"):
        collect_product_evidence(
            project_root=project,
            canary_project_root=project,
            host="codex",
            archive=Path(archive),
            runtime_root=tmp_path / "runtime",
            development_root=tmp_path / "development",
            source_ref="local-marketplace-fixture",
            output=tmp_path / "artifact.json",
            evidence_output=tmp_path / "evidence.json",
            business_evidence=_create_business_evidence(project, build_id),
        )


def test_collector_rejects_missing_project_start_evidence(
    tmp_path: Path,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)
    (project / ".ae-state/product-evidence/project-start.json").unlink()

    with pytest.raises(EvidenceCollectionError, match="PROJECT_START_EVIDENCE_MISSING"):
        collect_product_evidence(
            project_root=project,
            canary_project_root=project,
            host="codex",
            archive=Path(archive),
            runtime_root=tmp_path / "runtime",
            development_root=tmp_path / "development",
            source_ref="local-marketplace-fixture",
            output=tmp_path / "artifact.json",
            evidence_output=tmp_path / "evidence.json",
            business_evidence=_create_business_evidence(project, build_id),
        )


def test_collector_binds_project_start_to_same_adapter_run(
    tmp_path: Path,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)
    product_evidence = project / ".ae-state/product-evidence"
    run_nonce = "0123456789abcdef0123456789abcdef"
    started_at = int(time.time())
    (product_evidence / "project-start.json").write_text(
        json.dumps({
            "schema_version": "2.0",
            "state_root_preexisting": False,
            "captured_at_epoch": started_at,
            "run_nonce": run_nonce,
        }),
        encoding="utf-8",
    )
    (product_evidence / "adapter-run.json").write_text(
        json.dumps({
            "schema_version": "1.0",
            "run_nonce": run_nonce,
            "started_at_epoch": started_at,
            "finished_at_epoch": started_at + 1,
            "exit_code": 0,
        }),
        encoding="utf-8",
    )

    collect_product_evidence(
        project_root=project,
        canary_project_root=project,
        host="codex",
        archive=Path(archive),
        runtime_root=tmp_path / "runtime",
        development_root=tmp_path / "development",
        source_ref="local-marketplace-fixture",
        output=tmp_path / "artifact.json",
        evidence_output=tmp_path / "evidence.json",
        business_evidence=_create_business_evidence(project, build_id),
    )

    artifact = json.loads((tmp_path / "artifact.json").read_text())
    start_proof = artifact["project_start_evidence"]
    assert start_proof["run_receipt"]["path"] == (
        ".ae-state/product-evidence/adapter-run.json"
    )


@pytest.mark.parametrize(
    ("receipt_nonce", "exit_code"),
    [("f" * 32, 0), ("0123456789abcdef0123456789abcdef", 75)],
)
def test_collector_rejects_invalid_adapter_run_receipt(
    tmp_path: Path,
    receipt_nonce: str,
    exit_code: int,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)
    receipt_path = project / ".ae-state/product-evidence/adapter-run.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["run_nonce"] = receipt_nonce
    receipt["exit_code"] = exit_code
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")

    with pytest.raises(
        EvidenceCollectionError,
        match="ADAPTER_RUN_RECEIPT_INVALID",
    ):
        collect_product_evidence(
            project_root=project,
            canary_project_root=project,
            host="codex",
            archive=Path(archive),
            runtime_root=tmp_path / "runtime",
            development_root=tmp_path / "development",
            source_ref="local-marketplace-fixture",
            output=tmp_path / "artifact.json",
            evidence_output=tmp_path / "evidence.json",
            business_evidence=_create_business_evidence(project, build_id),
        )


def test_collector_rejects_project_start_claim_without_clean_state_fact(
    tmp_path: Path,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)
    proof = project / ".ae-state/product-evidence/project-start.json"
    proof.write_text(json.dumps({
        "schema_version": "2.0",
        "state_root_preexisting": True,
        "captured_at_epoch": int(time.time()),
        "run_nonce": "0123456789abcdef0123456789abcdef",
    }), encoding="utf-8")

    with pytest.raises(EvidenceCollectionError, match="PROJECT_START_EVIDENCE_INVALID"):
        collect_product_evidence(
            project_root=project,
            canary_project_root=project,
            host="codex",
            archive=Path(archive),
            runtime_root=tmp_path / "runtime",
            development_root=tmp_path / "development",
            source_ref="local-marketplace-fixture",
            output=tmp_path / "artifact.json",
            evidence_output=tmp_path / "evidence.json",
            business_evidence=_create_business_evidence(project, build_id),
        )


def test_collector_rejects_runtime_build_preflight_mismatch(
    tmp_path: Path,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)
    preflight = project / ".ae-state/product-evidence/build-identity.json"
    payload = json.loads(preflight.read_text(encoding="utf-8"))
    payload["build_id"] = "5.8.0-rc.5+sha256." + "b" * 16
    preflight.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(EvidenceCollectionError, match="RUNTIME_PREFLIGHT_MISMATCH"):
        collect_product_evidence(
            project_root=project,
            canary_project_root=project,
            host="codex",
            archive=Path(archive),
            runtime_root=tmp_path / "runtime",
            development_root=tmp_path / "development",
            source_ref="local-marketplace-fixture",
            output=tmp_path / "artifact.json",
            evidence_output=tmp_path / "evidence.json",
            business_evidence=_create_business_evidence(project, build_id),
        )


def test_canary_recovery_requires_event_store_result_causation(
    tmp_path: Path,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)
    _mutate_first_result_causation(project, "unrelated-action")

    with pytest.raises(EvidenceCollectionError, match="CANARY_RECOVERY_MISSING"):
        collect_product_evidence(
            project_root=project,
            canary_project_root=project,
            host="codex",
            archive=Path(archive),
            runtime_root=tmp_path / "runtime",
            development_root=tmp_path / "development",
            source_ref="local-marketplace-fixture",
            output=tmp_path / "artifact.json",
            evidence_output=tmp_path / "evidence.json",
            business_evidence=_create_business_evidence(project, build_id),
        )


def test_collector_separates_l4_business_project_from_l3_canary_project(
    tmp_path: Path,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "golden-project"
    canary = tmp_path / "canary-project"
    project.mkdir()
    canary.mkdir()
    _create_project(project, build_id)
    _create_project(canary, build_id)
    _mutate_first_action(
        project, lambda action: action["host_execution"].pop("recovery")
    )
    report = _create_business_evidence(project, build_id)

    evidence = collect_product_evidence(
        project_root=project,
        canary_project_root=canary,
        host="codex",
        archive=Path(archive),
        runtime_root=tmp_path / "runtime",
        development_root=tmp_path / "development",
        source_ref="local-marketplace-fixture",
        output=tmp_path / "artifact.json",
        evidence_output=tmp_path / "evidence.json",
        business_evidence=report,
    )

    assert evidence["golden_project"]["status"] == "pass"
    assert evidence["canary"]["recovery_actions"][0]["method"] == (
        "coordinator_repair"
    )


def test_l4_rejects_stop_report_from_separate_canary_root(
    tmp_path: Path,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "golden-project"
    canary = tmp_path / "canary-project"
    project.mkdir()
    canary.mkdir()
    _create_project(project, build_id)
    _create_project(canary, build_id)
    report_root = canary / ".ae-state/host-runtime/stop-reports"
    report_root.mkdir(parents=True)
    (report_root / "attempt.json").write_text(
        json.dumps({"reason_code": "HOST_PROCESS_IDLE_TIMEOUT"}),
        encoding="utf-8",
    )

    with pytest.raises(EvidenceCollectionError, match="CANARY_UNEXPECTED_STOP"):
        collect_product_evidence(
            project_root=project,
            canary_project_root=canary,
            host="codex",
            archive=Path(archive),
            runtime_root=tmp_path / "runtime",
            development_root=tmp_path / "development",
            source_ref="local-marketplace-fixture",
            output=tmp_path / "artifact.json",
            evidence_output=tmp_path / "evidence.json",
            business_evidence=_create_business_evidence(project, build_id),
        )


def test_l4_acceptance_rechecks_native_results_in_separate_canary_root(
    tmp_path: Path,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "golden-project"
    canary = tmp_path / "canary-project"
    project.mkdir()
    canary.mkdir()
    _create_project(project, build_id)
    _create_project(canary, build_id)
    runtime = tmp_path / "runtime"
    development = tmp_path / "development"
    runtime.mkdir()
    development.mkdir()
    evidence = collect_product_evidence(
        project_root=project,
        canary_project_root=canary,
        host="codex",
        archive=Path(archive),
        runtime_root=runtime,
        development_root=development,
        source_ref="local-marketplace-fixture",
        output=tmp_path / "artifact.json",
        evidence_output=tmp_path / "evidence.json",
        business_evidence=_create_business_evidence(project, build_id),
    )

    native_result = next(
        (canary / ".ae-state/host-runtime/native-results").glob("*.json")
    )
    native_result.write_text('{"replacement":true}', encoding="utf-8")

    with pytest.raises(
        ProductAcceptanceError,
        match="CANARY_NATIVE_RESULT_MISMATCH",
    ):
        evaluate_host_evidence(
            evidence,
            evidence_root=tmp_path,
            source_root=project,
            canary_root=canary,
        )


@pytest.mark.parametrize(
    ("incomplete_fact", "expected_error"),
    [
        ("terminal_action", "TERMINAL_ACTION_MISSING"),
        ("loop_completed", "LOOP_COMPLETION_FACTS_INCOMPLETE"),
    ],
)
def test_collector_reports_incomplete_loop_before_worker_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    incomplete_fact: str,
    expected_error: str,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)

    if incomplete_fact == "terminal_action":
        monkeypatch.setattr(
            _collector_module,
            "_action_facts",
            lambda _facts: [{
                "action": "project_setup_required",
                "message_id": "incomplete-setup-action",
            }],
        )
    else:
        original_read_loop_facts = _collector_module._read_loop_facts

        def without_loop_completion(root: Path) -> tuple[str, list[dict[str, Any]]]:
            thread_id, facts = original_read_loop_facts(root)
            return thread_id, [
                fact for fact in facts
                if fact["event_type"] != "LoopCompleted"
            ]

        monkeypatch.setattr(
            _collector_module,
            "_read_loop_facts",
            without_loop_completion,
        )

    runtime = tmp_path / "runtime"
    development = tmp_path / "development"
    runtime.mkdir()
    development.mkdir()

    with pytest.raises(EvidenceCollectionError, match=expected_error):
        collect_product_evidence(
            project_root=project,
            canary_project_root=project,
            host="codex",
            archive=Path(archive),
            runtime_root=runtime,
            development_root=development,
            output=tmp_path / "artifact.json",
            evidence_output=tmp_path / "evidence.json",
            validation_level="L3",
        )


def test_l3_collector_does_not_require_l4_business_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    canary = tmp_path / "loop-canary"
    canary.mkdir()
    _create_project(canary, build_id)
    runtime = tmp_path / "runtime"
    development = tmp_path / "development"
    runtime.mkdir()
    development.mkdir()

    evidence = collect_product_evidence(
        project_root=canary,
        canary_project_root=canary,
        host="codex",
        archive=Path(archive),
        runtime_root=runtime,
        development_root=development,
        source_ref="local-marketplace-fixture",
        output=tmp_path / "l3-artifact.json",
        evidence_output=tmp_path / "l3-evidence.json",
        validation_level="L3",
    )

    artifact = json.loads((tmp_path / "l3-artifact.json").read_text())
    assert evidence["validation_level"] == "L3"
    assert evidence["canary"]["status"] == "pass"
    assert "golden_project" not in evidence
    assert artifact["validation_level"] == "L3"
    assert "business_evidence" not in artifact
    verdict = evaluate_host_evidence(
        evidence,
        evidence_root=tmp_path,
        source_root=canary,
        canary_root=canary,
    )
    assert verdict["levels"] == {"L3": "pass"}
    with pytest.raises(ProductAcceptanceError, match="L3_PROJECT_ROOT_MISMATCH"):
        evaluate_host_evidence(
            evidence,
            evidence_root=tmp_path,
            source_root=canary,
            canary_root=tmp_path / "unrelated-canary",
        )
    registry_evidence = evidence["installation"]["registry_evidence"]
    monkeypatch.setattr(
        _acceptance_module,
        "probe_installed_plugin",
        lambda host, **_kwargs: registry_evidence,
    )
    monkeypatch.setattr(sys, "argv", [
        "product_acceptance.py",
        "--archive", archive,
        "--evidence", str(tmp_path / "l3-evidence.json"),
        "--evidence-root", str(tmp_path),
        "--project-root", f"codex={canary}",
        "--canary-root", f"codex={canary}",
    ])
    assert _acceptance_module.main() == 0
    validator_output = capsys.readouterr()
    (canary / ".ae-state/product-evidence/project-start.json").write_text(
        "{}", encoding="utf-8"
    )
    with pytest.raises(ProductAcceptanceError, match="PROJECT_START_EVIDENCE_MISMATCH"):
        evaluate_host_evidence(
            evidence,
            evidence_root=tmp_path,
            source_root=canary,
            canary_root=canary,
        )
    assert json.loads(validator_output.out)["levels"] == {"L3": "pass"}


def test_l3_acceptance_rechecks_bound_plain_worker_completion(tmp_path: Path) -> None:
    from auto_engineering.host.native_result_capture import capture_bound_native_result

    archive, build_id = _create_candidate(tmp_path)
    canary = tmp_path / "loop-canary"
    canary.mkdir()
    _create_project(canary, build_id)
    action_id = "architect-action"
    worker_id = "architect-0"
    native_ref = worker_native_result_path(action_id, worker_id, 1)
    (canary / native_ref).unlink()
    capture_bound_native_result(
        canary,
        action_message_id=action_id,
        worker_id=worker_id,
        execution_generation=1,
        fencing_token=worker_fencing_token(action_id, worker_id, 1),
        native_result_ref=native_ref,
        raw_envelope=b"completed",
    )
    runtime = tmp_path / "runtime"
    development = tmp_path / "development"
    runtime.mkdir()
    development.mkdir()

    evidence = collect_product_evidence(
        project_root=canary,
        canary_project_root=canary,
        host="codex",
        archive=Path(archive),
        runtime_root=runtime,
        development_root=development,
        output=tmp_path / "artifact.json",
        evidence_output=tmp_path / "evidence.json",
        validation_level="L3",
    )

    assert evaluate_host_evidence(
        evidence,
        evidence_root=tmp_path,
        source_root=canary,
        canary_root=canary,
    )["levels"] == {"L3": "pass"}

    (canary / f"{native_ref}.capture.json").unlink()
    with pytest.raises(ProductAcceptanceError, match="CANARY_NATIVE_RESULT_INVALID"):
        evaluate_host_evidence(
            evidence,
            evidence_root=tmp_path,
            source_root=canary,
            canary_root=canary,
        )


def test_l3_collector_rejects_action_missing_candidate_build_identity(
    tmp_path: Path,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    canary = tmp_path / "loop-canary"
    canary.mkdir()
    _create_project(canary, build_id)
    _mutate_first_action(
        canary,
        lambda action: action["extensions"]["ae"]["runtime_revision"].pop(
            "engine_build_id"
        ),
    )

    with pytest.raises(
        EvidenceCollectionError,
        match="RUNTIME_BUILD_ID_MISSING",
    ):
        collect_product_evidence(
            project_root=canary,
            canary_project_root=canary,
            host="codex",
            archive=Path(archive),
            runtime_root=tmp_path / "runtime",
            development_root=tmp_path / "development",
            source_ref="local-marketplace-fixture",
            output=tmp_path / "l3-artifact.json",
            evidence_output=tmp_path / "l3-evidence.json",
            validation_level="L3",
        )


def test_l4_collector_rejects_canary_action_missing_candidate_build_identity(
    tmp_path: Path,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "golden-project"
    canary = tmp_path / "canary-project"
    project.mkdir()
    canary.mkdir()
    _create_project(project, build_id)
    _create_project(canary, build_id)
    _mutate_first_action(
        canary,
        lambda action: action["extensions"]["ae"]["runtime_revision"].pop(
            "engine_build_id"
        ),
    )

    with pytest.raises(
        EvidenceCollectionError,
        match="CANARY_BUILD_ID_MISSING",
    ):
        collect_product_evidence(
            project_root=project,
            canary_project_root=canary,
            host="codex",
            archive=Path(archive),
            runtime_root=tmp_path / "runtime",
            development_root=tmp_path / "development",
            source_ref="local-marketplace-fixture",
            output=tmp_path / "l4-artifact.json",
            evidence_output=tmp_path / "l4-evidence.json",
            business_evidence=_create_business_evidence(project, build_id),
        )
def test_acceptance_rejects_marketplace_registration_changed_after_collection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)
    runtime = tmp_path / "runtime"
    development = tmp_path / "development"
    runtime.mkdir()
    development.mkdir()
    evidence = collect_product_evidence(
        project_root=project,
        canary_project_root=project,
        host="codex",
        archive=Path(archive),
        runtime_root=runtime,
        development_root=development,
        output=tmp_path / "artifact.json",
        evidence_output=tmp_path / "evidence.json",
        validation_level="L3",
    )
    changed_registry = _fixture_installation_registry(
        tmp_path / "changed",
        "codex",
        build_id,
        "a" * 64,
    )
    monkeypatch.setattr(
        _acceptance_module,
        "probe_installed_plugin",
        lambda host, **_kwargs: changed_registry,
    )
    monkeypatch.setattr(sys, "argv", [
        "product_acceptance.py",
        "--archive", archive,
        "--evidence", str(tmp_path / "evidence.json"),
        "--evidence-root", str(tmp_path),
        "--project-root", f"codex={project}",
        "--canary-root", f"codex={project}",
    ])
    with pytest.raises(
        ProductAcceptanceError,
        match="INSTALLATION_REGISTRY_EVIDENCE_MISMATCH",
    ):
        _acceptance_module.main()
    assert evidence["installation"]["registry_evidence"] != changed_registry


def test_l3_collector_binds_worker_observation_without_host_projection(
    tmp_path: Path,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    canary = tmp_path / "canonical-loop-canary"
    canary.mkdir()
    _create_project(canary, build_id)
    _bind_outcome_journals_to_worker_observations(canary)
    _strip_host_execution_from_actions(canary)
    runtime = tmp_path / "runtime"
    development = tmp_path / "development"
    runtime.mkdir()
    development.mkdir()

    evidence = collect_product_evidence(
        project_root=canary,
        canary_project_root=canary,
        host="codex",
        archive=Path(archive),
        runtime_root=runtime,
        development_root=development,
        source_ref="canonical-event-store",
        output=tmp_path / "canonical-l3-artifact.json",
        evidence_output=tmp_path / "canonical-l3-evidence.json",
        validation_level="L3",
    )

    assert evidence["canary"]["status"] == "pass"
    assert len(evidence["canary"]["worker_observations"]["records"]) == 3
    assert evidence["canary"]["recovery_actions"][0]["method"] == (
        "coordinator_repair"
    )

    verdict = evaluate_host_evidence(
        evidence,
        evidence_root=tmp_path,
        source_root=canary,
        canary_root=canary,
    )
    assert verdict["status"] == "pass"

    artifact_path = tmp_path / "canonical-l3-artifact.json"
    artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
    assert "canary" in artifact
    artifact.pop("canary")
    artifact_path.write_text(
        json.dumps(artifact, ensure_ascii=False), encoding="utf-8"
    )
    evidence["evidence_artifact"]["sha256"] = hashlib.sha256(
        artifact_path.read_bytes()
    ).hexdigest()
    with pytest.raises(
        ProductAcceptanceError,
        match="CANARY_ARTIFACT_MISSING",
    ):
        evaluate_host_evidence(
            evidence,
            evidence_root=tmp_path,
            source_root=canary,
            canary_root=canary,
        )


def test_normal_canary_accepts_first_completed_codex_wait_but_legacy_does_not(
    tmp_path: Path,
) -> None:
    _, build_id = _create_candidate(tmp_path)
    canary = tmp_path / "normal-canary"
    canary.mkdir()
    _create_project(canary, build_id, bound_native_results=True)
    observations = canary / ".ae-state/host-runtime/worker-observations"
    for record_path in observations.glob("*.json"):
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record["wait_attempt"] = 1
        record_path.write_text(json.dumps(record), encoding="utf-8")

    with pytest.raises(EvidenceCollectionError, match="CANARY_WAIT_NOT_OBSERVED"):
        _read_canary_evidence(canary, build_id=build_id, host="codex")
    normal = _read_canary_evidence(
        canary, build_id=build_id, host="codex", profile="normal",
    )
    assert normal["worker_observations"]["wait_verified"] is True
    evidence = {
        "host": "codex",
        "canary": normal,
        "canary_source": {
            "native_result_manifest": normal["native_result_manifest"],
        },
    }
    with pytest.raises(ProductAcceptanceError, match="CANARY_WAIT_NOT_OBSERVED"):
        _acceptance_module._validate_canary_worker_observations(
            evidence, canary_root=canary,
        )
    _acceptance_module._validate_canary_worker_observations(
        evidence, canary_root=canary, profile="normal",
    )

    for record_path in observations.glob("*.json"):
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record["wait_attempt"] = 0
        record_path.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(EvidenceCollectionError, match="CANARY_WAIT_NOT_OBSERVED"):
        _read_canary_evidence(
            canary, build_id=build_id, host="codex", profile="normal",
        )


def test_normal_canary_without_natural_rejection_keeps_terminal_proof(
    tmp_path: Path,
) -> None:
    _, build_id = _create_candidate(tmp_path)
    canary = tmp_path / "normal-without-rejection"
    canary.mkdir()
    _create_project(
        canary, build_id, architect_recovery=False,
        bound_native_results=True,
    )

    with pytest.raises(EvidenceCollectionError, match="CANARY_RECOVERY_MISSING"):
        _read_canary_evidence(canary, build_id=build_id, host="codex")
    normal = _read_canary_evidence(
        canary, build_id=build_id, host="codex", profile="normal",
    )
    assert normal["recovery_actions"] == []
    _acceptance_module._validate_canary_event_store(
        {"canary": {
            "recovery_actions": normal["recovery_actions"],
            "event_store_source": normal["source"],
        }},
        canary_root=canary, profile="normal",
    )


def test_new_normal_profile_rejects_json_without_capture_receipts(
    tmp_path: Path,
) -> None:
    _, build_id = _create_candidate(tmp_path)
    canary = tmp_path / "legacy-json-canary"
    canary.mkdir()
    _create_project(canary, build_id)
    legacy = _read_canary_evidence(canary, build_id=build_id, host="codex")

    with pytest.raises(EvidenceCollectionError, match="NATIVE_RESULT_EVIDENCE_INVALID"):
        _read_canary_evidence(
            canary, build_id=build_id, host="codex", profile="normal",
        )
    evidence = {
        "host": "codex",
        "canary": {**legacy, "event_store_source": legacy["source"]},
        "canary_source": legacy,
    }
    with pytest.raises(ProductAcceptanceError, match="CANARY_NATIVE_RESULT_INVALID"):
        _acceptance_module._validate_canary_worker_observations(
            evidence, canary_root=canary, profile="normal",
        )


@pytest.mark.parametrize(
    ("failure", "error_code"),
    [
        ("missing", "CANARY_WORKER_OBSERVATION_MISSING"),
        ("no_wait", "CANARY_WAIT_NOT_OBSERVED"),
    ],
)
def test_l3_collector_requires_bound_worker_wait_evidence(
    tmp_path: Path, failure: str, error_code: str,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    canary = tmp_path / "loop-canary"
    canary.mkdir()
    _create_project(canary, build_id)
    observation = canary / observation_relative_path(
        "architect-action", "architect-0", 1,
    )
    if failure == "missing":
        observation.unlink()
    else:
        observation_root = canary / ".ae-state/host-runtime/worker-observations"
        for record_path in observation_root.glob("*.json"):
            value = json.loads(record_path.read_text(encoding="utf-8"))
            value["wait_attempt"] = 1
            record_path.write_text(json.dumps(value), encoding="utf-8")
    runtime = tmp_path / "runtime"
    development = tmp_path / "development"
    runtime.mkdir()
    development.mkdir()

    with pytest.raises(EvidenceCollectionError, match=error_code):
        collect_product_evidence(
            project_root=canary,
            canary_project_root=canary,
            host="codex",
            archive=Path(archive),
            runtime_root=runtime,
            development_root=development,
            source_ref="local-marketplace-fixture",
            output=tmp_path / "l3-artifact.json",
            evidence_output=tmp_path / "l3-evidence.json",
            validation_level="L3",
        )


def test_claude_observation_rejects_codex_wait_attempts(tmp_path: Path) -> None:
    _, build_id = _create_candidate(tmp_path)
    canary = tmp_path / "claude-canary"
    canary.mkdir()
    _create_project(canary, build_id, host="claude-code")
    observation = canary / observation_relative_path(
        "architect-action", "architect-0", 1,
    )
    record = json.loads(observation.read_text(encoding="utf-8"))
    record["wait_attempt"] = 1
    observation.write_text(json.dumps(record), encoding="utf-8")

    with pytest.raises(
        EvidenceCollectionError,
        match="CANARY_WORKER_OBSERVATION_BINDING_INVALID",
    ):
        _read_canary_evidence(
            canary,
            build_id=build_id,
            host="claude-code",
        )


def test_l3_collector_rejects_cyclic_worker_observation_link_stably(
    tmp_path: Path,
) -> None:
    _, build_id = _create_candidate(tmp_path)
    canary = tmp_path / "loop-canary"
    canary.mkdir()
    _create_project(canary, build_id)
    observation = canary / observation_relative_path(
        "architect-action", "architect-0", 1,
    )
    observation.unlink()
    observation.symlink_to(observation.name)

    with pytest.raises(
        EvidenceCollectionError,
        match="CANARY_WORKER_OBSERVATION_MISSING",
    ):
        _read_canary_evidence(
            canary,
            build_id=build_id,
            host="codex",
        )


@pytest.mark.parametrize(("cyclic", "error"), [
    (False, "CANARY_WORKER_OBSERVATION_MISMATCH"),
    (True, "CANARY_WORKER_OBSERVATION_MISSING"),
])
def test_l3_acceptance_rechecks_worker_observation_content(
    tmp_path: Path, cyclic: bool, error: str,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    canary = tmp_path / "loop-canary"
    canary.mkdir()
    _create_project(canary, build_id)
    runtime = tmp_path / "runtime"
    development = tmp_path / "development"
    runtime.mkdir()
    development.mkdir()
    evidence = collect_product_evidence(
        project_root=canary,
        canary_project_root=canary,
        host="codex",
        archive=Path(archive),
        runtime_root=runtime,
        development_root=development,
        source_ref="local-marketplace-fixture",
        output=tmp_path / "l3-artifact.json",
        evidence_output=tmp_path / "l3-evidence.json",
        validation_level="L3",
    )
    observation = canary / observation_relative_path(
        "architect-action", "architect-0", 1,
    )
    if cyclic:
        observation.unlink()
        observation.symlink_to(observation.name)
    else:
        value = json.loads(observation.read_text(encoding="utf-8"))
        value["wait_attempt"] = 1
        observation.write_text(json.dumps(value), encoding="utf-8")

    with pytest.raises(ProductAcceptanceError, match=error):
        evaluate_host_evidence(
            evidence,
            evidence_root=tmp_path,
            source_root=canary,
            canary_root=canary,
        )


def test_l4_collector_still_requires_business_evidence(tmp_path: Path) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "loop-project"
    project.mkdir()
    _create_project(project, build_id)

    with pytest.raises(EvidenceCollectionError, match="BUSINESS_EVIDENCE_MISSING"):
        collect_product_evidence(
            project_root=project,
            canary_project_root=project,
            host="codex",
            archive=Path(archive),
            runtime_root=tmp_path / "runtime",
            development_root=tmp_path / "development",
            source_ref="local-marketplace-fixture",
            output=tmp_path / "l4-artifact.json",
            evidence_output=tmp_path / "l4-evidence.json",
        )


def test_l3_collector_rejects_a_different_canary_project_root(
    tmp_path: Path,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "loop-project"
    canary = tmp_path / "other-canary"
    project.mkdir()
    canary.mkdir()
    _create_project(project, build_id)
    _create_project(canary, build_id)
    runtime = tmp_path / "runtime"
    development = tmp_path / "development"
    runtime.mkdir()
    development.mkdir()

    with pytest.raises(EvidenceCollectionError, match="L3_PROJECT_ROOT_MISMATCH"):
        collect_product_evidence(
            project_root=project,
            canary_project_root=canary,
            host="codex",
            archive=Path(archive),
            runtime_root=runtime,
            development_root=development,
            source_ref="local-marketplace-fixture",
            output=tmp_path / "l3-artifact.json",
            evidence_output=tmp_path / "l3-evidence.json",
            validation_level="L3",
        )


def test_l3_evidence_cannot_satisfy_dual_host_l4_release(tmp_path: Path) -> None:
    archive, build_id = _create_candidate(tmp_path)
    evidences: list[dict[str, Any]] = []
    roots: dict[str, Path] = {}
    for host in ("codex", "claude-code"):
        project = tmp_path / host
        project.mkdir()
        _create_project(project, build_id, host=host)
        runtime = tmp_path / f"{host}-runtime"
        development = tmp_path / f"{host}-development"
        runtime.mkdir()
        development.mkdir()
        host_output: Path | None = None
        if host == "claude-code":
            host_output = project / ".ae-state" / "claude.stream.jsonl"
            host_output.write_text(json.dumps({
                "type": "result",
                "total_cost_usd": 0.0,
                "usage": {
                    "input_tokens": 1,
                    "cache_read_input_tokens": 0,
                    "cache_creation_input_tokens": 0,
                    "output_tokens": 1,
                },
            }) + "\n")
            _record_single_claude_attempt(host_output)
        evidences.append(collect_product_evidence(
            project_root=project,
            canary_project_root=project,
            host=host,
            archive=Path(archive),
            runtime_root=runtime,
            development_root=development,
            source_ref="local-marketplace-fixture",
            output=tmp_path / f"{host}-l3-artifact.json",
            evidence_output=tmp_path / f"{host}-l3-evidence.json",
            host_output=host_output,
            validation_level="L3",
        ))
        roots[host] = project

    with pytest.raises(ProductAcceptanceError, match="RELEASE_L4_EVIDENCE_REQUIRED"):
        evaluate_release_evidence(
            evidences,
            evidence_root=tmp_path,
            source_roots=roots,
            canary_roots=roots,
        )


@pytest.mark.parametrize("receipt_action_id", ["action-not-issued", "architect-action"])
def test_release_validator_rejects_receipt_binding_and_golden_stream_drift(
    tmp_path: Path,
    receipt_action_id: str,
) -> None:
    """L4 回执必须绑定真实 Worker Action，终态也必须绑定 EventStore。"""
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "golden-project"
    canary = tmp_path / "canary-project"
    project.mkdir()
    canary.mkdir()
    _create_project(project, build_id)
    _create_project(canary, build_id)
    _mutate_first_action(
        project, lambda action: action["host_execution"].pop("recovery")
    )
    runtime = tmp_path / "runtime"
    development = tmp_path / "development"
    runtime.mkdir()
    development.mkdir()
    evidence = collect_product_evidence(
        project_root=project,
        canary_project_root=canary,
        host="codex",
        archive=Path(archive),
        runtime_root=runtime,
        development_root=development,
        source_ref="local-marketplace-fixture",
        output=tmp_path / "artifact.json",
        evidence_output=tmp_path / "evidence.json",
        business_evidence=_create_business_evidence(project, build_id),
    )
    _set_fixture_acceptance_counts(evidence, tmp_path / "artifact.json")
    assert evaluate_host_evidence(
        evidence, evidence_root=tmp_path, source_root=project, canary_root=canary,
    )["status"] == "pass"

    artifact_path = tmp_path / "artifact.json"
    original_artifact = artifact_path.read_bytes()
    original_digest = evidence["evidence_artifact"]["sha256"]
    artifact = json.loads(original_artifact)
    artifact["action_receipts"][1]["action_message_id"] = receipt_action_id
    artifact["attempt_receipts"][1]["action_message_id"] = receipt_action_id
    artifact_path.write_text(json.dumps(artifact), encoding="utf-8")
    evidence["evidence_artifact"]["sha256"] = hashlib.sha256(
        artifact_path.read_bytes()
    ).hexdigest()

    with pytest.raises(
        ProductAcceptanceError,
        match="ACTION_RECEIPT_ACTION_BINDING_MISMATCH",
    ):
        evaluate_host_evidence(
            evidence, evidence_root=tmp_path, source_root=project,
            canary_root=canary,
        )

    artifact_path.write_bytes(original_artifact)
    evidence["evidence_artifact"]["sha256"] = original_digest

    with SQLiteEventStore(project / ".ae-state/events.db") as store:
        store.append([LoopEvent.create(
            thread_id="thread-1",
            sequence=store.next_sequence("thread-1"),
            event_type=LoopEventType.LOOP_FAILED,
            payload={"reason_code": "LATE_FAILURE"},
            correlation_id="thread-1",
        )])

    with pytest.raises(
        ProductAcceptanceError,
        match="GOLDEN_EVENT_STORE_SIGNATURE_MISMATCH",
    ):
        evaluate_host_evidence(
            evidence, evidence_root=tmp_path, source_root=project,
            canary_root=canary,
        )


def test_collector_rejects_tampered_business_gate_output(tmp_path: Path) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)
    report = _create_business_evidence(project, build_id)
    (project / ".ae-state" / "product-evidence" / "build.log").write_text(
        "build: failed\n", encoding="utf-8"
    )

    with pytest.raises(
        EvidenceCollectionError,
        match="BUSINESS_GATE_EVIDENCE_MISMATCH",
    ):
        collect_product_evidence(
            project_root=project,
            canary_project_root=project,
            host="codex",
            archive=Path(archive),
            runtime_root=tmp_path / "runtime",
            development_root=tmp_path / "development",
            source_ref="local-marketplace-fixture",
            output=tmp_path / "artifact.json",
            evidence_output=tmp_path / "evidence.json",
            business_evidence=report,
        )


def test_collector_rejects_canary_without_bound_recovery_action(
    tmp_path: Path,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)
    report = _create_business_evidence(project, build_id)
    _mutate_first_action(
        project, lambda action: action["host_execution"].pop("recovery")
    )
    journal_path = project / ".ae-state/host-runtime/outcomes/architect-action.json"
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    journal["attempt"] = 1
    journal["rejection_history"] = []
    journal_path.write_text(json.dumps(journal), encoding="utf-8")

    with pytest.raises(EvidenceCollectionError, match="CANARY_RECOVERY_MISSING"):
        collect_product_evidence(
            project_root=project,
            canary_project_root=project,
            host="codex",
            archive=Path(archive),
            runtime_root=tmp_path / "runtime",
            development_root=tmp_path / "development",
            source_ref="local-marketplace-fixture",
            output=tmp_path / "artifact.json",
            evidence_output=tmp_path / "evidence.json",
            business_evidence=report,
        )


def test_collector_rejects_recovery_injected_only_in_outcome_journal(
    tmp_path: Path,
) -> None:
    """手改本地 Outcome Journal 不能冒充 EventStore 中的真实拒绝事实。"""
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)
    report = _create_business_evidence(project, build_id)

    _mutate_first_action(
        project, lambda action: action["host_execution"].pop("recovery")
    )

    journal = project / ".ae-state/host-runtime/outcomes/architect-action.json"
    journal_payload = json.loads(journal.read_text(encoding="utf-8"))
    journal_payload.update({
        "attempt": 2,
        "rejection_history": [{
            "error_code": "RESULT_REJECTED",
            "violations": [],
        }],
    })
    journal.write_text(json.dumps(journal_payload), encoding="utf-8")

    with pytest.raises(EvidenceCollectionError, match="CANARY_RECOVERY_MISSING"):
        collect_product_evidence(
            project_root=project,
            canary_project_root=project,
            host="codex",
            archive=Path(archive),
            runtime_root=tmp_path / "runtime",
            development_root=tmp_path / "development",
            source_ref="local-marketplace-fixture",
            output=tmp_path / "artifact.json",
            evidence_output=tmp_path / "evidence.json",
            business_evidence=report,
        )


def test_collector_rejects_duplicate_event_store_rejection_facts(
    tmp_path: Path,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)
    with SQLiteEventStore(project / ".ae-state" / "events.db") as event_store:
        original = next(
            event for event in event_store.load_stream("thread-1")
            if event.event_type is LoopEventType.RESULT_REJECTION_RECORDED
        )
        event_store.append([LoopEvent.create(
            thread_id=original.thread_id,
            sequence=event_store.next_sequence(original.thread_id),
            event_type=LoopEventType.RESULT_REJECTION_RECORDED,
            payload=original.to_dict()["payload"],
            correlation_id=original.correlation_id,
            causation_id=original.causation_id,
        )])
    report = _create_business_evidence(project, build_id)

    with pytest.raises(EvidenceCollectionError, match="CANARY_EVENTS_AFTER_TERMINAL"):
        collect_product_evidence(
            project_root=project,
            canary_project_root=project,
            host="codex",
            archive=Path(archive),
            runtime_root=tmp_path / "runtime",
            development_root=tmp_path / "development",
            source_ref="local-marketplace-fixture",
            output=tmp_path / "artifact.json",
            evidence_output=tmp_path / "evidence.json",
            business_evidence=report,
        )


def test_collector_reports_every_canonical_canary_recovery_action(
    tmp_path: Path,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id, extra_architect_recovery=True)

    evidence = collect_product_evidence(
        project_root=project,
        canary_project_root=project,
        host="codex",
        archive=Path(archive),
        runtime_root=tmp_path / "runtime",
        development_root=tmp_path / "development",
        source_ref="local-marketplace-fixture",
        output=tmp_path / "artifact.json",
        evidence_output=tmp_path / "evidence.json",
        validation_level="L3",
    )

    recovery_actions = evidence["canary"]["recovery_actions"]
    assert [item["action_message_id"] for item in recovery_actions] == [
        "architect-action",
        "architect-action-2",
    ]
    assert all(
        item["result_causation_id"] == item["action_message_id"]
        for item in recovery_actions
    )
    _acceptance_module._validate_canary_event_store(
        evidence, canary_root=project,
    )
    evidence["canary"]["recovery_actions"] = recovery_actions[:1]
    with pytest.raises(
        ProductAcceptanceError,
        match="CANARY_RECOVERY_EVENT_BINDING_MISSING",
    ):
        _acceptance_module._validate_canary_event_store(
            evidence, canary_root=project,
        )


def test_worker_handle_binding_is_scoped_to_action_and_worker(
    tmp_path: Path,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(
        project,
        build_id,
        extra_architect_recovery=True,
        extra_critic_action=True,
    )
    _strip_host_execution_from_actions(project)

    evidence = collect_product_evidence(
        project_root=project,
        canary_project_root=project,
        host="codex",
        archive=Path(archive),
        runtime_root=tmp_path / "runtime",
        development_root=tmp_path / "development",
        source_ref="local-marketplace-fixture",
        output=tmp_path / "artifact.json",
        evidence_output=tmp_path / "evidence.json",
        validation_level="L3",
    )

    _acceptance_module._validate_canary_worker_observations(
        evidence, canary_root=project,
    )


def test_collector_rejects_protocol_facts_after_loop_completion(
    tmp_path: Path,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)
    report = _create_business_evidence(project, build_id)
    _append_duplicate_first_action(project)

    with pytest.raises(EvidenceCollectionError, match="CANARY_EVENTS_AFTER_TERMINAL"):
        collect_product_evidence(
            project_root=project,
            canary_project_root=project,
            host="codex",
            archive=Path(archive),
            runtime_root=tmp_path / "runtime",
            development_root=tmp_path / "development",
            source_ref="local-marketplace-fixture",
            output=tmp_path / "artifact.json",
            evidence_output=tmp_path / "evidence.json",
            business_evidence=report,
        )


def test_collector_rejects_host_recovery_projection_as_event_store_evidence(
    tmp_path: Path,
) -> None:
    """宿主临时恢复视图不能冒充 EventStore 的持久恢复事实。"""

    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)
    _mutate_first_action(
        project,
        lambda action: action["host_execution"]["recovery"].update(
            status="native_outcomes_ready"
        ),
    )
    journal_path = project / ".ae-state/host-runtime/outcomes/architect-action.json"
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    journal["attempt"] = 1
    journal["rejection_history"] = []
    journal_path.write_text(json.dumps(journal), encoding="utf-8")
    report = _create_business_evidence(project, build_id)

    with pytest.raises(EvidenceCollectionError, match="CANARY_RECOVERY_MISSING"):
        collect_product_evidence(
            project_root=project,
            canary_project_root=project,
            host="codex",
            archive=Path(archive),
            runtime_root=tmp_path / "runtime",
            development_root=tmp_path / "development",
            source_ref="local-marketplace-fixture",
            output=tmp_path / "artifact.json",
            evidence_output=tmp_path / "evidence.json",
            business_evidence=report,
        )


@pytest.mark.parametrize(
    ("recovery_projection", "journal_changes"),
    [
        (
            "worker_outcomes_committed",
            {
                "action_message_id": "other-action",
                "rejection_history": [
                    {"error_code": "RESULT_REJECTED", "violations": []}
                ],
            },
        ),
        (
            None,
            {"action_message_id": "architect-action", "rejection_history": [{}]},
        ),
        (
            None,
            {
                "action_message_id": "architect-action",
                "rejection_history": [
                    {"error_code": "RESULT_REJECTED", "violations": []}
                ],
                "accepted_result_message_id": "other-result",
            },
        ),
    ],
)
def test_collector_rejects_unbound_or_malformed_journal_recovery(
    tmp_path: Path,
    recovery_projection: str | None,
    journal_changes: dict[str, Any],
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)
    if recovery_projection is None:
        _mutate_first_action(
            project, lambda action: action["host_execution"].pop("recovery")
        )
    else:
        _mutate_first_action(
            project,
            lambda action: action["host_execution"]["recovery"].update(
                status=recovery_projection
            ),
        )
    journal_path = project / ".ae-state/host-runtime/outcomes/architect-action.json"
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    journal.update(journal_changes)
    journal_path.write_text(json.dumps(journal), encoding="utf-8")
    report = _create_business_evidence(project, build_id)

    with pytest.raises(EvidenceCollectionError, match="CANARY_RECOVERY_MISSING"):
        collect_product_evidence(
            project_root=project,
            canary_project_root=project,
            host="codex",
            archive=Path(archive),
            runtime_root=tmp_path / "runtime",
            development_root=tmp_path / "development",
            source_ref="local-marketplace-fixture",
            output=tmp_path / "artifact.json",
            evidence_output=tmp_path / "evidence.json",
            business_evidence=report,
        )


def test_collector_rejects_recovery_candidates_from_mixed_sources(
    tmp_path: Path,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)
    for action_id in ("architect-action", "developer-action"):
        journal_path = project / ".ae-state/host-runtime/outcomes" / f"{action_id}.json"
        journal = json.loads(journal_path.read_text(encoding="utf-8"))
        journal.update({
            "action_message_id": action_id,
            "attempt": 2,
            "rejection_history": [{"error_code": "RESULT_REJECTED", "violations": []}],
            "accepted_result_message_id": f"result-{action_id}",
            "result": {
                "message_id": f"result-{action_id}",
                "causation_id": action_id,
            },
        })
        journal_path.write_text(json.dumps(journal), encoding="utf-8")
    report = _create_business_evidence(project, build_id)

    with pytest.raises(EvidenceCollectionError, match="CANARY_RECOVERY_MISSING"):
        collect_product_evidence(
            project_root=project,
            canary_project_root=project,
            host="codex",
            archive=Path(archive),
            runtime_root=tmp_path / "runtime",
            development_root=tmp_path / "development",
            source_ref="local-marketplace-fixture",
            output=tmp_path / "artifact.json",
            evidence_output=tmp_path / "evidence.json",
            business_evidence=report,
        )


def test_collector_reports_non_object_worker_journal_as_invalid(
    tmp_path: Path,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)
    journal_path = project / ".ae-state/host-runtime/outcomes/developer-action.json"
    journal_path.write_text("[]", encoding="utf-8")

    with pytest.raises(
        EvidenceCollectionError, match="CANARY_WORKER_OUTCOME_BINDING_INVALID"
    ):
        collect_product_evidence(
            project_root=project,
            canary_project_root=project,
            host="codex",
            archive=Path(archive),
            runtime_root=tmp_path / "runtime",
            development_root=tmp_path / "development",
            source_ref="local-marketplace-fixture",
            output=tmp_path / "artifact.json",
            evidence_output=tmp_path / "evidence.json",
            business_evidence=_create_business_evidence(project, build_id),
        )


def test_business_evidence_generator_executes_l4_business_gates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive, build_id = _create_loop_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)
    report = project / ".ae-state" / "product-evidence" / "generated.json"
    observed_commands: list[list[str]] = []
    observed_cwds = _stub_business_gate_runner(
        monkeypatch, observed_commands=observed_commands,
    )

    generated = generate_business_evidence(
        project_root=project,
        gate_source_root=Path(__file__).parents[1],
        archive=Path(archive),
        output=report,
        gate_commands=_fixture_gate_commands(),
    )

    assert generated["final_verdict"] == "pass"
    assert generated["scenario_id"] == "auto-engineering-loop-v1"
    assert generated["gate_source"] == {
        "project": "auto-engineering",
        "build_id": build_id,
        "content_sha256": _CANDIDATE_CONTENT_BY_BUILD_ID[build_id],
    }
    assert observed_cwds == [Path(__file__).parents[1].resolve()] * 3
    build_output = Path(observed_commands[2][-1])
    assert observed_commands[2][:-1] == ["uv", "build", "--out-dir"]
    assert build_output.parent == Path(tempfile.gettempdir())
    assert not build_output.exists()
    assert "recovery" not in generated
    assert all(item["exit_code"] == 0 for item in generated["gates"].values())
    assert all(
        hashlib.sha256(
            (project / item["evidence_path"]).read_bytes()
        ).hexdigest() == item["evidence_sha256"]
        for item in generated["gates"].values()
    )


def test_business_evidence_generator_rejects_project_declared_noop_gates(
    tmp_path: Path,
) -> None:
    archive, build_id = _create_loop_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)
    no_op_commands = {
        gate: [sys.executable, "-c", "print('pass')"]
        for gate in ("typecheck", "unit_test", "build")
    }
    _set_business_gate_profile(project, no_op_commands)
    with pytest.raises(
        BusinessEvidenceGenerationError,
        match="BUSINESS_GATE_COMMANDS_UNVERIFIED",
    ):
        generate_business_evidence(
            project_root=project,
            gate_source_root=project,
            archive=Path(archive),
            output=project / ".ae-state/product-evidence/generated.json",
            gate_commands=no_op_commands,
        )


def test_business_gate_rejects_same_name_and_version_but_different_source(
    tmp_path: Path,
) -> None:
    _, build_id = _create_loop_candidate(tmp_path)
    create_candidate_archive(tmp_path / "spoof")
    source_root = tmp_path / "spoof" / "release-source"
    (source_root / "pyproject.toml").write_text(
        "[project]\nname = \"auto-engineering\"\nversion = \"5.8.0-rc.5\"\n",
        encoding="utf-8",
    )
    spoof_identity = build_release._build_info(source_root)
    expected_identity = build_release._build_info(Path(__file__).parents[1])

    assert spoof_identity["build_id"] != build_id
    with pytest.raises(BusinessGateContractError, match="BUSINESS_GATE_SOURCE_MISMATCH"):
        validate_loop_source_root(
            source_root,
            expected_identity["build_id"],
            expected_identity["content_sha256"],
        )


def test_business_evidence_generator_keeps_l4_business_report_independent_of_recovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive, build_id = _create_loop_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)
    database = project / ".ae-state" / "events.db"
    connection = sqlite3.connect(database)
    row = connection.execute(
        "SELECT sequence, payload_json FROM loop_events "
        "WHERE event_type = 'ActionIssued' ORDER BY sequence LIMIT 1"
    ).fetchone()
    assert row is not None
    sequence, payload_json = row
    payload = json.loads(payload_json)
    payload["action"]["host_execution"].pop("recovery")
    connection.execute(
        "UPDATE loop_events SET payload_json = ? WHERE sequence = ?",
        (json.dumps(payload), sequence),
    )
    connection.commit()
    connection.close()

    _stub_business_gate_runner(monkeypatch)
    report = generate_business_evidence(
        project_root=project,
        gate_source_root=Path(__file__).parents[1],
        archive=Path(archive),
        output=project / ".ae-state" / "product-evidence" / "generated.json",
        gate_commands=_fixture_gate_commands(),
    )

    assert report["final_verdict"] == "pass"
    assert "recovery" not in report


def test_business_evidence_generator_records_gate_failure_without_claiming_pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive, build_id = _create_loop_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)
    report = project / ".ae-state" / "product-evidence" / "generated.json"
    commands = _fixture_gate_commands()
    _stub_business_gate_runner(monkeypatch, return_codes={"build": 7})

    generated = generate_business_evidence(
        project_root=project,
        gate_source_root=Path(__file__).parents[1],
        archive=Path(archive),
        output=report,
        gate_commands=commands,
    )

    assert generated["final_verdict"] == "fail"
    assert generated["gates"]["build"]["status"] == "fail"
    assert generated["gates"]["build"]["exit_code"] == 7
    assert "build: test stub" in (
        project / generated["gates"]["build"]["evidence_path"]
    ).read_text(encoding="utf-8")


def test_business_evidence_cli_chain_runs_from_outside_repository(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    archive, build_id = _create_loop_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)
    runtime = tmp_path / "runtime"
    development = tmp_path / "development"
    runtime.mkdir()
    development.mkdir()
    report = project / ".ae-state" / "product-evidence" / "business.json"
    artifact = tmp_path / "artifact.json"
    evidence = tmp_path / "evidence.json"
    registry = _fixture_installation_registry(
        tmp_path,
        "codex",
        build_id,
        _CANDIDATE_CONTENT_BY_BUILD_ID[build_id],
    )
    repo_root = Path(__file__).parents[1]
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    fake_uv = fake_bin / "uv"
    fake_uv.write_text("#!/bin/sh\nprintf 'stubbed Loop gate\\n'\n", encoding="utf-8")
    fake_uv.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ['PATH']}")
    gate_commands = _fixture_gate_commands()
    _set_business_gate_profile(project, gate_commands)
    commands = [
        f"{name}={json.dumps(command)}"
        for name, command in gate_commands.items()
    ]
    generator = subprocess.run(
        [
            sys.executable,
            str(repo_root / "scripts/generate_business_evidence.py"),
            "--project-root",
            str(project),
            "--gate-source-root",
            str(repo_root),
            "--archive",
            str(archive),
            "--output",
            str(report),
            "--gate-command",
            commands[0],
            "--gate-command",
            commands[1],
            "--gate-command",
            commands[2],
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert generator.returncode == 0, generator.stderr

    monkeypatch.setattr(
        _collector_module,
        "probe_installed_plugin",
        lambda host, **_kwargs: registry,
    )
    monkeypatch.setattr(sys, "argv", [
        "collect_product_evidence.py",
        "--project-root", str(project),
        "--host", "codex",
        "--archive", str(archive),
        "--runtime-root", str(runtime),
        "--development-root", str(development),
        "--canary-project-root", str(project),
        "--source-ref", "local-marketplace-fixture",
        "--output", str(artifact),
        "--evidence-output", str(evidence),
        "--business-evidence", str(report),
    ])
    assert _collector_module.main() == 0
    capsys.readouterr()

    _set_fixture_acceptance_counts(
        json.loads(evidence.read_text(encoding="utf-8")), artifact, evidence,
    )

    collected_registry = json.loads(evidence.read_text(encoding="utf-8"))[
        "installation"]["registry_evidence"]
    monkeypatch.setattr(
        _acceptance_module,
        "probe_installed_plugin",
        lambda host, **_kwargs: collected_registry,
    )
    monkeypatch.setattr(sys, "argv", [
        "product_acceptance.py",
        "--archive", str(archive),
        "--evidence", str(evidence),
        "--evidence-root", str(tmp_path),
        "--project-root", f"codex={project}",
        "--canary-root", f"codex={project}",
    ])
    assert _acceptance_module.main() == 0
    assert json.loads(capsys.readouterr().out)["status"] == "pass"


def test_collector_derives_hashable_host_evidence_from_facts(tmp_path: Path) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)
    runtime = tmp_path / "runtime"
    development = tmp_path / "development"
    runtime.mkdir()
    development.mkdir()
    artifact = tmp_path / "codex-artifact.json"
    evidence_path = tmp_path / "codex.json"

    evidence = collect_product_evidence(
        project_root=project,
        canary_project_root=project,
        host="codex",
        archive=Path(archive),
        runtime_root=runtime,
        development_root=development,
        source_ref="local-marketplace-fixture",
        output=artifact,
        evidence_output=evidence_path,
        business_evidence=_create_business_evidence(project, build_id),
    )

    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    assert evidence["evidence_artifact"] == {
        "path": artifact.name,
        "sha256": digest,
    }
    assert json.loads(artifact.read_text())["acceptance_policy"] == {
        "max_claude_cost_usd": 2.0,
    }
    artifact_payload = json.loads(artifact.read_text())
    assert artifact_payload["trajectory"]["invocation_count"] == 1
    assert artifact_payload["trajectory"]["host_context_count"] == evidence["usage"][
        "host_context_count"
    ]
    assert artifact_payload["trajectory"]["manual_protocol_repairs"] == 0
    assert artifact_payload["machine_claims"]["manual_protocol_repairs"] == 0
    assert evidence["canary"]["manual_protocol_repairs"] == 0
    assert evidence["unapproved_changes"] == 0
    assert artifact_payload["design_decision_evidence"]["unapproved_changes"] == 0
    artifact_payload["trajectory"]["invocation_count"] = True
    artifact.write_text(json.dumps(artifact_payload), encoding="utf-8")
    evidence["evidence_artifact"]["sha256"] = hashlib.sha256(
        artifact.read_bytes()
    ).hexdigest()
    with pytest.raises(
        ProductAcceptanceError,
        match="EVIDENCE_ARTIFACT_CLAIMS_INVALID",
    ):
        evaluate_host_evidence(
            evidence,
            evidence_root=tmp_path,
            source_root=project,
            canary_root=project,
        )
    artifact_payload["trajectory"]["invocation_count"] = 1
    artifact.write_text(json.dumps(artifact_payload), encoding="utf-8")
    evidence["evidence_artifact"]["sha256"] = hashlib.sha256(
        artifact.read_bytes()
    ).hexdigest()
    artifact_payload["trajectory"]["manual_protocol_repairs"] = None
    artifact_payload["machine_claims"]["manual_protocol_repairs"] = None
    artifact.write_text(json.dumps(artifact_payload), encoding="utf-8")
    evidence["manual_protocol_repairs"] = None
    evidence["evidence_artifact"]["sha256"] = hashlib.sha256(
        artifact.read_bytes()
    ).hexdigest()
    with pytest.raises(
        ProductAcceptanceError,
        match="MANUAL_PROTOCOL_REPAIRS_UNVERIFIED",
    ):
        evaluate_host_evidence(
            evidence,
            evidence_root=tmp_path,
            source_root=project,
            canary_root=project,
        )

    artifact_payload["trajectory"]["manual_protocol_repairs"] = 1
    artifact_payload["machine_claims"]["manual_protocol_repairs"] = 1
    artifact.write_text(json.dumps(artifact_payload), encoding="utf-8")
    evidence["manual_protocol_repairs"] = 1
    evidence["evidence_artifact"]["sha256"] = hashlib.sha256(
        artifact.read_bytes()
    ).hexdigest()
    with pytest.raises(
        ProductAcceptanceError,
        match="MANUAL_PROTOCOL_REPAIRS_PRESENT",
    ):
        evaluate_host_evidence(
            evidence,
            evidence_root=tmp_path,
            source_root=project,
            canary_root=project,
        )

    artifact_payload["trajectory"]["manual_protocol_repairs"] = 0
    artifact_payload["machine_claims"]["manual_protocol_repairs"] = 0
    artifact_payload["business_evidence"]["gates"]["typecheck"]["exit_code"] = False
    artifact.write_text(json.dumps(artifact_payload), encoding="utf-8")
    evidence["manual_protocol_repairs"] = 0
    evidence["evidence_artifact"]["sha256"] = hashlib.sha256(
        artifact.read_bytes()
    ).hexdigest()
    with pytest.raises(ProductAcceptanceError, match="BUSINESS_GATE_INVALID"):
        evaluate_host_evidence(
            evidence,
            evidence_root=tmp_path,
            source_root=project,
            canary_root=project,
        )


def test_collector_normalizes_unreadable_final_usage_event_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)
    real_store = _collector_module.SQLiteEventStore
    project_store_opens = 0

    def fail_on_final_usage_read(path: str | Path, **kwargs: Any) -> SQLiteEventStore:
        nonlocal project_store_opens
        if Path(path) == project / ".ae-state" / "events.db":
            project_store_opens += 1
            if project_store_opens == 4:
                raise sqlite3.DatabaseError("unreadable event store")
        return real_store(path, **kwargs)

    monkeypatch.setattr(
        _collector_module, "SQLiteEventStore", fail_on_final_usage_read,
    )

    with pytest.raises(EvidenceCollectionError, match="EVENT_STORE_UNREADABLE"):
        collect_product_evidence(
            project_root=project,
            canary_project_root=project,
            host="codex",
            archive=Path(archive),
            runtime_root=tmp_path / "runtime",
            development_root=tmp_path / "development",
            source_ref="local-marketplace-fixture",
            output=tmp_path / "artifact.json",
            evidence_output=tmp_path / "evidence.json",
            business_evidence=_create_business_evidence(project, build_id),
        )


def test_acceptance_rechecks_canary_event_stream_after_collection(
    tmp_path: Path,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    canary = tmp_path / "canary"
    project.mkdir()
    canary.mkdir()
    _create_project(project, build_id)
    _create_project(canary, build_id)
    runtime = tmp_path / "runtime"
    development = tmp_path / "development"
    runtime.mkdir()
    development.mkdir()
    evidence = collect_product_evidence(
        project_root=project,
        canary_project_root=canary,
        host="codex",
        archive=Path(archive),
        runtime_root=runtime,
        development_root=development,
        source_ref="local-marketplace-fixture",
        output=tmp_path / "artifact.json",
        evidence_output=tmp_path / "evidence.json",
        business_evidence=_create_business_evidence(project, build_id),
    )
    _set_fixture_acceptance_counts(evidence, tmp_path / "artifact.json")
    assert evaluate_host_evidence(
        evidence, evidence_root=tmp_path, source_root=project,
        canary_root=canary,
    )["status"] == "pass"

    artifact_path = tmp_path / "artifact.json"
    original_artifact = artifact_path.read_bytes()
    original_usage = dict(evidence["usage"])
    artifact_payload = json.loads(original_artifact)
    for receipt_key in ("action_receipts", "attempt_receipts"):
        artifact_payload[receipt_key][0]["usage"]["input_tokens"] += 1
    evidence["usage"]["input_tokens"] += 1
    artifact_path.write_text(json.dumps(artifact_payload), encoding="utf-8")
    evidence["evidence_artifact"]["sha256"] = hashlib.sha256(
        artifact_path.read_bytes()
    ).hexdigest()
    with pytest.raises(
        ProductAcceptanceError,
        match="ACTION_USAGE_EVENT_MISMATCH",
    ):
        evaluate_host_evidence(
            evidence, evidence_root=tmp_path, source_root=project,
            canary_root=canary,
        )


    artifact_path.write_bytes(original_artifact)
    evidence["usage"] = original_usage
    evidence["evidence_artifact"]["sha256"] = hashlib.sha256(
        original_artifact
    ).hexdigest()

    _mutate_first_result_causation(canary, "tampered-causation")
    with pytest.raises(
        ProductAcceptanceError,
        match="CANARY_RECOVERY_EVENT_BINDING_MISSING",
    ):
        evaluate_host_evidence(
            evidence, evidence_root=tmp_path, source_root=project,
            canary_root=canary,
        )


def test_l4_rejects_manual_protocol_repair_in_independent_canary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    canary = tmp_path / "canary"
    project.mkdir()
    canary.mkdir()
    _create_project(project, build_id)
    _create_project(canary, build_id)
    runtime = tmp_path / "runtime"
    development = tmp_path / "development"
    runtime.mkdir()
    development.mkdir()
    evidence = collect_product_evidence(
        project_root=project,
        canary_project_root=canary,
        host="codex",
        archive=Path(archive),
        runtime_root=runtime,
        development_root=development,
        source_ref="local-marketplace-fixture",
        output=tmp_path / "artifact.json",
        evidence_output=tmp_path / "evidence.json",
        business_evidence=_create_business_evidence(project, build_id),
    )
    _set_fixture_acceptance_counts(evidence, tmp_path / "artifact.json")
    original_count = _acceptance_module.manual_reopen_count

    def count_repairs(journal, action_ids):
        if journal._root == canary.resolve():
            return 1
        return original_count(journal, action_ids)

    monkeypatch.setattr(_acceptance_module, "manual_reopen_count", count_repairs)
    with pytest.raises(
        ProductAcceptanceError,
        match="MANUAL_PROTOCOL_REPAIRS_MISMATCH",
    ):
        evaluate_host_evidence(
            evidence,
            evidence_root=tmp_path,
            source_root=project,
            canary_root=canary,
        )


@pytest.mark.parametrize("schema_version", ["1.1", "1.2"])
def test_host_acceptance_rejects_artifacts_below_schema_1_3(
    tmp_path: Path,
    schema_version: str,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)
    runtime = tmp_path / "runtime"
    development = tmp_path / "development"
    runtime.mkdir()
    development.mkdir()
    artifact_path = tmp_path / "artifact.json"
    evidence = collect_product_evidence(
        project_root=project,
        canary_project_root=project,
        host="codex",
        archive=Path(archive),
        runtime_root=runtime,
        development_root=development,
        source_ref="local-marketplace-fixture",
        output=artifact_path,
        evidence_output=tmp_path / "evidence.json",
        business_evidence=_create_business_evidence(project, build_id),
    )
    payload = json.loads(artifact_path.read_text(encoding="utf-8"))
    payload["schema_version"] = schema_version
    artifact_path.write_text(json.dumps(payload), encoding="utf-8")
    evidence["evidence_artifact"]["sha256"] = hashlib.sha256(
        artifact_path.read_bytes()
    ).hexdigest()

    with pytest.raises(
        ProductAcceptanceError,
        match="EVIDENCE_ARTIFACT_CLAIMS_INVALID",
    ):
        evaluate_host_evidence(
            evidence,
            evidence_root=tmp_path,
            source_root=project,
            canary_root=project,
        )


def test_claude_collector_accepts_bound_two_run_recovery(tmp_path: Path) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    evidence_root = project / ".ae-state/product-evidence"
    first_output = project / "first.jsonl"
    second_output = project / "second.jsonl"
    for path, cost in ((first_output, 0.25), (second_output, 0.5)):
        path.write_bytes(b"")
        start_attempt(path, index=0)
        path.write_text(json.dumps({
            "type": "result", "total_cost_usd": cost,
            "usage": {"input_tokens": 12, "cache_read_input_tokens": 30,
                      "cache_creation_input_tokens": 4, "output_tokens": 5},
        }) + "\n", encoding="utf-8")
        finish_attempt(path, index=0, exit_code=0)
    def record_at_architect_issue(root: Path, action_id: str) -> None:
        (evidence_root / "adapter-run.json").unlink()
        lease = HostRunLease(
            schema_version="1.0", thread_id="thread-1",
            action_message_id=action_id, platform="claude-code",
            host_session_id="first-session", build_id=build_id,
            disposition="CONTINUE", continuation_required=True,
            yield_allowed=False,
            fencing_token=fencing_token_for(action_id, "first-session", 1),
        )
        report = HostStopReport.from_lease(
            lease, event_name="HostProcessExit",
            termination_category="host_process_exited_with_continue",
            reason="controlled stop", lease_cleared=True,
            reason_code="HOST_PROCESS_INTERRUPTED",
        )
        report_path = HostStopReportStore(root).save(report)
        Path(str(first_output) + ".stop-report.json").write_text(json.dumps({
            "reason_code": "HOST_PROCESS_INTERRUPTED", "lease_cleared": True,
            "stop_report_path": report_path.relative_to(root).as_posix(),
        }), encoding="utf-8")
        first_start = json.loads((evidence_root / "project-start.json").read_text())
        record_first_interrupt(
            root, first_output, build_id=build_id,
            nonce=first_start["run_nonce"],
            started_at=first_start["captured_at_epoch"],
        )

    _create_project(
        project, build_id, host="claude-code",
        on_architect_issued=record_at_architect_issue,
    )
    start_resume(
        project, second_output, build_id=build_id,
        nonce="b" * 32, started_at=int(time.time()),
    )
    finish_resume(project, nonce="b" * 32, exit_code=0)

    runtime = tmp_path / "runtime"
    development = tmp_path / "development"
    runtime.mkdir()
    development.mkdir()
    artifact_path = tmp_path / "artifact.json"
    evidence = collect_product_evidence(
        project_root=project, canary_project_root=project,
        host="claude-code", archive=Path(archive), runtime_root=runtime,
        development_root=development, output=artifact_path,
        evidence_output=tmp_path / "evidence.json", validation_level="L3",
        host_output=second_output, max_claude_cost_usd=3.0,
    )
    assert evidence["usage"]["cost_usd"] == 0.75
    assert evidence["unexpected_stops"] == 0
    assert len(evidence["host_usage_attestations"]) == 2
    assert json.loads(artifact_path.read_text())["trajectory"]["invocation_count"] == 2
    _set_fixture_acceptance_counts(evidence, artifact_path)
    assert evaluate_host_evidence(
        evidence, evidence_root=tmp_path, source_root=project,
        canary_root=project, max_claude_cost_usd=3.0,
    )["status"] == "pass"
    first_output.write_text("tampered\n", encoding="utf-8")
    with pytest.raises(
        ProductAcceptanceError, match=r"RUN_CHAIN_INVALID|HOST_ATTEMPT_MANIFEST_INVALID",
    ):
        evaluate_host_evidence(
            evidence, evidence_root=tmp_path, source_root=project,
            canary_root=project, max_claude_cost_usd=3.0,
        )


def test_claude_collector_reads_cost_from_native_stream_output(tmp_path: Path) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id, host="claude-code")
    host_output = project / ".ae-state" / "claude.stream.jsonl"
    host_output.write_text(
        "\n".join(json.dumps({
            "type": "result",
            "total_cost_usd": cost,
            "usage": {
                "input_tokens": 12,
                "cache_read_input_tokens": 30,
                "cache_creation_input_tokens": 4,
                "output_tokens": 5,
            },
        }) for cost in (0.25, 0.5)) + "\n",
        encoding="utf-8",
    )

    with pytest.raises(EvidenceCollectionError, match="HOST_ATTEMPT_MANIFEST_MISSING"):
        collect_product_evidence(
            project_root=project,
            canary_project_root=project,
            host="claude-code",
            archive=Path(archive),
            runtime_root=tmp_path / "runtime",
            development_root=tmp_path / "development",
            source_ref="local-marketplace-fixture",
            output=tmp_path / "artifact.json",
            evidence_output=tmp_path / "evidence.json",
            business_evidence=_create_business_evidence(project, build_id),
            host_output=host_output,
            max_claude_cost_usd=3.0,
        )
    parts = host_output.read_bytes().splitlines(keepends=True)
    host_output.write_bytes(b"")
    for index, part in enumerate(parts):
        start_attempt(host_output, index=index)
        with host_output.open("ab") as handle:
            handle.write(part)
        finish_attempt(host_output, index=index, exit_code=0)

    evidence = collect_product_evidence(
        project_root=project,
        canary_project_root=project,
        host="claude-code",
        archive=Path(archive),
        runtime_root=tmp_path / "runtime",
        development_root=tmp_path / "development",
        source_ref="local-marketplace-fixture",
        output=tmp_path / "artifact.json",
        evidence_output=tmp_path / "evidence.json",
        business_evidence=_create_business_evidence(project, build_id),
        host_output=host_output,
        max_claude_cost_usd=3.0,
    )
    _set_fixture_acceptance_counts(evidence, tmp_path / "artifact.json")

    assert evidence["usage"]["cost_usd"] == 0.75
    assert evidence["acceptance_policy"] == {"max_claude_cost_usd": 3.0}
    (tmp_path / "runtime").mkdir()
    (tmp_path / "development").mkdir()
    assert json.loads((tmp_path / "artifact.json").read_text())["acceptance_policy"] == {
        "max_claude_cost_usd": 3.0,
    }
    assert evidence["host_usage_attestation"]["sha256"] == hashlib.sha256(
        host_output.read_bytes()
    ).hexdigest()
    assert evaluate_host_evidence(
        evidence,
        evidence_root=tmp_path,
        source_root=project,
        canary_root=project,
        max_claude_cost_usd=3.0,
    )["status"] == "pass"
    manifest_path = attempt_manifest_path(host_output)
    original_manifest = manifest_path.read_bytes()
    manifest_path.write_bytes(original_manifest + b" ")
    with pytest.raises(ProductAcceptanceError, match="HOST_ATTEMPT_MANIFEST_INVALID"):
        evaluate_host_evidence(
            evidence,
            evidence_root=tmp_path,
            source_root=project,
            canary_root=project,
            max_claude_cost_usd=3.0,
        )
    manifest_path.write_bytes(original_manifest)
    with pytest.raises(ProductAcceptanceError, match="ACCEPTANCE_POLICY_MISMATCH"):
        evaluate_host_evidence(
            evidence,
            evidence_root=tmp_path,
            source_root=project,
            canary_root=project,
            max_claude_cost_usd=2.0,
        )
    with pytest.raises(ProductAcceptanceError, match="CLAUDE_COST_POLICY_INVALID"):
        collect_product_evidence(
            project_root=project,
            canary_project_root=project,
            host="claude-code",
            archive=Path(archive),
            runtime_root=tmp_path / "runtime-invalid",
            development_root=tmp_path / "development-invalid",
            source_ref="local-marketplace-fixture",
            output=tmp_path / "invalid-artifact.json",
            evidence_output=tmp_path / "invalid-evidence.json",
            business_evidence=_create_business_evidence(project, build_id),
            host_output=host_output,
            max_claude_cost_usd=-1.0,
        )

    artifact_path = tmp_path / "artifact.json"
    artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
    artifact["action_receipts"][0]["usage"]["cost_usd"] = 0.25
    artifact_path.write_text(json.dumps(artifact), encoding="utf-8")
    evidence["usage"]["cost_usd"] = 0.25
    evidence["evidence_artifact"]["sha256"] = hashlib.sha256(
        artifact_path.read_bytes()
    ).hexdigest()
    with pytest.raises(ProductAcceptanceError, match="HOST_USAGE_COST_MISMATCH"):
        evaluate_host_evidence(
            evidence,
            evidence_root=tmp_path,
            source_root=project,
            max_claude_cost_usd=3.0,
        )


def test_collector_rejects_spawn_without_native_result_evidence(tmp_path: Path) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)
    missing = project / worker_native_result_path(
        "architect-action", "architect-0", 1,
    )
    missing.unlink()

    with pytest.raises(
        EvidenceCollectionError,
        match="NATIVE_RESULT_EVIDENCE_MISSING",
    ):
        collect_product_evidence(
            project_root=project,
            canary_project_root=project,
            host="codex",
            archive=Path(archive),
            runtime_root=tmp_path / "runtime",
            development_root=tmp_path / "development",
            source_ref="local-marketplace-fixture",
            output=tmp_path / "artifact.json",
            evidence_output=tmp_path / "evidence.json",
            business_evidence=_create_business_evidence(project, build_id),
        )


def test_collector_counts_host_stop_report_as_unexpected_stop(tmp_path: Path) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id, host="claude-code")
    report_root = project / ".ae-state/host-runtime/stop-reports"
    report_root.mkdir(parents=True)
    (report_root / "unexpected.json").write_text(
        json.dumps({"reason_code": "HOST_RUNTIME_PROTOCOL_ERROR"}),
        encoding="utf-8",
    )
    host_output = project / "claude.stream.jsonl"
    host_output.write_text(
        json.dumps({
            "type": "result",
            "total_cost_usd": 0.75,
            "usage": {
                "input_tokens": 12,
                "cache_read_input_tokens": 30,
                "cache_creation_input_tokens": 4,
                "output_tokens": 5,
            },
        }) + "\n",
        encoding="utf-8",
    )
    _record_single_claude_attempt(host_output)

    evidence = collect_product_evidence(
        project_root=project,
        canary_project_root=project,
        host="claude-code",
        archive=Path(archive),
        runtime_root=tmp_path / "runtime",
        development_root=tmp_path / "development",
        source_ref="local-marketplace-fixture",
        output=tmp_path / "artifact.json",
        evidence_output=tmp_path / "evidence.json",
        business_evidence=_create_business_evidence(project, build_id),
        host_output=host_output,
    )

    assert evidence["unexpected_stops"] == 1


def test_collector_accepts_allowlisted_provider_stop_report(tmp_path: Path) -> None:
    report_root = tmp_path / ".ae-state/host-runtime/stop-reports"
    report_root.mkdir(parents=True)
    (report_root / "provider.json").write_text(
        json.dumps({"reason_code": "HOST_PROVIDER_STREAM_IDLE_TIMEOUT"}),
        encoding="utf-8",
    )

    assert _unexpected_stop_report_count(tmp_path) == 1


def test_validator_rechecks_content_addressed_project_sources(
    tmp_path: Path,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id)
    (tmp_path / "runtime").mkdir()
    (tmp_path / "development").mkdir()
    artifact = tmp_path / "codex-artifact.json"
    evidence_path = tmp_path / "codex.json"
    evidence = collect_product_evidence(
        project_root=project,
        canary_project_root=project,
        host="codex",
        archive=Path(archive),
        runtime_root=tmp_path / "runtime",
        development_root=tmp_path / "development",
        source_ref="local-marketplace-fixture",
        output=artifact,
        evidence_output=evidence_path,
        business_evidence=_create_business_evidence(project, build_id),
    )
    _set_fixture_acceptance_counts(evidence, artifact)

    assert evaluate_host_evidence(
        evidence,
        evidence_root=tmp_path,
        source_root=project,
        canary_root=project,
    )["status"] == "pass"

    native = project / worker_native_result_path(
        "architect-action", "architect-0", 1,
    )
    native.write_text('{"tampered": true}\n', encoding="utf-8")
    with pytest.raises(
        ProductAcceptanceError,
        match="CANARY_NATIVE_RESULT_MISMATCH",
    ):
        evaluate_host_evidence(
            evidence,
            evidence_root=tmp_path,
            source_root=project,
            canary_root=project,
        )


@pytest.mark.parametrize("canary_layout", ["separate", "reuse", "symlink", "shared", "nested"])
def test_dual_host_validator_cli_uses_separate_project_roots(
    tmp_path: Path,
    canary_layout: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    evidence_paths: dict[str, Path] = {}
    project_roots: dict[str, Path] = {}
    canary_roots: dict[str, Path] = {}
    for host in ("codex", "claude-code"):
        project = tmp_path / host
        project.mkdir()
        _create_project(project, build_id, host=host)
        project_roots[host] = project
        if canary_layout == "reuse":
            canary = project
        elif canary_layout == "nested":
            canary = project / "canary"
            canary.mkdir()
            _create_project(canary, build_id, host=host)
        elif canary_layout == "symlink":
            canary = tmp_path / f"{host}-canary-link"
            canary.symlink_to(project, target_is_directory=True)
        elif canary_layout == "shared":
            canary = tmp_path / f"{host}-canary"
            canary.mkdir()
            _create_project(canary, build_id, host=host)
        else:
            canary = tmp_path / f"{host}-canary"
            canary.mkdir()
            _create_project(canary, build_id, host=host)
        canary_roots[host] = (
            tmp_path / "shared-canary" if canary_layout == "shared" else canary
        )
        runtime = tmp_path / f"{host}-runtime"
        development = tmp_path / f"{host}-development"
        runtime.mkdir()
        development.mkdir()
        host_output = None
        if host == "claude-code":
            host_output = project / ".ae-state" / "claude.stream.jsonl"
            host_output.write_text(
                json.dumps({
                    "type": "result",
                    "total_cost_usd": 0.5,
                    "usage": {
                        "input_tokens": 12,
                        "cache_read_input_tokens": 30,
                        "cache_creation_input_tokens": 4,
                        "output_tokens": 5,
                    },
                }) + "\n",
                encoding="utf-8",
            )
            _record_single_claude_attempt(host_output)
        artifact_path = tmp_path / f"{host}-artifact.json"
        evidence_path = tmp_path / f"{host}-evidence.json"
        collect_product_evidence(
            project_root=project,
            canary_project_root=canary,
            host=host,
            archive=Path(archive),
            runtime_root=runtime,
            development_root=development,
            source_ref=f"local-{host}-marketplace-fixture",
            output=artifact_path,
            evidence_output=evidence_path,
            business_evidence=_create_business_evidence(project, build_id),
            host_output=host_output,
        )
        evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
        _set_fixture_acceptance_counts(evidence, artifact_path, evidence_path)
        evidence_paths[host] = evidence_path

    registries = {
        host: json.loads(path.read_text(encoding="utf-8"))["installation"]
        ["registry_evidence"]
        for host, path in evidence_paths.items()
    }
    monkeypatch.setattr(
        _acceptance_module,
        "probe_installed_plugin",
        lambda host, **_kwargs: registries[host],
    )
    argv = [
        "product_acceptance.py",
        "--archive", str(archive),
        "--evidence", str(evidence_paths["codex"]),
        "--evidence", str(evidence_paths["claude-code"]),
        "--evidence-root", str(tmp_path),
        "--project-root", f"codex={project_roots['codex']}",
        "--project-root", f"claude-code={project_roots['claude-code']}",
        "--canary-root", f"codex={canary_roots['codex']}",
        "--canary-root", f"claude-code={canary_roots['claude-code']}",
    ]
    monkeypatch.setattr(sys, "argv", argv)

    if canary_layout == "separate":
        assert _acceptance_module.main() == 0
        verdict = json.loads(capsys.readouterr().out)
        assert verdict["levels"] == {"L3": "pass", "L4": "pass"}
    elif canary_layout == "nested":
        with pytest.raises(ProductAcceptanceError, match="RELEASE_PROJECT_ROOT_OVERLAP"):
            _acceptance_module.main()
    else:
        expected_error = (
            "CANARY_EVENT_STORE_ROOT_MISMATCH"
            if canary_layout == "shared"
            else "RELEASE_PROJECT_ROOT_REUSED"
        )
        with pytest.raises(ProductAcceptanceError, match=expected_error):
            _acceptance_module.main()
    with pytest.raises(ProductAcceptanceError, match="CANARY_ROOT_REQUIRED"):
        evaluate_release_evidence(
            [json.loads(path.read_text(encoding="utf-8")) for path in evidence_paths.values()],
            evidence_root=tmp_path,
            source_roots=project_roots,
        )


def test_claude_collector_rejects_host_output_outside_project_root(
    tmp_path: Path,
) -> None:
    archive, build_id = _create_candidate(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    _create_project(project, build_id, host="claude-code")
    host_output = tmp_path / "claude.stream.jsonl"
    host_output.write_text(
        json.dumps({
            "type": "result",
            "total_cost_usd": 0.5,
            "usage": {
                "input_tokens": 1,
                "cache_read_input_tokens": 1,
                "output_tokens": 1,
            },
        }) + "\n",
        encoding="utf-8",
    )

    with pytest.raises(
        EvidenceCollectionError,
        match="CLAUDE_USAGE_ATTESTATION_PATH_INVALID",
    ):
        collect_product_evidence(
            project_root=project,
            canary_project_root=project,
            host="claude-code",
            archive=Path(archive),
            runtime_root=tmp_path / "runtime",
            development_root=tmp_path / "development",
            source_ref="local-marketplace-fixture",
            output=tmp_path / "artifact.json",
            evidence_output=tmp_path / "evidence.json",
            business_evidence=_create_business_evidence(project, build_id),
            host_output=host_output,
        )


def test_collector_cli_explains_missing_natural_recovery_in_chinese(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "collect_product_evidence.py",
            "--project-root", "/tmp/project",
            "--host", "claude-code",
            "--archive", "/tmp/candidate.tar.gz",
            "--runtime-root", "/tmp/runtime",
            "--development-root", "/tmp/development",
            "--canary-project-root", "/tmp/project",
            "--output", "/tmp/artifact.json",
            "--evidence-output", "/tmp/evidence.json",
            "--validation-level", "L3",
        ],
    )

    def reject_collection(**_kwargs: object) -> dict[str, object]:
        raise EvidenceCollectionError("CANARY_RECOVERY_MISSING")

    monkeypatch.setattr(
        _collector_module,
        "collect_product_evidence",
        reject_collection,
    )

    with pytest.raises(SystemExit) as error:
        _collector_module.main()

    assert error.value.code == 2
    message = capsys.readouterr().err
    assert "CANARY_RECOVERY_MISSING" in message
    assert "缺少符合 L3 要求的 Architect 同一 Action 修复记录" in message
    assert "其他阶段的修复不计入本项证据" in message
    assert "不得重跑同一提示词" in message


@pytest.mark.parametrize(
    ("raised_error", "reported_code"),
    [
        ("CANARY_RECOVERY_MISSING", "CANARY_RECOVERY_MISSING"),
        ("/private/path/to/evidence", "EVIDENCE_COLLECTION_FAILED"),
    ],
)
def test_collector_cli_writes_failure_report_without_claiming_success(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    raised_error: str,
    reported_code: str,
) -> None:
    failure_output = tmp_path / "failure.json"
    success_output = tmp_path / "artifact.json"
    evidence_output = tmp_path / "evidence.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "collect_product_evidence.py",
            "--project-root", str(tmp_path / "project"),
            "--host", "claude-code",
            "--archive", str(tmp_path / "candidate.tar.gz"),
            "--runtime-root", str(tmp_path / "runtime"),
            "--development-root", str(tmp_path / "development"),
            "--canary-project-root", str(tmp_path / "project"),
            "--output", str(success_output),
            "--evidence-output", str(evidence_output),
            "--failure-output", str(failure_output),
            "--validation-level", "L3",
        ],
    )

    def reject_collection(**_kwargs: object) -> dict[str, object]:
        raise EvidenceCollectionError(raised_error)

    monkeypatch.setattr(
        _collector_module,
        "collect_product_evidence",
        reject_collection,
    )

    with pytest.raises(SystemExit) as error:
        _collector_module.main()

    assert error.value.code == 2
    failure = json.loads(failure_output.read_text(encoding="utf-8"))
    assert failure == {
        "error_code": reported_code,
        "host": "claude-code",
        "status": "failed",
        "validation_level": "L3",
    }
    assert not success_output.exists()
    assert not evidence_output.exists()
    assert "产品证据采集失败" in capsys.readouterr().err


def test_collector_cli_does_not_overwrite_existing_failure_report(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    failure_output = tmp_path / "failure.json"
    failure_output.write_text("keep existing evidence\n", encoding="utf-8")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "collect_product_evidence.py",
            "--project-root", str(tmp_path / "project"),
            "--host", "claude-code",
            "--archive", str(tmp_path / "candidate.tar.gz"),
            "--runtime-root", str(tmp_path / "runtime"),
            "--development-root", str(tmp_path / "development"),
            "--canary-project-root", str(tmp_path / "project"),
            "--output", str(tmp_path / "artifact.json"),
            "--evidence-output", str(tmp_path / "evidence.json"),
            "--failure-output", str(failure_output),
            "--validation-level", "L3",
        ],
    )

    def reject_collection(**_kwargs: object) -> dict[str, object]:
        raise EvidenceCollectionError("CANARY_RECOVERY_MISSING")

    monkeypatch.setattr(
        _collector_module,
        "collect_product_evidence",
        reject_collection,
    )

    with pytest.raises(SystemExit) as error:
        _collector_module.main()

    assert error.value.code == 2
    assert failure_output.read_text(encoding="utf-8") == "keep existing evidence\n"
    assert "FileExistsError" in capsys.readouterr().err


@pytest.mark.parametrize("history", ["x", [1]])
def test_recovery_candidate_parser_rejects_malformed_rejection_history(
    tmp_path: Path,
    history: object,
) -> None:
    outcome_root = tmp_path / ".ae-state/host-runtime/outcomes"
    outcome_root.mkdir(parents=True)
    journal = {
        "schema_version": "1.1",
        "status": "accepted",
        "action_message_id": "action-1",
        "accepted_result_message_id": "result-1",
        "attempt": 2,
        "rejection_history": history,
        "result": {"message_id": "result-1", "causation_id": "action-1"},
    }
    (outcome_root / "action-1.json").write_text(
        json.dumps(journal),
        encoding="utf-8",
    )

    candidates = _collector_module._journal_recovery_candidates(
        tmp_path,
        [{"message_id": "action-1", "spawn": {}}],
        {"action-1": ("result-1", 3)},
        {
            "action-1": [{
                "sequence": 2,
                "causation_id": "action-1",
                "payload": {
                    "action_message_id": "action-1",
                    "error_code": "RESULT_REJECTED",
                    "violations": [],
                    "candidate_sha256": "a" * 64,
                    "candidate_result_message_id": "rejected-result",
                    "rejection_source": "core_result",
                },
            }],
        },
    )

    assert candidates == []


@pytest.mark.parametrize(
    "stage",
    ["architect", "developer", "critic", "system_deep_audit", "unknown", None],
)
def test_only_architect_coordinator_repair_counts_as_canary_recovery(
    tmp_path: Path, stage: str | None,
) -> None:
    action_id = "action-1"
    rejection = {
        "error_code": "RESULT_REJECTED",
        "violations": ["invalid plan"],
        "candidate_sha256": "a" * 64,
        "candidate_result_message_id": "rejected-result",
        "rejection_source": "core_result",
    }
    outcome_root = tmp_path / ".ae-state/host-runtime/outcomes"
    outcome_root.mkdir(parents=True)
    (outcome_root / f"{action_id}.json").write_text(
        json.dumps({
            "schema_version": "1.1",
            "status": "accepted",
            "action_message_id": action_id,
            "accepted_result_message_id": "accepted-result",
            "attempt": 2,
            "rejection_history": [rejection],
            "result": {
                "message_id": "accepted-result",
                "causation_id": action_id,
            },
        }),
        encoding="utf-8",
    )
    candidates = _collector_module._journal_recovery_candidates(
        tmp_path,
        [{
            "message_id": action_id,
            "stage": stage,
            "spawn": {},
        }],
        {action_id: ("accepted-result", 3)},
        {action_id: [{
            "sequence": 2,
            "causation_id": action_id,
            "payload": {"action_message_id": action_id, **rejection},
        }]},
    )

    if stage == "architect":
        assert candidates == [(
            action_id, "coordinator_repair", "worker_outcomes_committed"
        )]
    else:
        assert candidates == []


@pytest.mark.parametrize("raw", ["{not-json", '[{"status":"accepted"}]'])
def test_recovery_candidate_parser_reports_damaged_journal(
    tmp_path: Path,
    raw: str,
) -> None:
    outcome_root = tmp_path / ".ae-state/host-runtime/outcomes"
    outcome_root.mkdir(parents=True)
    (outcome_root / "action-1.json").write_text(raw, encoding="utf-8")

    with pytest.raises(EvidenceCollectionError, match="OUTCOME_JOURNAL_INVALID"):
        _collector_module._journal_recovery_candidates(
            tmp_path,
            [{"message_id": "action-1", "spawn": {}}],
            {"action-1": ("result-1", 3)},
            {"action-1": []},
        )
