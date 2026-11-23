"""从 Release 压缩包执行单宿主安装后验收。"""

from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

# 允许发布验收脚本通过系统 Python 直接启动；uv/安装后的入口不受影响。
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from auto_engineering.build_identity import validate_build_info  # noqa: E402
from scripts.release_archive import (  # noqa: E402
    release_archive_content_digest,
)

try:
    from scripts.check_host_package import check_host_package
except ModuleNotFoundError:  # 直接执行解压目录内的脚本
    from check_host_package import check_host_package


_HOST_ENV = {
    "claude-code": ("CLAUDE_CODE", "1"),
    "codex": ("CODEX_THREAD_ID", "release-acceptance"),
}


def _file_sha256(path: Path) -> str:
    """按块计算归档文件自身的摘要，避免将整个文件载入内存。"""
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _acceptance_environment(host: str) -> dict[str, str]:
    """构造归档 smoke 的宿主事实，不改变真实运行时门禁。"""

    if host not in _HOST_ENV:
        raise ValueError(f"未知宿主: {host}")
    environment = os.environ.copy()
    for key in (
        "CLAUDE_CODE",
        "CLAUDE_CODE_ENTRYPOINT",
        "CLAUDE_CODE_SESSION_ID",
        "CODEX_THREAD_ID",
        "CODEX_SESSION_ID",
        "CODEX_SANDBOX",
    ):
        environment.pop(key, None)
    host_key, host_value = _HOST_ENV[host]
    environment[host_key] = host_value
    # 真实 Claude Code 会话会注入稳定 session id；归档 smoke 必须显式模拟
    # 该宿主事实，否则运行时应当正确地拒绝无主 CONTINUE Action。
    if host == "claude-code":
        environment["CLAUDE_CODE_SESSION_ID"] = "release-acceptance"
    else:
        environment["CODEX_SESSION_ID"] = "release-acceptance"
    return environment


def _safe_extract_archive(package: tarfile.TarFile, destination: Path) -> None:
    """兼容旧 Python 的安全 tar 解压，拒绝路径穿越和链接成员。"""
    resolved_destination = destination.resolve()
    for member in package.getmembers():
        target = (resolved_destination / member.name).resolve()
        if (
            not target.is_relative_to(resolved_destination)
            or member.issym()
            or member.islnk()
        ):
            raise ValueError(f"不安全的归档路径: {member.name}")
        if "filter" in inspect.signature(package.extract).parameters:
            package.extract(member, resolved_destination, filter="data")
        else:
            package.extract(member, resolved_destination)


