"""Python 包装前置契约回归。"""

from pathlib import Path

import pytest

from auto_engineering.project_profile import python_packaging
from auto_engineering.project_profile.python_packaging import (
    python_build_command,
    python_packaging_gaps,
)


def test_src_package_without_build_backend_is_setup_gap(tmp_path: Path) -> None:
    package = tmp_path / "src" / "voice_app"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")

    gaps = python_packaging_gaps(
        tmp_path,
        {"project": {"name": "voice-app"}},
        ("src",),
    )

    assert gaps == ("python_packaging",)
    assert python_build_command(("src",), gaps) == (
        "uv", "run", "python", "-m", "compileall", "-q", "src",
    )


def test_planned_package_without_marker_requires_packaging_configuration(
    tmp_path: Path,
) -> None:
    (tmp_path / "src").mkdir()
    assert python_packaging_gaps(
        tmp_path,
        {"project": {"name": "demo"}},
        ("src",),
        planned_file_targets=("src/demo/__init__.py",),
    ) == ("python_packaging",)
    assert python_packaging_gaps(
        tmp_path,
        {"project": {"name": "demo"}},
        ("src",),
        planned_file_targets=("../outside/__init__.py",),
    ) == ()


def test_planned_package_does_not_accept_absolute_hatch_wheel_path(
    tmp_path: Path,
) -> None:
    (tmp_path / "src").mkdir()
    pyproject = {
        "build-system": {
            "requires": ["hatchling"],
            "build-backend": "hatchling.build",
        },
        "tool": {"hatch": {"build": {"targets": {
            "wheel": {"packages": [str(tmp_path / "src" / "demo")]},
            "sdist": {"exclude": [
                "/.ae-state", "/.ae-runtime", "/.venv", "/dist",
                "/build", "/_scratch", "/**/__pycache__",
            ]},
        }}}},
    }
    assert python_packaging_gaps(
        tmp_path,
        pyproject,
        ("src",),
        planned_file_targets=("src/demo/__init__.py",),
    ) == ("python_packaging",)


def test_packaging_probe_prunes_runtime_state_when_root_is_project_root(
    tmp_path: Path,
) -> None:
    state_package = tmp_path / ".ae-state" / "historical"
    state_package.mkdir(parents=True)
    (state_package / "__init__.py").write_text("", encoding="utf-8")

    assert python_packaging_gaps(
        tmp_path,
        {"project": {"name": "state-only"}},
        (".",),
    ) == ()


def test_hatchling_src_package_requires_existing_explicit_wheel_mapping(
    tmp_path: Path,
) -> None:
    package = tmp_path / "src" / "voice_app"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    pyproject = {
        "project": {"name": "voice-app"},
        "build-system": {
            "requires": ["hatchling"],
            "build-backend": "hatchling.build",
        },
        "tool": {
            "hatch": {
                "build": {
                    "targets": {"wheel": {"packages": ["src/missing"]}},
                },
            },
        },
    }

    assert python_packaging_gaps(tmp_path, pyproject, ("src",)) == (
        "python_packaging",
    )


def test_hatchling_mapping_to_non_package_directory_is_a_gap(tmp_path: Path) -> None:
    (tmp_path / "src" / "voice_app").mkdir(parents=True)
    (tmp_path / "src" / "voice_app" / "__init__.py").write_text(
        "",
        encoding="utf-8",
    )
    (tmp_path / "src" / "wrong").mkdir()
    pyproject = {
        "build-system": {"build-backend": "hatchling.build"},
        "tool": {
            "hatch": {
                "build": {
                    "targets": {"wheel": {"packages": ["src/wrong"]}},
                },
            },
        },
    }

    assert python_packaging_gaps(tmp_path, pyproject, ("src",)) == (
        "python_packaging",
    )


def test_build_backend_without_declared_build_requirement_is_a_gap(
    tmp_path: Path,
) -> None:
    package = tmp_path / "src" / "voice_app"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    pyproject = {
        "build-system": {"build-backend": "setuptools.build_meta"},
    }

    assert python_packaging_gaps(tmp_path, pyproject, ("src",)) == (
        "python_packaging",
    )


