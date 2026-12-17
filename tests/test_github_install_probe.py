from pathlib import Path

import pytest

from scripts.github_install_probe import clean_env, failure_kind, new_workspace, verify_paths


def test_diagnostics_only_emit_fixed_categories() -> None:
    assert failure_kind(b"Failed to download private/path: timed out") == "network_timeout"
    assert failure_kind(b"Failed to download private/path") == "download_failed"
    assert failure_kind(b"private/path") == "unknown"


def test_only_network_settings_survive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("PYTHONPATH", "VIRTUAL_ENV", "UV_PROJECT", "AE_HOST_PLATFORM", "PLUGIN_ROOT", "GIT_DIR"):
        monkeypatch.setenv(key, "/dev-checkout")
    env = clean_env(tmp_path)
    assert "/dev-checkout" not in env.values()
    assert env["HOME"] == str(tmp_path)
    assert env["UV_CACHE_DIR"] == str(tmp_path / "uv-cache")


def test_reject_workspace_alias_to_checkout(tmp_path: Path) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(checkout, target_is_directory=True)
    with pytest.raises(ValueError, match="开发目录"):
        new_workspace(alias, checkout)


@pytest.mark.parametrize("field", ["module", "prefix", "dependency", "search"])
def test_reject_development_imports(tmp_path: Path, field: str) -> None:
    plugin, runtime = tmp_path / "plugin", tmp_path / "runtime"
    paths = {
        "module": str(plugin / "auto_engineering/__init__.py"),
        "prefix": str(runtime),
        "dependency": str(runtime / "lib/site-packages/pydantic/__init__.py"),
        "search": str(runtime / "lib/site-packages"),
    }
    verify_paths(paths, plugin, runtime)
    paths[field] = str(tmp_path / "development/site-packages")
    with pytest.raises(ValueError):
        verify_paths(paths, plugin, runtime)