def _read_archive_build_info(root: Path) -> dict[str, str]:
    """读取并校验归档身份，避免 smoke 结果脱离候选制品。"""

    try:
        payload = json.loads(
            (root / "build-info.json").read_text(encoding="utf-8")
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("归档缺少有效 build-info.json") from exc
    if (
        not isinstance(payload, dict)
    ):
        raise RuntimeError("归档 build-info.json 身份无效")
    try:
        return validate_build_info(payload)
    except ValueError as exc:
        raise RuntimeError("归档 build-info.json 身份无效") from exc


def _run(
    command: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout: int = 120,
) -> subprocess.CompletedProcess[str]:
    command = _command_for_platform(command)
    result = subprocess.run(
        command,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(f"命令失败 ({result.returncode}): {' '.join(command)}\n{detail}")
    return result


def _command_for_platform(
    command: list[str],
    *,
    platform: str = sys.platform,
) -> list[str]:
    """Windows 通过 Git for Windows 的 POSIX shell 启动包内脚本。"""

    if platform != "win32" or not command:
        return command
    try:
        with Path(command[0]).open("rb") as runner_file:
            shebang = runner_file.readline(256).strip()
    except OSError:
        return command
    if shebang != b"#!/bin/sh":
        return command

    shell = shutil.which("sh") or shutil.which("bash")
    if shell is None:
        raise RuntimeError("WINDOWS_POSIX_SHELL_REQUIRED")
    return [shell, *command]


def _write_project_fixture(project: Path) -> None:
    """只写标准工程入口，证明运行时不依赖 Init Engineering manifest。"""
    (project / ".ae-state").mkdir()
    (project / "src").mkdir()
    (project / "src" / "main.py").write_text("VALUE = 1\n", encoding="utf-8")
    (project / "pyproject.toml").write_text(
        '[project]\nname = "acceptance-fixture"\nversion = "0.1.0"\n'
        'requires-python = ">=3.12"\n',
        encoding="utf-8",
    )


def _verify_packaged_claude_attempt_manifest(
    plugin_root: Path,
    workspace: Path,
    environment: dict[str, str],
) -> list[str]:
    """以假宿主执行安装包适配器，核对调用前后两次持久化事实。"""

    probe = workspace / "claude-attempt-probe"
    probe.mkdir()
    output = probe / "claude.stream.jsonl"
    fake_claude = probe / "claude"
    fake_claude.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "from pathlib import Path\n"
        "manifest = json.loads(Path(sys.argv[-1] + '.attempts.json').read_text())\n"
        "if manifest.get('attempts') != "
        "[{'index': 0, 'state': 'started', 'start': 0}]:\n"
        "    raise SystemExit(76)\n"
        "print(json.dumps({'type': 'result', 'total_cost_usd': 0.25, "
        "'usage': {'input_tokens': 1, 'cache_read_input_tokens': 0, "
        "'cache_creation_input_tokens': 0, 'output_tokens': 1}}))\n",
        encoding="utf-8",
    )
    fake_claude.chmod(0o700)
    _run(
        [
            str(plugin_root / "scripts" / "ae-host-run"),
            "--project-root", str(probe),
            "--output", str(output),
            "--max-runtime-seconds", "45",
            "--", str(fake_claude), str(output),
        ],
        cwd=probe,
        env=environment,
        timeout=60,
    )
    try:
        raw = output.read_bytes()
        manifest = json.loads(Path(f"{output}.attempts.json").read_text(encoding="utf-8"))
        result = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("安装制品未生成有效 Claude 逐次尝试证据") from exc
    if (
        not isinstance(result, dict)
        or result.get("type") != "result"
        or result.get("total_cost_usd") != 0.25
        or not isinstance(manifest, dict)
        or manifest.get("schema_version") != "1.0"
        or manifest.get("output_bytes") != len(raw)
        or manifest.get("output_sha256") != hashlib.sha256(raw).hexdigest()
        or manifest.get("attempts") != [{
            "index": 0,
            "state": "finished",
            "start": 0,
            "end": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "exit_code": 0,
        }]
    ):
        raise RuntimeError("安装制品 Claude 逐次尝试证据与原始输出不一致")
    return ["claude_attempt_manifest"]


def _last_json_object(output: str) -> dict[str, object]:
    """提取 CLI 输出中的最后一个 JSON 对象。"""
    objects = [
        json.loads(line)
        for line in output.splitlines()
        if line.startswith("{") and line.endswith("}")
    ]
    if not objects or not isinstance(objects[-1], dict):
        raise RuntimeError("CLI 未返回有效 JSON 对象")
    return objects[-1]


def _verify_event_store_lifecycle(
    resolver: str,
    project: Path,
    environment: dict[str, str],
    init_output: str,
) -> list[str]:
    """验证隔离项目的 status 与 thread_id resume 生命周期。"""
    action = _last_json_object(init_output)
    thread_id = action.get("thread_id")
    if not isinstance(thread_id, str) or not thread_id:
        raise RuntimeError("最小 Tick 未生成有效 thread_id")

    status = _run(
        [
            resolver,
            "dev-loop",
            "--status",
            "--format",
            "json",
            "--project-root",
            str(project),
        ],
        cwd=project,
        env=environment,
    )
    status_payload = _last_json_object(status.stdout)
    if status_payload.get("thread_id") != thread_id:
        raise RuntimeError("status 返回的 thread_id 与初始化结果不一致")

    resumed = _run(
        [
            resolver,
            "dev-loop",
            "--resume",
            thread_id,
            "--project-root",
            str(project),
        ],
        cwd=project,
        env=environment,
    )
    resumed_action = _last_json_object(resumed.stdout)
    if resumed_action.get("thread_id") != thread_id:
        raise RuntimeError("resume 返回的 thread_id 与初始化结果不一致")
    return ["status", "resume"]


def _verify_build_identity_preflight(
    resolver: str,
    project: Path,
    environment: dict[str, str],
    expected_build_id: str,
) -> list[str]:
    """让归档 smoke 实际执行安装插件入口的 Build Identity 预检。"""

    result = _run(
        [resolver, "build-info", "--expect-build-id", expected_build_id],
        cwd=project,
        env=environment,
    )
    observed = _last_json_object(result.stdout)
    expected_version = expected_build_id.split("+", 1)[0]
    if (
        observed.get("build_id") != expected_build_id
        or observed.get("version") != expected_version
        or observed.get("source_kind") != "packaged"
    ):
        raise RuntimeError("归档 smoke 的宿主 Build Identity 预检结果无效")
    return ["build_identity_preflight"]


def _verify_runtime_semantic_contract(
    install_root: Path,
    environment: dict[str, str],
) -> list[str]:
    """在解压制品内执行身份与设计权威的最小语义契约。"""

    program = (
        "from auto_engineering.host.runtime_identity import ExecutionIdentity;"
        "from auto_engineering.loop.design_authority import DesignAuthorityPolicy;"
        "w=ExecutionIdentity.worker(stage='architect');"
        "p=DesignAuthorityPolicy.default();"
        "assert not w.may_drive_loop and not w.may_spawn_workers;"
        "assert p.authority_for('research').value == 'advisory';"
        "print('semantic-contract-ok')"
    )
    _run(
        ["uv", "run", "--project", str(install_root), "python", "-c", program],
        cwd=install_root,
        env=environment,
    )
    return ["runtime_identity", "design_authority"]


def _hermetic_sync(
    install_root: Path,
    environment: dict[str, str],
    wheel_cache: Path | None,
) -> None:
    """只使用显式受控缓存和锁文件安装，禁止验收时临时联网解析。"""

    if wheel_cache is None or not wheel_cache.is_dir():
        raise RuntimeError("HERMETIC_CACHE_REQUIRED")
    environment["UV_CACHE_DIR"] = str(wheel_cache.resolve())
    hermetic_env = dict(environment)
    _run(
        [
            "uv", "sync", "--frozen", "--offline",
            "--project", str(install_root),
        ],
        cwd=install_root,
        env=hermetic_env,
    )


def accept_archive(
    archive: Path,
    host: str,
    workspace: Path,
    wheel_cache: Path | None = None,
) -> dict[str, object]:
    """执行可自动化的归档 smoke；不冒充真实宿主产品安装。"""
    if host not in _HOST_ENV:
        raise ValueError(f"未知宿主: {host}")

    archive_file_digest = _file_sha256(archive)
    with tarfile.open(archive, "r:gz") as package:
        archive_digest = release_archive_content_digest(package)

    install_root = workspace / "plugin"
    install_root.mkdir(parents=True)
    with tarfile.open(archive, "r:gz") as package:
        _safe_extract_archive(package, install_root)

    build_info = _read_archive_build_info(install_root)
    if archive_digest != build_info["content_sha256"]:
        raise RuntimeError("归档内容摘要与 build-info.json 不一致")
    errors = check_host_package(install_root, host)
    if errors:
        raise RuntimeError("; ".join(errors))

    environment = _acceptance_environment(host)

    plugin_root = (install_root / "plugins" / "auto-engineering").resolve()
    if not (plugin_root / "bin" / "ae-run").is_file():
        raise RuntimeError("安装制品缺少嵌套插件入口 plugins/auto-engineering/bin/ae-run")
    _hermetic_sync(plugin_root, environment, wheel_cache)

    project = workspace / "project"
    project.mkdir()
    _run(["git", "init", "-q"], cwd=project, env=environment)
    _write_project_fixture(project)
    if (project / ".ae-state" / "init-manifest.json").exists():
        raise RuntimeError("验收 fixture 不得依赖 init-manifest.json")

    resolver = str(plugin_root / "bin" / "ae-run")
    build_identity_evidence = _verify_build_identity_preflight(
        resolver,
        project,
        environment,
        build_info["build_id"],
    )
    doctor = _run(
        [resolver, "doctor", "--project-root", str(project)],
        cwd=project,
        env=environment,
    )
    if "宿主模式已启用" not in doctor.stdout:
        raise RuntimeError("doctor 未识别目标宿主")
    cli_help = _run(
        [resolver, "dev-loop", "--help"],
        cwd=project,
        env=environment,
    )
    if (
        "--record-worker-outcome" not in cli_help.stdout
        or "--isolation-evidence" not in cli_help.stdout
    ):
        raise RuntimeError("安装制品缺少 Worker 宿主事实回写入口")

    tick = _run(
        [
            resolver,
            "dev-loop",
            f"{host} release acceptance",
            "--init",
        ],
        cwd=project,
        env=environment,
    )
    action = _last_json_object(tick.stdout)
    if action.get("action") not in {"project_setup_required", "architect"}:
        raise RuntimeError("无配置最小 Tick 未进入合法 Setup/Architect Action")
    if (project / "ae.toml").exists():
        raise RuntimeError("无配置最小 Tick 不得自动写入 ae.toml")
    lifecycle_evidence = _verify_event_store_lifecycle(
        resolver,
        project,
        environment,
        tick.stdout,
    )
    semantic_evidence = _verify_runtime_semantic_contract(
        plugin_root,
        environment,
    )
    claude_attempt_evidence = (
        _verify_packaged_claude_attempt_manifest(plugin_root, workspace, environment)
        if host == "claude-code" else []
    )
    return {
        "host": host,
        "archive_smoke": {
            "status": "pass",
            "version": build_info["version"],
            "build_id": build_info["build_id"],
            "archive_sha256": archive_file_digest,
            "content_sha256": build_info["content_sha256"],
            "evidence": [
                "package_contract",
                "isolated_uv_sync",
                *build_identity_evidence,
                "doctor",
                "worker_outcome_bridge",
                "minimal_tick",
                "feature_manifest_defaults",
                "manifest_free_project_profile",
                *lifecycle_evidence,
                *semantic_evidence,
                *claude_attempt_evidence,
            ],
        },
        "product_install": {
            "status": "not_run",
            "evidence_validator": "scripts/product_acceptance.py",
            "reason": (
                "自动验收仅模拟宿主信号；"
                "需要在真实 Claude Code 或 Codex 产品内完成安装验收"
            ),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--host", choices=sorted(_HOST_ENV), required=True)
    parser.add_argument("--wheel-cache", type=Path)
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix=f"ae-{args.host}-") as temporary:
        report = accept_archive(
            args.archive.resolve(),
            args.host,
            Path(temporary),
            args.wheel_cache,
        )
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
