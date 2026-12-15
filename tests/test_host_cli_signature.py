"""macOS 宿主 CLI 原生文件签名核验。"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from scripts import host_cli_signature


def _codesign_runner(
    *,
    authority: str,
    team_identifier: str,
    verify_exit_code: int = 0,
):
    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        if "--verify" in argv:
            return subprocess.CompletedProcess(argv, verify_exit_code, "", "")
        detail = (
            f"Authority={authority}\n"
            "Authority=Developer ID Certification Authority\n"
            "Authority=Apple Root CA\n"
            f"TeamIdentifier={team_identifier}\n"
            "CDHash=" + "a" * 40 + "\n"
        )
        return subprocess.CompletedProcess(argv, 0, "", detail)

    return run


def _codex_npm_layout(root: Path) -> Path:
    package_root = root / "node_modules/@openai/codex"
    (package_root / "bin").mkdir(parents=True)
    (package_root / "package.json").write_text(json.dumps({
        "name": "@openai/codex",
        "version": "0.145.0",
        "optionalDependencies": {
            "@openai/codex-darwin-arm64": "npm:@openai/codex@0.145.0-darwin-arm64",
        },
    }), encoding="utf-8")
    entrypoint = package_root / "bin/codex.js"
    entrypoint.write_text("#!/usr/bin/env node\n", encoding="utf-8")
    native = (
        package_root / "node_modules/@openai/codex-darwin-arm64/vendor/"
        "aarch64-apple-darwin/bin/codex"
    )
    native.parent.mkdir(parents=True)
    native.write_bytes(b"fixture Mach-O")
    (native.parents[3] / "package.json").write_text(json.dumps({
        "name": "@openai/codex",
        "version": "0.145.0-darwin-arm64",
    }), encoding="utf-8")
    return entrypoint


def test_codex_wrapper_verifies_the_inner_vendor_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(host_cli_signature.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(host_cli_signature.platform, "machine", lambda: "arm64")
    entrypoint = _codex_npm_layout(tmp_path)
    native = (
        entrypoint.parent.parent
        / "node_modules/@openai/codex-darwin-arm64/vendor/"
        "aarch64-apple-darwin/bin/codex"
    )
    manifest = native.parents[3] / "package.json"
    monkeypatch.setattr(
        host_cli_signature.shutil, "which", lambda _name: "/fixture/node",
    )
    codesign = _codesign_runner(
        authority="Developer ID Application: OpenAI OpCo, LLC (2DC432GLL2)",
        team_identifier="2DC432GLL2",
    )

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        if argv[0] == "/fixture/node":
            return subprocess.CompletedProcess(
                argv,
                0,
                json.dumps({"binary": str(native), "platformManifest": str(manifest)}),
                "",
            )
        return codesign(argv)

    evidence = host_cli_signature.inspect_host_cli_signature(
        "codex",
        str(entrypoint),
        command_runner=runner,
    )

    assert evidence["verification_status"] == "verified"
    assert evidence["executables"] == [{
        "path": str(
            native
        ),
        "authority": "Developer ID Application: OpenAI OpCo, LLC (2DC432GLL2)",
        "team_identifier": "2DC432GLL2",
        "cdhash": "a" * 40,
    }]


@pytest.mark.parametrize(
    ("host", "authority", "team_identifier"),
    [
        (
            "codex",
            "Developer ID Application: OpenAI OpCo, LLC (2DC432GLL2)",
            "WRONGTEAM1",
        ),
        (
            "claude-code",
            "Developer ID Application: Anthropic PBC (Q6L2SF6YDW)",
            "WRONGTEAM1",
        ),
    ],
)
def test_host_signature_rejects_unexpected_team_identifier(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    host: str,
    authority: str,
    team_identifier: str,
) -> None:
    monkeypatch.setattr(host_cli_signature.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(host_cli_signature.platform, "machine", lambda: "arm64")
    native = tmp_path / "cli"
    native.write_bytes(b"fixture Mach-O")
    with pytest.raises(host_cli_signature.HostCliSignatureError):
        host_cli_signature.inspect_host_cli_signature(
            host,
            str(native),
            command_runner=_codesign_runner(
                authority=authority,
                team_identifier=team_identifier,
            ),
        )


def test_host_signature_rejects_invalid_apple_signature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(host_cli_signature.platform, "system", lambda: "Darwin")
    native = tmp_path / "claude"
    native.write_bytes(b"fixture Mach-O")

    with pytest.raises(host_cli_signature.HostCliSignatureError):
        host_cli_signature.inspect_host_cli_signature(
            "claude-code",
            str(native),
            command_runner=_codesign_runner(
                authority="Developer ID Application: Anthropic PBC (Q6L2SF6YDW)",
                team_identifier="Q6L2SF6YDW",
                verify_exit_code=1,
            ),
        )


@pytest.mark.parametrize("status,subject,should_pass", [
    ("Valid", "CN=OpenAI OpCo, LLC, O=OpenAI OpCo, LLC, C=US", True),
    ("HashMismatch", "CN=OpenAI OpCo, LLC, O=OpenAI OpCo, LLC, C=US", False),
    ("Valid", "CN=Other Vendor, O=Other Vendor, C=US", False),
])
def test_windows_native_signature_checks_trust_and_publisher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    status: str, subject: str, should_pass: bool,
) -> None:
    monkeypatch.setattr(host_cli_signature.platform, "system", lambda: "Windows")
    monkeypatch.setattr(host_cli_signature.shutil, "which", lambda name: (
        "C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
        if name == "powershell.exe" else None
    ))
    native = tmp_path / "codex.exe"
    native.write_bytes(b"fixture exe")

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        assert argv[0].endswith("powershell.exe")
        assert argv[-1] == str(native)
        return subprocess.CompletedProcess(argv, 0, json.dumps({
            "status": status,
            "subject": subject,
            "publisher": (
                "Other Vendor" if "Other Vendor" in subject else "OpenAI OpCo, LLC"
            ),
            "thumbprint": "A" * 40,
            "sha256": "b" * 64,
        }), "")

    if should_pass:
        evidence = host_cli_signature.inspect_host_cli_signature(
            "codex", str(native), command_runner=runner,
        )
        assert evidence["platform"] == "windows"
        assert evidence["executables"][0]["subject"] == subject
    else:
        with pytest.raises(host_cli_signature.HostCliSignatureError):
            host_cli_signature.inspect_host_cli_signature(
                "codex", str(native), command_runner=runner,
            )


def test_windows_unbound_script_entrypoint_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(host_cli_signature.platform, "system", lambda: "Windows")
    wrapper = tmp_path / "codex.js"
    wrapper.write_text("// fixture", encoding="utf-8")
    with pytest.raises(host_cli_signature.HostCliSignatureError) as error:
        host_cli_signature.inspect_host_cli_signature("codex", str(wrapper))
    assert str(error.value) == "HOST_CLI_PACKAGE_INVALID"


def test_windows_cmd_shim_is_not_treated_as_signed_executable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(host_cli_signature.platform, "system", lambda: "Windows")
    wrapper = tmp_path / "codex.cmd"
    wrapper.write_text("@echo off", encoding="utf-8")
    with pytest.raises(host_cli_signature.HostCliSignatureError) as error:
        host_cli_signature.inspect_host_cli_signature("codex", str(wrapper))
    assert str(error.value) == "HOST_CLI_EXECUTABLE_INVALID"


def test_windows_codex_js_resolves_and_verifies_signed_native_executable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(host_cli_signature.platform, "system", lambda: "Windows")
    monkeypatch.setattr(host_cli_signature.shutil, "which", lambda name: {
        "node": "C:/node.exe",
        "powershell.exe": "C:/powershell.exe",
    }.get(name))
    package = tmp_path / "node_modules/@openai/codex"
    (package / "bin").mkdir(parents=True)
    (package / "package.json").write_text(json.dumps({
        "name": "@openai/codex", "version": "0.145.0",
    }), encoding="utf-8")
    entry = package / "bin/codex.js"
    entry.write_text("// fixture", encoding="utf-8")
    native = (
        package / "node_modules/@openai/codex-win32-x64/vendor/"
        "x86_64-pc-windows-msvc/bin/codex.exe"
    )
    native.parent.mkdir(parents=True)
    native.write_bytes(b"fixture exe")
    manifest = native.parents[3] / "package.json"
    manifest.write_text(json.dumps({
        "name": "@openai/codex", "version": "0.145.0-win32-x64",
    }), encoding="utf-8")

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        if argv[0] == "C:/node.exe":
            return subprocess.CompletedProcess(argv, 0, json.dumps({
                "binary": str(native), "platformManifest": str(manifest),
            }), "")
        assert argv[-1] == str(native)
        return subprocess.CompletedProcess(argv, 0, json.dumps({
            "status": "Valid", "publisher": "OpenAI OpCo, LLC",
            "subject": "CN=OpenAI OpCo, LLC", "thumbprint": "A" * 40,
            "sha256": "b" * 64,
        }), "")

    evidence = host_cli_signature.inspect_host_cli_signature(
        "codex", str(entry), command_runner=runner,
    )
    assert evidence["executables"][0]["path"] == str(native)