def test_hatchling_package_without_runtime_sdist_excludes_is_a_gap(
    tmp_path: Path,
) -> None:
    package = tmp_path / "src" / "voice_app"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    pyproject = {
        "build-system": {
            "requires": ["hatchling"],
            "build-backend": "hatchling.build",
        },
        "tool": {
            "hatch": {
                "build": {
                    "targets": {
                        "wheel": {"packages": ["src/voice_app"]},
                        "sdist": {"exclude": ["/.venv"]},
                    },
                },
            },
        },
    }

    assert python_packaging_gaps(tmp_path, pyproject, ("src",)) == (
        "python_packaging",
    )


def test_packaging_diagnostics_name_each_invalid_hatchling_setting(
    tmp_path: Path,
) -> None:
    package = tmp_path / "src" / "canary_math"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    pyproject = {
        "build-system": {
            "requires": ["hatchling"],
            "build-backend": "hatchling.build",
        },
        "tool": {
            "hatchling": {"exclude": ["**/.ae-state"]},
        },
    }

    diagnostics = getattr(python_packaging, "python_packaging_gap_diagnostics", None)
    details = diagnostics(
        tmp_path,
        pyproject,
        ("src",),
    ) if callable(diagnostics) else ()

    assert details == (
        "Hatchling sdist 必须使用完整运行态排除项，或仅列源码根、测试根和 "
        "pyproject.toml 的安全 include 白名单。",
        "Hatchling src 布局必须在 [tool.hatch.build.targets.wheel].packages 指向真实包目录。",
    )


def test_hatchling_build_backend_requires_distribution_not_module_name(
    tmp_path: Path,
) -> None:
    package = tmp_path / "src" / "canary_math"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    pyproject = {
        "build-system": {
            "requires": ["hatchling.build"],
            "build-backend": "hatchling.build",
        },
        "tool": {"hatch": {"build": {"targets": {
            "wheel": {"packages": ["src/canary_math"]},
            "sdist": {"exclude": [
                "/.ae-state", "/.ae-runtime", "/.venv", "/dist",
                "/build", "/_scratch", "/**/__pycache__",
            ]},
        }}}},
    }

    diagnostics = python_packaging.python_packaging_gap_diagnostics(
        tmp_path,
        pyproject,
        ("src",),
    )

    assert diagnostics == (
        "[build-system].requires 必须包含 Hatchling 安装包；"
        "`hatchling.build` 是构建后端模块路径，不是安装包名。",
    )
    assert python_packaging_gaps(tmp_path, pyproject, ("src",)) == (
        "python_packaging",
    )


def test_hatchling_root_package_also_requires_runtime_sdist_excludes(
    tmp_path: Path,
) -> None:
    package = tmp_path / "voice_app"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    pyproject = {
        "build-system": {
            "requires": ["hatchling"],
            "build-backend": "hatchling.build",
        },
    }

    assert python_packaging_gaps(tmp_path, pyproject, ("voice_app",)) == (
        "python_packaging",
    )


def test_valid_hatchling_src_package_uses_real_build_gate(tmp_path: Path) -> None:
    package = tmp_path / "src" / "voice_app"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    pyproject = {
        "project": {"name": "voice-app"},
        "build-system": {
            "requires": ["hatchling"],
            "build-backend": "hatchling.build",
        },
        "tool": {
            "hatch": {
                "build": {
                    "targets": {
                        "wheel": {"packages": ["src/voice_app"]},
                        "sdist": {"exclude": [
                            "/.ae-state", "/.ae-runtime", "/.venv", "/dist",
                            "/build", "/_scratch", "/**/__pycache__",
                        ]},
                    },
                },
            },
        },
    }

    assert python_packaging_gaps(tmp_path, pyproject, ("src",)) == ()
    assert python_build_command(("src",), (), packaged_source=True) == ("uv", "build")


