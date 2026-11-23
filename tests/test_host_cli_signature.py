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
