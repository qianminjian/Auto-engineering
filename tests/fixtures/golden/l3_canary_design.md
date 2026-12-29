# Deterministic Counter Canary

## A1 Core

### A1.1 Counter function

- Package builds use Hatchling with `[build-system].requires` naming the `hatchling` distribution
  (for example, `requires = ["hatchling>=1.27,<2"]`) and
  `build-backend = "hatchling.build"`. The requirement is an installable distribution name;
  the backend is a Python module path. Do not put `hatchling.build` in `requires`, because it is
  not the distribution name. Legacy or implicit backend discovery is outside this design.
- The source distribution must exclude `.ae-state`, `.ae-runtime`, `_scratch`, `.venv`, `dist`, `build`, and every
  `__pycache__` directory; Core state and transient workspace artifacts are not product source.
  Prefer a Hatchling `include` whitelist containing only `src/`, `tests/`, and `pyproject.toml`; do not use globs.
- Use these exact target-specific Hatchling settings in `pyproject.toml`; do not move `packages`
  to the shared `[tool.hatch.build]` table or replace the sdist `include` allowlist with `only-include`:

  ```toml
  [tool.hatch.build.targets.wheel]
  packages = ["src/canary_math"]

  [tool.hatch.build.targets.sdist]
  include = ["src/", "tests/", "pyproject.toml"]
  exclude = [".ae-state", ".ae-runtime", "_scratch", ".venv", "dist", "build", "__pycache__"]
  ```

- After building, inspect the final source archive in `dist/` without extracting it.
  Reject any forbidden directory above, including nested runtime test files.

- Use a standard regular-package src layout: create an empty `src/canary_math/__init__.py`.
- The only public import path required by this design is
  `from canary_math.counter import next_value`; do not re-export `next_value` from the package root.
- Implement `next_value(current: int, step: int = 1) -> int` in `src/canary_math/counter.py`.
- Return exactly `current + step`; zero and negative `current` values have no special branch.
- Accept only exact built-in `int` values for both arguments (`type(value) is int`). Reject `bool`,
  `IntEnum`, custom `int` subclasses, float, string, and every other value with `TypeError`.
- Validate both argument types before checking `step`; TypeError message text is not contractual.
- `step <= 0` must raise `ValueError("step must be positive")`.
- The function must have no I/O, network access, or mutable global state.

#### Verification

- `tests/test_counter.py` must cover the default step success path, custom step, zero and negative
  `current`, invalid values for both arguments, and zero/negative `step`.
- Tests must assert the exact ValueError message and must not assert TypeError message text.
- Run exactly these acceptance commands from the project root; their default configuration in
  `pyproject.toml` is contractual and no stricter flags are implied:
  - test: `uv run pytest -q`
  - lint: `uv run ruff check src tests`
  - type check: `uv run mypy src tests`
  - build: `uv build`
  All four commands must pass.
