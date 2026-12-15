"""核验宿主 CLI 实际原生程序的系统代码签名。"""

from __future__ import annotations

import json
import platform
import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

CommandRunner = Callable[[list[str]], subprocess.CompletedProcess[str]]

_SIGNERS = {
    "codex": (
        "Developer ID Application: OpenAI OpCo, LLC (2DC432GLL2)",
        "2DC432GLL2",
    ),
    "claude-code": (
        "Developer ID Application: Anthropic PBC (Q6L2SF6YDW)",
        "Q6L2SF6YDW",
    ),
}
_WINDOWS_PUBLISHERS = {
    "codex": "OpenAI OpCo, LLC",
    "claude-code": "Anthropic, PBC",
}
_CODEX_NATIVE_RESOLVER = r"""
const { createRequire } = require("node:module");
const path = require("node:path");
const entry = process.argv[1];
const targets = {
  darwin: {
    x64: ["@openai/codex-darwin-x64", "x86_64-apple-darwin", "codex"],
    arm64: ["@openai/codex-darwin-arm64", "aarch64-apple-darwin", "codex"],
  },
  win32: {
    x64: ["@openai/codex-win32-x64", "x86_64-pc-windows-msvc", "codex.exe"],
    arm64: ["@openai/codex-win32-arm64", "aarch64-pc-windows-msvc", "codex.exe"],
  },
};
const target = targets[process.platform]?.[process.arch];
if (!target) throw new Error("unsupported Codex platform or architecture");
const requireFromEntry = createRequire(entry);
let vendorRoot;
let platformManifest = null;
try {
  platformManifest = requireFromEntry.resolve(`${target[0]}/package.json`);
  vendorRoot = path.join(path.dirname(platformManifest), "vendor");
} catch {
  vendorRoot = path.join(path.dirname(path.dirname(entry)), "vendor");
}
const binary = path.join(vendorRoot, target[1], "bin", target[2]);
console.log(JSON.stringify({ binary, platformManifest }));
"""


class HostCliSignatureError(ValueError):
    """宿主 CLI 的原生程序身份无法通过系统签名验证。"""


def expected_vendor_identity(host: str) -> tuple[str, str]:
    """返回当前支持宿主的 Developer ID authority 与 Team ID。"""

    identity = _SIGNERS.get(host)
    if identity is None:
        raise HostCliSignatureError("HOST_CLI_VENDOR_UNSUPPORTED")
    return identity


def expected_windows_publisher(host: str) -> str:
    """返回 Windows 原生程序预期的发布者名称。"""

    identity = _WINDOWS_PUBLISHERS.get(host)
    if identity is None:
        raise HostCliSignatureError("HOST_CLI_VENDOR_UNSUPPORTED")
    return identity


def _run(
    command: list[str], *, runner: CommandRunner,
) -> subprocess.CompletedProcess[str]:
    try:
        result = runner(command)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise HostCliSignatureError("HOST_CLI_SIGNATURE_CHECK_FAILED") from exc
    if result.returncode != 0:
        raise HostCliSignatureError("HOST_CLI_SIGNATURE_CHECK_FAILED")
    return result


