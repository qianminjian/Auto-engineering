# Python unittest ProjectProfile Support Implementation Plan

> **Execution:** Inline in the current task; no subagent capability is available.

**Goal:** Let a zero-dependency Python project declare its real unittest command in `pyproject.toml`, have ProjectProfile retain it, and make Setup advance only after Core verifies that command.

**Architecture:** Keep the existing LocalProbeProvider and ProjectSetupService as the only discovery and verification path. Add one explicit command declaration under `[tool.auto-engineering.commands]`; do not infer a framework from arbitrary source files or add a second profile/state source.

**Tech Stack:** Python 3.13, `tomllib`, ProjectProfile, pytest.

---

### Task 1: Read explicit Python commands into ProjectProfile

**Files:** Modify `auto_engineering/project_profile/providers.py`; test `tests/test_project_profile_resolver.py`.

- [x] Add a failing test with `pyproject.toml` containing `[project]` metadata, `[tool.auto-engineering.commands] test = [".venv/bin/python", "-m", "unittest", "discover", "-s", "tests", "-v"]`, and `src/` plus `tests/`; assert the resolved profile retains the exact argument array.
- [x] Run the focused pytest selection; confirm failure because the current provider drops the explicit command.
- [x] Parse only supported non-empty string-array commands from `[tool.auto-engineering.commands]`; malformed declarations fail with a stable ProjectProfile command error, not silently ignored.
- [x] Re-run the focused tests and confirm the command is present without adding dependencies or a build backend.

### Task 2: Require the declared test command when Setup completes

**Files:** Modify `auto_engineering/loop/project_setup_service.py`; test `tests/test_project_setup_protocol.py`.

- [x] Add a failing regression test showing Setup remains active when Python/source roots exist but no test command is declared.
- [x] Confirm the current `require_test_command=False` path incorrectly advances.
- [x] Re-resolve Setup completion with `require_test_command=True`; preserve bounded retries and return the missing capability through the current Core Action.
- [x] Re-run the focused tests, including a passing case with the explicit unittest command.

### Task 3: Tell Setup how to declare zero-dependency Python projects

**Files:** Modify `auto_engineering/loop/action_builder.py`, `skills/auto-engineering/SKILL.md`, `commands/dev-loop.md`, and `tests/test_project_setup_protocol.py`.

- [x] Add a failing protocol assertion requiring minimal `[project]` metadata and the explicit command table for standard-library unittest, while forbidding added dev dependencies when the design says zero dependencies.
- [x] Confirm it fails before the prompt update.
- [x] State that Python needs minimal `[project]` metadata and that `test` must be a non-empty argv array matching the design; mirror this in the Action, Skill, and CLI command.

- [x] Keep the existing design-first and offline rules; do not add a build backend unless the design requires package building.
- [x] Run focused protocol and host-neutral tests: 103 passed.

### Task 4: Keep Setup gates within the design's tool scope

**Files:** Modify `auto_engineering/loop/tick_gate_runner.py`; test `tests/test_project_profile_gates.py`.

- [x] Add a failing test showing Setup currently runs undeclared lint/type-check/build commands.
- [x] Preserve the normal Loop gate set; during `project_setup` only, mark undeclared optional Profile commands not applicable and execute declared commands.
- [x] Confirm a declared test command still runs and remains required by Setup revalidation.
- [x] Run targeted Setup and stage-transition regression tests; Ruff and mypy pass.

### Task 5: Verify and prepare a fresh host canary

**Files:** No further source files; use a new acceptance directory and preserve T1001–T1008 evidence.

- [ ] Run affected resolver/setup tests, Ruff, and mypy for changed Python files after the final change.
- [ ] Run the serial full suite and explicit coverage; 3184 passed, 1 skipped, coverage 90%.
- [x] Rebuild as `7df03efb5d28437d`, pass Codex and Claude archive smoke, install the same Build in both hosts, and verify its identity from Core.
- [ ] Use a fresh independent-Git Codex project, project-local runtime/cache, network disabled, and true `$auto-engineering` entry without `--ephemeral`; ephemeral mode loses the parent rollout needed for worker observation.
- [x] T1007 confirmed the Setup gate fix and declared unittest pass, but ephemeral Codex prevented Worker observation validation; preserve the active-action failure and do not resume it.
- [x] T1008 used persistent Codex and confirmed Setup/unittest/gate behavior. Core then required Hatchling for a planned regular package; the fixture explicitly prohibited packaging, so Setup correctly failed closed. Future fixture design must allow packaging rather than weaken that project rule.
- [x] T1009 Setup/build fixture: explicitly permitted the required PEP 517/Hatchling source package and used a persistent Codex session; Setup, declared unittest and package build passed, then run reached Architect. The native Codex wait returned `completed`, but its Hook observation was not persisted: all six AE Hooks remain pending review (zero enabled), and Core rejected the outcome with `WORKER_OBSERVATION_MISMATCH` / `OWNER_SESSION_OWNERSHIP_UNCERTAIN`. This is not L3; preserve the test directory and do not resume T1009. A fresh canary still requires user review of Hooks first.
- [ ] Pass only if Core accepts the declared test command, runs the Setup verification, does not demand design-excluded optional tooling, and completes the required stages; otherwise preserve the failed canary and record its exact stop reason.

**T1007 evidence:** First Core command was `dev-loop --init`; Setup created minimal metadata, exact unittest declaration, `.venv`, and a smoke test. The declared test passed, Core accepted Setup and entered Gap Scan/Architect, and the Setup gate fix was exercised successfully. The run then failed at worker evidence: the ephemeral Codex parent had no persisted rollout, so Core rejected `WORKER_OBSERVATION_MISMATCH:architect-0`; after bounded retries and host stop, Core reported `WAIT_RESOURCE/OWNER_SESSION_OWNERSHIP_UNCERTAIN`. This is not a complete L3 pass. Preserve T1007 without resuming it.

**T1008 evidence:** Persistent Codex resolved the Worker observation issue and Setup passed the exact standard-library unittest command. After Architect planned a regular package, Core correctly required PEP 517/Hatchling; because this test fixture prohibited build backends, the agent submitted `PROJECT_SETUP_SCOPE_VIOLATION` and Core reached `WAIT_RESOURCE/PROJECT_SETUP_RETRY_EXHAUSTED`. This is a fixture/design conflict, not permission to bypass packaging. Preserve T1008 without resuming it.

**T1009 evidence:** The corrected fixture allowed the required Hatchling source package. Setup validation, declared unittest and `uv build` succeeded, and the run reached Architect. The host reported the worker as completed, but no enabled/reviewed Codex Hook persisted that wait observation; Core rejected the submitted result and remained in a safe resource wait. Preserve T1009 without resuming it; this evidence does not satisfy L3.

**EARS acceptance:** While a Python Setup design requires standard-library `unittest` and zero dependencies, when Setup completes, ProjectProfile shall contain the declared test argument array, Core shall execute it before advancing, and undeclared optional lint/type-check/build gates shall be marked not applicable only for Setup; if metadata or the test command is absent or invalid, Core shall remain in Setup with a precise missing-capability result and shall not add dependencies or a build backend.
