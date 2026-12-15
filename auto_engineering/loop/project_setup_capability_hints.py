"""Project Setup 的能力补齐提示策略。"""

from __future__ import annotations

from auto_engineering.project_profile.python_packaging import HATCHLING_SDIST_EXCLUDE_EXAMPLE


def build_project_setup_capability_hints(missing_capabilities: list[str]) -> list[str]:
    """按缺失能力生成有界且不放宽设计约束的 Setup 指引。"""
    hints = ["仅处理以下缺失能力：" + "、".join(missing_capabilities) + "。"]
    hints.extend([
        "先阅读设计文档与现有项目配置，严格遵守其中明确的测试运行器、依赖边界和联网/离线限制；"
        "不得为了通用门禁而改写这些约束。仅在设计允许时，才用 PEP 735"
        " `[dependency-groups] dev` 声明确实缺少的开发工具；设计指定标准库测试或零开发依赖时，"
        "不得强加 pytest/ruff/mypy，也不得把测试器换成 pytest。",
        "Python 项目必须提供可识别的 `pyproject.toml` `[project]` 元数据，即使不需要第三方依赖或包构建；"
        "标准库 unittest 的确切 argv 必须写入 `[tool.auto-engineering.commands]` 的 `test` 数组，"
        "并与设计中的测试命令一致。不得为此添加 dev dependency 或不需要的 build-system。",
        "Python 使用 src 布局且采用 Hatchling 时，必须显式声明 `[build-system]` 的"
        " `hatchling.build`，并在 `[tool.hatch.build.targets.wheel]` 设置与实际源码目录"
        "一致的 `packages`；配置后必须从项目根执行 `uv build` 验证，不能只让 `uv sync` 通过。",
        "Python 项目的 Ruff 源码路径由 `ruff check src tests` 命令参数提供；不要在 pyproject.toml "
        "写 `src_paths`、`[tool.ruff.lint] src` 或把路径数组误写到 `extend`，这些字段会让当前 Ruff "
        "在首个门禁前解析失败。最小配置只需保留 `[tool.pytest.ini_options]` 的测试根，Ruff "
        "不需要源码路径配置；若确需 Ruff 配置，仅使用当前版本支持的标量字段并先用项目环境验证。",
        "Python smoke 固定放在声明测试根的 `test_smoke.py`，只写 `assert True` 工具链自检，不得导入业务模块。",
        "当 Python 项目按设计使用 pytest 且 `tests/` 根不存在时，先创建 `tests/`；"
        "创建的 `tests/test_smoke.py` 必须含可发现的 `def test_setup_smoke():`，函数只执行 `assert True`，"
        "并用 `[tool.pytest.ini_options]` 的 `testpaths = [\"tests\"]` 明确该根。"
        "必须运行项目实际测试命令并确认至少发现、通过 1 项；仅有可直接运行的脚本、"
        "pytest 收集 0 项或退出码 5 均不算通过。",
        "项目打包只允许包含源码与必要项目元数据；必须将 .ae-state、_scratch、.venv、"
        "dist、build 等运行态或构建产物排除，避免把绝对路径 symlink 带入 sdist。",
        "Setup 命令失败时只在当前项目内就地修正配置或工具调用；不得删除 .ae-state、"
        ".venv、源码或测试根，不得重新初始化项目，不得在同一 Action 内无限重复失败命令。",
        "测试门禁必须是一次性非交互命令；Vitest 使用 `vitest run`，禁止默认 `vitest` 或"
        " `--watch`，Cypress 禁止 `cypress open`，Playwright 禁止 UI 模式；Node/Vite 的"
        "非业务 smoke 只能放在声明的测试根（默认 `tests/toolchain.smoke.test.ts`），"
        "不得创建 `src/smoke*`，不得使用 `--passWithNoTests` 绕过测试证明。",
    ])
    if "python_packaging" in missing_capabilities:
        hints.append(
            "缺少 Python 打包能力且使用 Hatchling sdist include 白名单时，"
            "sdist include 必须逐字使用已声明的源码根、项目声明的测试根和"
            " `pyproject.toml`；不要把源码根 `src` 缩窄为 `src/<包名>`。"
            "`[tool.hatch.build.targets.wheel].packages` 才填写实际包目录 `src/<包名>`；"
            "这两种路径用途不同。配置后须运行 `uv build` 验证。"
        )
    if "design_toolchain:node_typescript" in missing_capabilities:
        hints.append(
            "Node/TypeScript 安装依赖前，先核对 package.json、包管理器锁文件与设计中的框架主版本，"
            "确保插件和框架的 peer dependency 版本兼容；没有锁文件时也不得用 `latest` 造成不可重复解析。"
            "不得用 `--force` 或 `--legacy-peer-deps` 绕过冲突。遇到 ERESOLVE 时，只能在 Setup 允许范围内"
            "修正明确冲突的工具链版本后重试一次；若设计明确要求冲突版本，或不允许调整，提交具体冲突并等待，"
            "不得继续循环安装。在线安装无输出或超时，不等于应切换离线，也不构成网络访问授权；"
            "先遵守设计和用户的网络限制，获准联网时才做一次有界的包仓库连通性诊断。"
            "只有设计或用户明确要求离线且缓存已核实覆盖锁文件全部依赖，才可离线安装；"
            "`ENOTCACHED` 表示缓存不完整，应报告缺失依赖并等待，不得反复试装或声称门禁通过。"
        )
    if "source_roots" in missing_capabilities:
        hints.append(
            "源码根目录缺失时，先按设计文档和现有配置选择真实源码目录。若设计明确为 "
            "Vite/React/TypeScript 且没有声明其他布局，建立标准 `src/` 作为源码根；"
            "只补齐工程目录能力，不实现业务功能。不得把 `tests/`、`dist/`、"
            "`node_modules/` 当源码根；不得创建 `src/smoke*`。"
            "没有明确设计依据时，报告具体歧义并等待，不要猜框架或目录。"
        )
    if "node_dependency_versions_unpinned" in missing_capabilities:
        hints.append(
            "package.json 使用 latest/next 或通配符版本但没有锁文件：安装前先对照设计与框架的 "
            "peer dependency，选择兼容的依赖版本范围并生成对应包管理器锁文件；不得猜版本、"
            "不得用 --force 或 --legacy-peer-deps 绕过冲突。若设计/用户要求浮动版本或无法确定兼容版本，"
            "报告具体包和冲突并等待，不要开始安装。"
        )
    if "eslint_flat_config" in missing_capabilities:
        hints.append("为 ESLint 9 创建 flat config。")
    if "eslint_effective_config" in missing_capabilities:
        hints.append(
            "配置至少一条实际启用的规则，禁止用空配置绕过 lint；可使用最小 flat config："
            '`export default [{ rules: {"no-warning-comments": "warn" } }];`。'
        )
    if "jsdom_dependency" in missing_capabilities:
        hints.append("补齐测试环境的直接 jsdom 开发依赖。")
    if "python_packaging" in missing_capabilities:
        hints.append(
            "检测到 Python regular package 但包装契约未通过：补齐 PEP 517 的"
            " `[build-system]`，Hatchling 示例为 `requires = [\"hatchling\"]` 与 "
            '`build-backend = "hatchling.build"`；前者是安装包名，后者是模块路径，'
            "不得把 `hatchling.build` 写入 requires。若是 Hatchling src layout，"
            "显式设置 `[tool.hatch.build.targets.wheel].packages`，"
            "路径必须真实存在并位于项目根内。Hatchling 配置表必须以 `[tool.hatch...]` 开头；"
            "`[tool.hatchling...]` 不会配置 Hatchling。src 布局示例为 `packages = [\"src/<package>\"]`，"
            "其中 `<package>` 必须替换成真实包目录。完成后必须执行 `uv build`，通过后再提交 project_setup_completed。"
        )
        hints.append(
            "Hatchling 源码包优先使用精确 `include` 白名单，只列实际源码根、"
            "声明的测试根和 `pyproject.toml`，不得写通配符、项目根 `.`、越界路径、"
            "运行态目录或 symlink；若源码根和测试根分别为 `src/`、`tests/`，配置示例为 "
            '`include = ["src/", "tests/", "pyproject.toml"]`，不得只列单个源文件。'
            "采用此示例时，还须在 `[tool.pytest.ini_options]` 中声明 "
            '`testpaths = ["tests"]`，否则 `tests/` 不算已声明的测试根。'
            "也可使用经检查完整的 sdist 排除项："
            f"`{HATCHLING_SDIST_EXCLUDE_EXAMPLE}`。配置后必须真实执行 `uv build`。"
        )
    if any(item.startswith("setup_gate:") for item in missing_capabilities):
        hints.extend([
            "先建立项目自己的工具环境，不得使用插件 .ae-state/.ae-runtime。先按设计文档和现有配置"
            "区分必须执行的门禁与缺少的工具；通用门禁名称本身不授权改写项目依赖策略。",
            "Python 项目在 `[tool.auto-engineering.commands]` 声明显式命令时，只使用"
            " `install`、`lint`、`type_check`、`test`、`build`、`browser_e2e` 这些支持的键；"
            "`typecheck`、`type` 都不是支持的命令键。若设计允许 mypy 且 `src/`、`tests/`"
            " 均含 Python 文件，可写 `type_check = [\"uv\", \"run\", \"mypy\", \"src\", \"tests\"]`；"
            "仅填写实际存在且含 Python 文件的目标，先原样执行命令验证。",
            "Python 类型检查目标不能只有空目录或文本占位文件；文本占位文件不会让 mypy 发现 Python 源码。"
            "若设计允许 Setup 最小入口，在源码根放至少一个带 AE_SETUP_SMOKE 标记的 `.py` 文件，"
            "仅作工具链自检，不导入或实现业务模块；否则使用已有 Python 文件或在缺少合法目标时"
            "按 Setup 失败合同报告，不能靠调整为永远通过的命令绕过门禁。",
            "Python 项目若不存在 .venv/bin/python，执行 env -u UV_PROJECT_ENVIRONMENT "
            "-u VIRTUAL_ENV uv venv .venv。只有设计允许新增开发依赖且对应门禁确实缺少工具时，"
            "才将该工具加入 PEP 735 的 [dependency-groups] dev = [...]；若测试根由 pytest 使用，"
            "再声明 [tool.pytest.ini_options]；不得使用 [project.optional-dependencies] 冒充 dev group。"
            "仅在获准的开发依赖确有变更时执行 env -u UV_PROJECT_ENVIRONMENT -u VIRTUAL_ENV "
            "uv sync --dev --project .。若设计明确要求 pytest，且实际门禁错误为 `No module named pytest`，"
            "应核对项目环境后将 `pytest` 加入 `[dependency-groups]` 的 dev 组"
            "（例如 `dev = [\"pytest\"]`），执行 `uv sync --dev --project .` 后重跑原测试命令；"
            "不得仅创建 smoke 文件后宣称测试工具已就绪。若设计使用标准库测试或明确要求零开发依赖，"
            "不得把 pytest 强加给标准库测试或零开发依赖设计。",
            "业务测试尚不存在是正常的阶段边界，不是 Setup 死锁；不得在 Setup 创建设计要求的业务测试。"
            "对于 pytest -q 这类发现式命令，只创建允许的非业务 smoke 测试，并原样运行设计命令，"
            "以至少发现并通过一项确认工具链可用；后续业务测试由 Developer 按 TDD 添加。"
            "若设计命令明确指定尚不存在的业务测试文件，不得改写命令或用 smoke 冒充其验收，"
            "应返回具体阻断信息。",
            "按设计指定的命令和项目环境实际复验门禁。设计要求标准库测试或零开发依赖时，使用对应"
            "标准库/现有工具，不得为了建立通用工具链而新增依赖；若设计必需的门禁工具无法在不违约"
            "时执行，以 PROJECT_SETUP_TOOLCHAIN_FAILED 和具体缺失命令提交失败 Result，等待用户决策，"
            "不得降低设计标准或自作主张联网。",
            "Setup Gate 失败时只修正项目声明或工具环境后重跑；不得执行 `rm -rf .venv`、"
            "删除项目状态或重新初始化项目来掩盖失败。",
            "连续失败达到 Core 阈值后会进入 resource_wait；此时停止重复搭建，"
            "修复现有项目后按当前 Action 恢复。",
        ])
    return hints
