from __future__ import annotations

import sys

from tests.subprocess_env import build_test_subprocess_env


def test_subprocess_environment_excludes_unlisted_parent_variables(
    monkeypatch,
) -> None:
    monkeypatch.setenv("PATH", "/test/bin")
    monkeypatch.setenv("AE_TEST_UNRELATED_SECRET", "synthetic-secret")

    environment = build_test_subprocess_env()

    assert environment["PATH"] == "/test/bin"
    assert "AE_TEST_UNRELATED_SECRET" not in environment


def test_runtime_uses_prepared_python_and_cache_without_downloads(monkeypatch, tmp_path):
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("UV_PYTHON", "3.13")
    monkeypatch.setenv("UV_OFFLINE", "0")
    monkeypatch.setenv("UV_PYTHON_DOWNLOADS", "automatic")

    for environment in (build_test_subprocess_env(), build_test_subprocess_env({"LANG": "C"})):
        assert environment["UV_PYTHON"] == sys.executable
        assert environment["UV_CACHE_DIR"] == str(tmp_path)
        assert environment["UV_OFFLINE"] == "1"
        assert environment["UV_PYTHON_DOWNLOADS"] == "never"