def test_hatchling_sdist_explicit_include_allowlist_is_safe_without_excludes(
    tmp_path: Path,
) -> None:
    package = tmp_path / "src" / "canary_math"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    cache = tmp_path / "tests" / "__pycache__"
    cache.mkdir()
    (cache / "test_smoke.pyc").write_bytes(b"cache")
    pyproject = {
        "project": {"name": "canary-math"},
        "build-system": {
            "requires": ["hatchling"],
            "build-backend": "hatchling.build",
        },
        "tool": {
            "pytest": {"ini_options": {"testpaths": ["tests"]}},
            "hatch": {"build": {"targets": {
                "wheel": {"packages": ["src/canary_math"]},
                "sdist": {"include": ["src/", "tests/", "pyproject.toml"]},
            }}},
        },
    }

    assert python_packaging_gaps(tmp_path, pyproject, ("src",)) == ()
    assert python_build_command(("src",), (), packaged_source=True) == ("uv", "build")


def test_hatchling_global_include_allowlist_applies_to_sdist(tmp_path: Path) -> None:
    package = tmp_path / "src" / "canary_math"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    pyproject = {
        "project": {"name": "canary-math"},
        "build-system": {
            "requires": ["hatchling"],
            "build-backend": "hatchling.build",
        },
        "tool": {
            "pytest": {"ini_options": {"testpaths": ["tests"]}},
            "hatch": {"build": {
                "include": ["src/", "tests/", "pyproject.toml"],
                "targets": {
                    "wheel": {"packages": ["src/canary_math"]},
                },
            }},
        },
    }

    assert python_packaging_gaps(tmp_path, pyproject, ("src",)) == ()


def test_hatchling_global_runtime_excludes_apply_to_sdist(tmp_path: Path) -> None:
    package = tmp_path / "src" / "canary_math"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    pyproject = {
        "build-system": {
            "requires": ["hatchling"],
            "build-backend": "hatchling.build",
        },
        "tool": {"hatch": {"build": {
            "exclude": [
                "/.ae-state", "/.ae-runtime", "/.venv", "/dist",
                "/build", "/_scratch", "/**/__pycache__",
            ],
            "targets": {"wheel": {"packages": ["src/canary_math"]}},
        }}},
    }

    assert python_packaging_gaps(tmp_path, pyproject, ("src",)) == ()


def test_hatchling_target_include_overrides_global_allowlist(tmp_path: Path) -> None:
    package = tmp_path / "src" / "canary_math"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    pyproject = {
        "build-system": {
            "requires": ["hatchling"],
            "build-backend": "hatchling.build",
        },
        "tool": {
            "pytest": {"ini_options": {"testpaths": ["tests"]}},
            "hatch": {"build": {
                "include": ["src/", "tests/", "pyproject.toml"],
                "targets": {
                    "wheel": {"packages": ["src/canary_math"]},
                    "sdist": {"include": ["src/", "pyproject.toml", "dist"]},
                },
            }},
        },
    }

    assert python_packaging_gaps(tmp_path, pyproject, ("src",)) == (
        "python_packaging",
    )


def test_hatchling_allowlist_ignores_generated_egg_info_metadata(
    tmp_path: Path,
) -> None:
    package = tmp_path / "src" / "canary_math"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    metadata = tmp_path / "src" / "canary_math.egg-info"
    metadata.mkdir()
    (metadata / "PKG-INFO").write_text("Metadata-Version: 2.1\n", encoding="utf-8")
    pyproject = {
        "build-system": {
            "requires": ["hatchling"],
            "build-backend": "hatchling.build",
        },
        "tool": {
            "pytest": {"ini_options": {"testpaths": ["tests"]}},
            "hatch": {"build": {"targets": {
                "wheel": {"packages": ["src/canary_math"]},
                "sdist": {"include": ["src/", "tests/", "pyproject.toml"]},
            }}},
        },
    }

    assert python_packaging_gaps(tmp_path, pyproject, ("src",)) == ()


