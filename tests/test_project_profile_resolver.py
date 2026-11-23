"""T360-T361 Provider SPI、Resolver 与有限本地探测。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from auto_engineering.project_profile import (
    LegacyInitProvider,
    ProjectProfileError,
    ProjectProfileErrorCode,
)
from auto_engineering.project_profile.config_provider import AeConfigProvider
from auto_engineering.project_profile.providers import LocalProbeProvider, ProfileContribution
from auto_engineering.project_profile.resolver import ProjectProfileResolver, ResolutionStatus


class _StaticProvider:
    def __init__(self, name: str, priority: int, contribution: ProfileContribution) -> None:
        self.name = name
        self.priority = priority
        self._contribution = contribution

    def inspect(self, project_root: Path) -> ProfileContribution:
        return self._contribution


def _contribution(
    *,
    provider: str,
    priority: int,
    language: str = "typescript",
    source_root: str = "src",
) -> ProfileContribution:
    return ProfileContribution(
        provider=provider,
        priority=priority,
        project_type="web_application",
        languages=(language,),
        package_manager="npm" if language == "typescript" else None,
        source_roots=(source_root,),
        test_roots=("tests",),
        design_roots=("design",),
        commands={"test": ("npm", "run", "test")},
        evidence=(),
    ).with_synthetic_evidence()


def test_resolver_prefers_higher_authority_and_preserves_evidence(tmp_path: Path) -> None:
    explicit = _StaticProvider("ae_config", 300, _contribution(provider="ae_config", priority=300))
    local = _StaticProvider(
        "local_probe",
        200,
        _contribution(provider="local_probe", priority=200, language="javascript"),
    )

    result = ProjectProfileResolver((local, explicit)).resolve(tmp_path)

    assert result.status is ResolutionStatus.RESOLVED
    assert result.profile is not None
    assert result.profile.languages == ("typescript",)
    assert result.profile.resolution.providers == ("ae_config", "local_probe")
    assert {item.source for item in result.profile.evidence} == {
        ".ae-state/provider-ae_config",
        ".ae-state/provider-local_probe",
    }


def test_resolver_rejects_same_priority_conflict(tmp_path: Path) -> None:
    first = _StaticProvider("first", 200, _contribution(provider="first", priority=200))
    second = _StaticProvider(
        "second",
        200,
        _contribution(provider="second", priority=200, language="python"),
    )

    with pytest.raises(ProjectProfileError) as exc_info:
        ProjectProfileResolver((first, second)).resolve(tmp_path)

    assert exc_info.value.code is ProjectProfileErrorCode.PROJECT_PROFILE_CONFLICT
    assert "languages" in str(exc_info.value)


def test_resolver_returns_setup_required_for_empty_project(tmp_path: Path) -> None:
    result = ProjectProfileResolver((LocalProbeProvider(),)).resolve(tmp_path)

    assert result.status is ResolutionStatus.SETUP_REQUIRED
    assert result.profile is None
    assert result.missing_capabilities == (
        "primary_language",
        "source_roots",
        "test_command",
    )


def test_python_profile_preserves_explicit_standard_library_test_command(
    tmp_path: Path,
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    command = [
        ".venv/bin/python", "-m", "unittest", "discover", "-s", "tests", "-v",
    ]
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='stdlib-demo'\nversion='0.1.0'\n"
        "requires-python='>=3.11'\ndependencies=[]\n"
        "[tool.auto-engineering.commands]\n"
        f"test={json.dumps(command)}\n",
        encoding="utf-8",
    )

    result = ProjectProfileResolver((LocalProbeProvider(),)).resolve(tmp_path)

    assert result.status is ResolutionStatus.RESOLVED
    assert result.profile is not None
    assert result.profile.commands["test"] == tuple(command)


def test_python_profile_rejects_non_array_command_declarations(
    tmp_path: Path,
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='stdlib-demo'\nversion='0.1.0'\n"
        "[tool.auto-engineering.commands]\ntest='python -m unittest'\n",
        encoding="utf-8",
    )

    with pytest.raises(ProjectProfileError) as exc_info:
        LocalProbeProvider().inspect(tmp_path)

    assert exc_info.value.code is ProjectProfileErrorCode.PROJECT_COMMAND_UNVERIFIED


def test_python_profile_does_not_type_check_an_empty_source_root(
    tmp_path: Path,
) -> None:
    (tmp_path / "src").mkdir()
    tests_root = tmp_path / "tests"
    tests_root.mkdir()
    (tests_root / "test_smoke.py").write_text(
        "def test_smoke() -> None:\n    assert True\n",
        encoding="utf-8",
    )
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'fresh-project'\nversion = '0.1.0'\n"
        "[dependency-groups]\ndev = ['mypy']\n",
        encoding="utf-8",
    )

    contribution = LocalProbeProvider().inspect(tmp_path)

    assert contribution.source_roots == ("src",)
    assert contribution.commands["type_check"] == (
        "uv", "run", "mypy", "tests",
    )


def test_python_probe_prunes_runtime_state_when_source_root_is_project_root(
    tmp_path: Path,
) -> None:
    state_package = tmp_path / ".ae-state" / "historical"
    state_package.mkdir(parents=True)
    (state_package / "__init__.py").write_text("", encoding="utf-8")

    assert LocalProbeProvider._contains_python_files(tmp_path, ".") is False


def test_legacy_manifest_without_current_roots_requires_setup(tmp_path: Path) -> None:
    state_dir = tmp_path / ".ae-state"
    state_dir.mkdir()
    manifest_path = state_dir / "init-manifest.json"
    manifest_path.write_text(json.dumps({
        "schema_version": "1.0",
        "project_type": "app-service",
        "language": "python",
        "structure": {"source_root": "src/", "test_root": "tests/"},
        "conventions": {
            "linter": "ruff check .",
            "type_checker": "mypy src",
            "test_runner": "pytest -q",
        },
    }))
    before = manifest_path.stat().st_mtime_ns

    result = ProjectProfileResolver((LegacyInitProvider(),)).resolve(tmp_path)

    assert result.status is ResolutionStatus.SETUP_REQUIRED
    assert result.profile is None
    assert "source_roots" in result.missing_capabilities
    assert manifest_path.stat().st_mtime_ns == before


def test_invalid_legacy_manifest_has_stable_error(tmp_path: Path) -> None:
    state_dir = tmp_path / ".ae-state"
    state_dir.mkdir()
    (state_dir / "init-manifest.json").write_text("{broken")

    with pytest.raises(ProjectProfileError) as exc_info:
        LegacyInitProvider().inspect(tmp_path)

    assert exc_info.value.code is ProjectProfileErrorCode.LEGACY_PROFILE_INVALID


def test_local_probe_reads_node_entry_files_and_declared_scripts(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "design").mkdir()
    (tmp_path / "tsconfig.json").write_text("{}", encoding="utf-8")
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")
    (tmp_path / "package.json").write_text(
        json.dumps(
            {
                "name": "demo",
                "scripts": {
                    "lint": "eslint .",
                    "typecheck": "tsc --noEmit",
                    "test": "vitest run",
                    "build": "vite build",
                },
            }
        ),
        encoding="utf-8",
    )

    result = ProjectProfileResolver((LocalProbeProvider(),)).resolve(tmp_path)

    assert result.status is ResolutionStatus.RESOLVED
    assert result.profile is not None
    assert result.profile.languages == ("typescript",)
    assert result.profile.package_manager == "npm"
    assert result.profile.commands == {
        "build": ("npm", "run", "build"),
        "lint": ("npm", "run", "lint"),
        "test": ("npm", "run", "test"),
        "type_check": ("npm", "run", "typecheck"),
    }
    assert {item.source for item in result.profile.evidence} == {
        "package-lock.json",
        "package.json",
        "tsconfig.json",
    }


@pytest.mark.parametrize(
    ("version", "lockfile", "expected_missing"),
    [
        ("latest", None, True),
        ("next", None, True),
        ("*", None, True),
        ("^4.7.0", None, False),
        ("latest", "package-lock.json", False),
        ("latest", "pnpm-lock.yaml", False),
        ("latest", "yarn.lock", False),
    ],
)
def test_unlocked_floating_node_dependency_requires_setup(
    tmp_path: Path,
    version: str,
    lockfile: str | None,
    expected_missing: bool,
) -> None:
    """Without a lockfile, Node dist-tags and wildcards are not reproducible."""
    (tmp_path / "package.json").write_text(
        json.dumps({"dependencies": {"@vitejs/plugin-react": version}}),
        encoding="utf-8",
    )
    if lockfile is not None:
        (tmp_path / lockfile).write_text("lockfileVersion: 1\n", encoding="utf-8")

    contribution = LocalProbeProvider().inspect(tmp_path)

    assert (
        "node_dependency_versions_unpinned" in contribution.missing_capabilities
    ) is expected_missing


def test_local_probe_keeps_node_commands_when_python_metadata_is_also_present(
    tmp_path: Path,
) -> None:
    """混合工程不能让 Python compileall 覆盖 Node 的业务门禁命令。"""

    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "tsconfig.json").write_text("{}", encoding="utf-8")
    (tmp_path / "package.json").write_text(
        json.dumps({
            "scripts": {
                "test": "vitest run",
                "lint": "eslint .",
                "typecheck": "tsc --noEmit",
                "build": "vite build",
            },
        }),
        encoding="utf-8",
    )
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "mixed-project"\nversion = "0.1.0"\n'
        '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
        encoding="utf-8",
    )

    result = ProjectProfileResolver((LocalProbeProvider(),)).resolve(tmp_path)

    assert result.status is ResolutionStatus.RESOLVED
    assert result.profile is not None
    assert result.profile.commands["build"] == ("npm", "run", "build")
    assert result.profile.commands["test"] == ("npm", "run", "test")
    assert result.profile.commands["lint"] == ("npm", "run", "lint")
    assert result.profile.commands["type_check"] == (
        "npm", "run", "typecheck",
    )


def test_local_probe_accepts_canonical_type_check_script_name(tmp_path: Path) -> None:
    """Setup Action 使用的 canonical type_check 名称必须被 Node 探测器识别。"""
    (tmp_path / "src").mkdir()
    (tmp_path / "test").mkdir()
    (tmp_path / "package.json").write_text(
        json.dumps({
            "scripts": {
                "test": "node --test",
                "lint": "node --check test/smoke.test.js",
                "type_check": "node --check test/smoke.test.js",
                "build": "node --version",
            },
        }),
        encoding="utf-8",
    )

    result = ProjectProfileResolver((LocalProbeProvider(),)).resolve(tmp_path)

    assert result.status is ResolutionStatus.RESOLVED
    assert result.profile is not None
    assert result.profile.commands["type_check"] == (
        "npm", "run", "type_check",
    )


def test_local_probe_derives_pytest_command_from_pyproject_contract(
    tmp_path: Path,
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = \"sample\"\nversion = \"0.1.0\"\n"
        "[tool.pytest.ini_options]\ntestpaths = [\"tests\"]\n",
        encoding="utf-8",
    )

    contribution = LocalProbeProvider().inspect(tmp_path)

    assert contribution.source_roots == ("src",)
    assert contribution.commands["test"] == (
        "uv", "run", "python", "-m", "pytest",
    )


def test_missing_test_command_requires_setup_before_business_workers(
    tmp_path: Path,
) -> None:
    """有源码但没有可验证测试入口时，不能直接发出 Developer Action。"""

    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "sample"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )

    result = ProjectProfileResolver((LocalProbeProvider(),)).resolve(tmp_path)

    assert result.status is ResolutionStatus.SETUP_REQUIRED
    assert result.profile is None
    assert result.missing_capabilities == ("test_command",)


def test_binding_design_toolchain_must_match_project_profile(tmp_path: Path) -> None:
    """设计声明 Vite/React/TS 时，不得用 Python 假能力进入业务阶段。"""

    (tmp_path / "design.md").write_text(
        """# Voice Clone