def _resolve_native_executable(
    host: str,
    cli_path: Path,
    *,
    system: str = "Darwin",
    runner: CommandRunner,
) -> Path:
    if host != "codex" or cli_path.suffix != ".js":
        try:
            return cli_path.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise HostCliSignatureError("HOST_CLI_EXECUTABLE_INVALID") from exc

    package_root = cli_path.parent.parent.resolve()
    try:
        package = json.loads((package_root / "package.json").read_text("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HostCliSignatureError("HOST_CLI_PACKAGE_INVALID") from exc
    if not isinstance(package, dict) or package.get("name") != "@openai/codex":
        raise HostCliSignatureError("HOST_CLI_PACKAGE_INVALID")
    node = shutil.which("node")
    if node is None:
        raise HostCliSignatureError("HOST_CLI_NODE_UNAVAILABLE")
    resolved = _run(
        [node, "-e", _CODEX_NATIVE_RESOLVER, str(cli_path)], runner=runner,
    )
    try:
        target = json.loads(resolved.stdout)
        native_path = Path(target["binary"]).resolve(strict=True)
        manifest_path = target.get("platformManifest")
        if manifest_path is not None:
            platform_manifest_path = Path(manifest_path)
            manifest = json.loads(
                platform_manifest_path.read_text(encoding="utf-8")
            )
            if not isinstance(manifest, dict):
                raise HostCliSignatureError("HOST_CLI_PACKAGE_INVALID")
            platform_version = manifest.get("version")
            platform_tag = "win32" if system == "Windows" else "darwin"
            expected_prefix = f"{package.get('version')}-{platform_tag}-"
            allowed_platforms = (
                {"codex-win32-arm64", "codex-win32-x64"}
                if system == "Windows" else
                {"codex-darwin-arm64", "codex-darwin-x64"}
            )
            if (
                manifest.get("name") != "@openai/codex"
                or platform_manifest_path.parent.name not in allowed_platforms
                or not isinstance(platform_version, str)
                or not platform_version.startswith(expected_prefix)
            ):
                raise HostCliSignatureError("HOST_CLI_PACKAGE_INVALID")
    except HostCliSignatureError:
        raise
    except (KeyError, OSError, RuntimeError, TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HostCliSignatureError("HOST_CLI_EXECUTABLE_INVALID") from exc
    if not native_path.is_file():
        raise HostCliSignatureError("HOST_CLI_EXECUTABLE_INVALID")
    return native_path


def _verify_executable(
    host: str,
    executable: Path,
    *,
    runner: CommandRunner,
) -> dict[str, str]:
    expected = expected_vendor_identity(host)
    verify = _run(
        ["/usr/bin/codesign", "--verify", "--strict", "--verbose=2", str(executable)],
        runner=runner,
    )
    del verify
    details = _run(
        ["/usr/bin/codesign", "-dv", "--verbose=4", str(executable)],
        runner=runner,
    )
    output = f"{details.stdout}\n{details.stderr}"
    authority = re.search(r"(?m)^Authority=(.+)$", output)
    team_identifier = re.search(r"(?m)^TeamIdentifier=([A-Z0-9]+)$", output)
    cdhash = re.search(r"(?m)^CDHash=([a-f0-9]{40,64})$", output)
    if (
        authority is None
        or team_identifier is None
        or cdhash is None
        or authority.group(1) != expected[0]
        or team_identifier.group(1) != expected[1]
    ):
        raise HostCliSignatureError("HOST_CLI_VENDOR_IDENTITY_MISMATCH")
    return {
        "path": str(executable),
        "authority": authority.group(1),
        "team_identifier": team_identifier.group(1),
        "cdhash": cdhash.group(1),
    }


def _verify_windows_executable(
    host: str,
    executable: Path,
    *,
    runner: CommandRunner,
) -> dict[str, str]:
    if executable.suffix.lower() != ".exe":
        raise HostCliSignatureError("HOST_CLI_EXECUTABLE_INVALID")
    powershell = shutil.which("powershell.exe")
    if powershell is None:
        raise HostCliSignatureError("HOST_CLI_SIGNATURE_CHECK_FAILED")
    script = Path(__file__).with_name("windows_host_cli_signature.ps1")
    if not script.is_file():
        raise HostCliSignatureError("HOST_CLI_SIGNATURE_CHECK_FAILED")
    result = _run([
        powershell, "-NoProfile", "-NonInteractive", "-File", str(script),
        "-Target", str(executable),
    ], runner=runner)
    try:
        record = json.loads(result.stdout)
    except (TypeError, json.JSONDecodeError) as exc:
        raise HostCliSignatureError("HOST_CLI_SIGNATURE_CHECK_FAILED") from exc
    if not isinstance(record, dict):
        raise HostCliSignatureError("HOST_CLI_SIGNATURE_CHECK_FAILED")
    if (
        record.get("status") != "Valid"
        or record.get("publisher") != expected_windows_publisher(host)
        or not isinstance(record.get("subject"), str)
        or not isinstance(record.get("thumbprint"), str)
        or re.fullmatch(r"[A-Fa-f0-9]{40}", record["thumbprint"]) is None
        or not isinstance(record.get("sha256"), str)
        or re.fullmatch(r"[A-Fa-f0-9]{64}", record["sha256"]) is None
    ):
        raise HostCliSignatureError("HOST_CLI_VENDOR_IDENTITY_MISMATCH")
    return {
        "path": str(executable),
        "publisher": record["publisher"],
        "subject": record["subject"],
        "thumbprint": record["thumbprint"].lower(),
        "sha256": record["sha256"].lower(),
    }


def inspect_host_cli_signature(
    host: str,
    host_cli_path: str,
    *,
    command_runner: CommandRunner | None = None,
) -> dict[str, object]:
    """验证宿主命令实际对应的原生程序由预期厂商签名。"""

    system = platform.system()
    if system not in {"Darwin", "Windows"}:
        raise HostCliSignatureError("HOST_CLI_SIGNATURE_PLATFORM_UNSUPPORTED")
    if host not in _SIGNERS:
        raise HostCliSignatureError("HOST_CLI_VENDOR_UNSUPPORTED")
    runner = command_runner or (
        lambda command: subprocess.run(
            command, capture_output=True, text=True, check=False, timeout=15,
        )
    )
    try:
        cli_path = Path(host_cli_path).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise HostCliSignatureError("HOST_CLI_EXECUTABLE_INVALID") from exc
    if not cli_path.is_file():
        raise HostCliSignatureError("HOST_CLI_EXECUTABLE_INVALID")
    if system == "Windows":
        executable = _resolve_native_executable(
            host, cli_path, system=system, runner=runner,
        )
        record = _verify_windows_executable(host, executable, runner=runner)
        return {
            "verification_status": "verified",
            "platform": "windows",
            "executables": [record],
        }
    executable = _resolve_native_executable(host, cli_path, runner=runner)
    record = _verify_executable(host, executable, runner=runner)
    return {
        "verification_status": "verified",
        "platform": "macos",
        "executables": [record],
    }