def test_hatchling_allowlist_rejects_symlinked_metadata_directory(
    tmp_path: Path,
) -> None:
    package = tmp_path / "src" / "canary_math"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    outside = tmp_path.parent / f"{tmp_path.name}-metadata"
    outside.mkdir()
    try:
        (tmp_path / "src" / "canary_math.egg-info").symlink_to(
            outside, target_is_directory=True
        )
    except OSError:
        pytest.skip("当前文件系统不支持创建 symlink")
    pyproject = {
        "build-system": {
            "requires": ["hatchling"],
            "build-backend": "hatchling.build",
        },
        "tool": {
            "pytest": {"ini_options": {"testpaths": ["tests"]}},
            "hatch": {"build": {"targets": {
                "wheel": {"packages": ["src/canary_math"]},
                "sdist": {"include": ["src/", "tests/", "pyproject.toml"]},
            }}},
        },
    }

    assert python_packaging_gaps(tmp_path, pyproject, ("src",)) == (
        "python_packaging",
    )


@pytest.mark.parametrize(
    "include",
    [
        ["**/*"],
        ["."],
        ["src/", "../outside/"],
        ["src/", ".ae-state/"],
    ],
)
def test_hatchling_sdist_unsafe_include_is_not_a_safe_allowlist(
    tmp_path: Path,
    include: list[str],
) -> None:
    package = tmp_path / "src" / "canary_math"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    pyproject = {
        "project": {"name": "canary-math"},
        "build-system": {
            "requires": ["hatchling"],
            "build-backend": "hatchling.build",
        },
        "tool": {"hatch": {"build": {"targets": {
            "wheel": {"packages": ["src/canary_math"]},
            "sdist": {"include": include},
        }}}},
    }

    assert python_packaging_gaps(tmp_path, pyproject, ("src",)) == (
        "python_packaging",
    )


def test_script_only_python_project_keeps_compileall_gate(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "main.py").write_text("print('ok')\n", encoding="utf-8")

    assert python_packaging_gaps(
        tmp_path,
        {"project": {"name": "script-project"}},
        ("src",),
    ) == ()
    assert python_build_command(("src",), ()) == (
        "uv", "run", "python", "-m", "compileall", "-q", "src",
    )


def test_packaging_preflight_does_not_follow_source_symlink_outside_project(
    tmp_path: Path,
) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    (outside / "voice_app").mkdir()
    (outside / "voice_app" / "__init__.py").write_text("", encoding="utf-8")
    try:
        (tmp_path / "src").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("当前文件系统不支持创建 symlink")

    assert python_packaging_gaps(
        tmp_path,
        {"project": {"name": "voice-app"}},
        ("src",),
    ) == ()


def test_packaging_preflight_returns_setup_gap_for_looped_source_root(
    tmp_path: Path,
) -> None:
    first = tmp_path / "source-a"
    second = tmp_path / "source-b"
    first.symlink_to(second, target_is_directory=True)
    second.symlink_to(first, target_is_directory=True)

    assert python_packaging_gaps(
        tmp_path,
        {"project": {"name": "looped-source"}},
        ("source-a",),
    ) == ("python_packaging",)


def test_packaging_preflight_returns_setup_gap_for_looped_planned_target(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "src"
    source_root.mkdir()
    first = source_root / "cycle-a"
    second = source_root / "cycle-b"
    first.symlink_to(second, target_is_directory=True)
    second.symlink_to(first, target_is_directory=True)
    pyproject = {
        "project": {"name": "looped-target"},
        "build-system": {
            "requires": ["hatchling"],
            "build-backend": "hatchling.build",
        },
        "tool": {"hatch": {"build": {"targets": {
            "wheel": {"packages": ["src/cycle-a/package"]},
            "sdist": {"exclude": [
                "/.ae-state", "/.ae-runtime", "/.venv", "/dist",
                "/build", "/_scratch", "/**/__pycache__",
            ]},
        }}}},
    }

    assert python_packaging_gaps(
        tmp_path,
        pyproject,
        ("src",),
        planned_file_targets=("src/cycle-a/package/__init__.py",),
    ) == ("python_packaging",)