## 当前版本架构

### VoiceClonePage

- V1 是 Vite、React、TypeScript 实现的纯前端 SPA。
""",
        encoding="utf-8",
    )
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "wrong-toolchain"\nversion = "0.1.0"\n'
        '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()

    result = ProjectProfileResolver((LocalProbeProvider(),)).resolve(
        tmp_path,
        design_doc_path="design.md",
    )

    assert result.status is ResolutionStatus.SETUP_REQUIRED
    assert "design_toolchain:node_typescript" in result.missing_capabilities


def test_local_probe_derives_configured_python_quality_commands(
    tmp_path: Path,
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'sample'\nversion = '0.1.0'\n"
        "[tool.pytest.ini_options]\ntestpaths = ['tests']\n"
        "[tool.ruff]\ntarget-version = 'py311'\n"
        "[tool.mypy]\nfiles = ['src']\n",
        encoding="utf-8",
    )

    contribution = LocalProbeProvider().inspect(tmp_path)

    assert contribution.commands == {
        "build": ("uv", "run", "python", "-m", "compileall", "-q", "src"),
        "lint": ("uv", "run", "ruff", "check", "src", "tests"),
        "test": ("uv", "run", "python", "-m", "pytest"),
        "type_check": ("uv", "run", "mypy"),
    }


def test_local_probe_blocks_packaged_python_project_until_build_contract_exists(
    tmp_path: Path,
) -> None:
    package = tmp_path / "src" / "voice_app"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'voice-app'\nversion = '0.1.0'\n"
        "[tool.pytest.ini_options]\ntestpaths = ['tests']\n",
        encoding="utf-8",
    )

    result = ProjectProfileResolver((LocalProbeProvider(),)).resolve(tmp_path)

    assert result.status is ResolutionStatus.SETUP_REQUIRED
    assert result.profile is None
    assert result.missing_capabilities == ("python_packaging",)


def test_local_probe_promotes_verified_python_package_to_uv_build(
    tmp_path: Path,
) -> None:
    package = tmp_path / "src" / "voice_app"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "pyproject.toml").write_text(
        "[build-system]\nrequires = ['hatchling']\n"
        "build-backend = 'hatchling.build'\n"
        "[project]\nname = 'voice-app'\nversion = '0.1.0'\n"
        "[tool.hatch.build.targets.wheel]\npackages = ['src/voice_app']\n"
        "[tool.hatch.build.targets.sdist]\n"
        "exclude = ['/.ae-state', '/.ae-runtime', '/.venv', '/dist', '/build', '/_scratch', '/**/__pycache__']\n"
        "[tool.pytest.ini_options]\ntestpaths = ['tests']\n",
        encoding="utf-8",
    )

    result = ProjectProfileResolver((LocalProbeProvider(),)).resolve(tmp_path)

    assert result.status is ResolutionStatus.RESOLVED
    assert result.profile is not None
    assert result.profile.commands["build"] == ("uv", "build")


def test_local_probe_derives_python_quality_commands_from_dev_group(
    tmp_path: Path,
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "module.py").write_text(
        "VALUE = 1\n",
        encoding="utf-8",
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'sample'\nversion = '0.1.0'\n"
        "[dependency-groups]\n"
        "dev = ['pytest>=8', 'ruff>=0.4', 'mypy>=1.10']\n"
        "[tool.pytest.ini_options]\ntestpaths = ['tests']\n",
        encoding="utf-8",
    )

    contribution = LocalProbeProvider().inspect(tmp_path)

    assert contribution.commands["lint"] == (
        "uv", "run", "ruff", "check", "src", "tests",
    )
    assert contribution.commands["type_check"] == (
        "uv", "run", "mypy", "src",
    )


def test_local_probe_accepts_standard_python_root_layout_package(
    tmp_path: Path,
) -> None:
    package = tmp_path / "slugify"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'slugify-product'\nversion = '0.1.0'\n"
        "[tool.pytest.ini_options]\ntestpaths = ['tests']\n"
        "[tool.ruff]\nline-length = 88\n"
        "[tool.mypy]\nstrict = true\n",
        encoding="utf-8",
    )

    contribution = LocalProbeProvider().inspect(tmp_path)

    assert contribution.source_roots == ("slugify",)
    assert contribution.commands["build"] == (
        "uv", "run", "python", "-m", "compileall", "-q", "slugify",
    )
    assert contribution.commands["lint"] == (
        "uv", "run", "ruff", "check", "slugify", "tests",
    )
    assert contribution.commands["type_check"] == (
        "uv", "run", "mypy", "slugify",
    )


def test_node_toolchain_gaps_require_setup_before_developer(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "package.json").write_text(json.dumps({
        "scripts": {"lint": "eslint .", "test": "vitest run"},
        "devDependencies": {"eslint": "^9.1.0", "vitest": "^2.0.0"},
    }))
    (tmp_path / "vitest.config.ts").write_text(
        "export default { test: { environment: 'jsdom' } }"
    )

    result = ProjectProfileResolver((LocalProbeProvider(),)).resolve(tmp_path)

    assert result.status is ResolutionStatus.SETUP_REQUIRED
    assert set(result.missing_capabilities) == {
        "eslint_flat_config",
        "jsdom_dependency",
    }


def test_latest_eslint_requires_flat_config(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "package.json").write_text(json.dumps({
        "scripts": {"lint": "eslint .", "test": "vitest run"},
        "devDependencies": {"eslint": "latest", "vitest": "latest"},
    }))

    result = ProjectProfileResolver((LocalProbeProvider(),)).resolve(tmp_path)

    assert result.status is ResolutionStatus.SETUP_REQUIRED
    assert "eslint_flat_config" in result.missing_capabilities


def test_noop_eslint_flat_config_is_not_a_verified_capability(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "package.json").write_text(json.dumps({
        "scripts": {"lint": "eslint .", "test": "vitest run"},
        "devDependencies": {"eslint": "latest", "vitest": "latest"},
    }))
    (tmp_path / "eslint.config.js").write_text("export default [{}];\n")

    result = ProjectProfileResolver((LocalProbeProvider(),)).resolve(tmp_path)

    assert result.status is ResolutionStatus.SETUP_REQUIRED
    assert "eslint_effective_config" in result.missing_capabilities


def test_local_probe_derives_pnpm_type_check_from_local_typescript(tmp_path: Path) -> None:
    """无 typecheck script 时，只从本地 TypeScript 依赖推导 pnpm 原生命令。"""
    (tmp_path / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n")
    (tmp_path / "tsconfig.json").write_text("{}")
    (tmp_path / "package.json").write_text(
        json.dumps({"devDependencies": {"typescript": "^5.8.0"}, "scripts": {}}),
        encoding="utf-8",
    )

    contribution = LocalProbeProvider().inspect(tmp_path)

    assert contribution.commands["type_check"] == (
        "pnpm", "exec", "tsc", "--noEmit",
    )


def test_local_probe_does_not_guess_tsc_without_local_dependency(tmp_path: Path) -> None:
    """只有 tsconfig 不足以证明全局或本地 tsc 可执行。"""
    (tmp_path / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n")
    (tmp_path / "tsconfig.json").write_text("{}")
    (tmp_path / "package.json").write_text(
        json.dumps({"scripts": {}}), encoding="utf-8"
    )

    contribution = LocalProbeProvider().inspect(tmp_path)

    assert "type_check" not in contribution.commands


@pytest.mark.parametrize(
    ("entry", "content", "source_root", "language"),
    [
        ("pyproject.toml", '[project]\nname = "demo-app"\n', "demo_app", "python"),
        ("go.mod", "module example.com/demo\n\ngo 1.24\n", "cmd", "go"),
        ("Cargo.toml", '[package]\nname = "demo"\nversion = "0.1.0"\n', "src", "rust"),
    ],
)
def test_local_probe_supports_bounded_language_entries(
    tmp_path: Path,
    entry: str,
    content: str,
    source_root: str,
    language: str,
) -> None:
    (tmp_path / source_root).mkdir()
    (tmp_path / entry).write_text(content, encoding="utf-8")

    contribution = LocalProbeProvider().inspect(tmp_path)

    assert contribution.languages == (language,)
    assert contribution.source_roots == (source_root,)
    assert tuple(item.source for item in contribution.evidence) == (entry,)


def test_local_probe_rejects_oversized_entry_file(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_bytes(b"x" * (LocalProbeProvider.MAX_ENTRY_BYTES + 1))

    with pytest.raises(ProjectProfileError) as exc_info:
        LocalProbeProvider().inspect(tmp_path)

    assert exc_info.value.code is ProjectProfileErrorCode.PROJECT_PROFILE_INVALID


def test_ae_config_provider_reads_explicit_project_capabilities(tmp_path: Path) -> None:
    (tmp_path / "frontend").mkdir()
    (tmp_path / "package.json").write_text(
        '{"scripts": {"test": "vitest run"}}',
        encoding="utf-8",
    )
    (tmp_path / "ae.toml").write_text(
        """
[project]
type = "web_application"
languages = ["typescript"]
package_manager = "pnpm"
source_roots = ["frontend"]
test_roots = []
design_roots = ["design"]

[project.commands]
test = ["pnpm", "run", "test"]
""".strip(),
        encoding="utf-8",
    )

    contribution = AeConfigProvider().inspect(tmp_path)

    assert contribution.languages == ("typescript",)
    assert contribution.source_roots == ("frontend",)
    assert contribution.commands == {"test": ("pnpm", "run", "test")}
    assert contribution.evidence[0].source == "ae.toml"


def test_ae_config_rejects_missing_declared_package_script(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "package.json").write_text('{"scripts": {}}', encoding="utf-8")
    (tmp_path / "ae.toml").write_text(
        """
[project]
type = "web_application"
languages = ["typescript"]
source_roots = ["src"]

[project.commands]
test = ["npm", "run", "test"]
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ProjectProfileError) as exc_info:
        AeConfigProvider().inspect(tmp_path)

    assert exc_info.value.code is ProjectProfileErrorCode.PROJECT_PROFILE_CONFLICT
