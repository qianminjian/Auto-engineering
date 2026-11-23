"""Node 依赖版本的本地确定性检查。"""

from __future__ import annotations

from collections.abc import Collection, Mapping

_NODE_LOCKFILES = frozenset({
    "npm-shrinkwrap.json",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
})
_FLOATING_VERSION_SPECS = frozenset({"latest", "next", "*", "x"})
_DEPENDENCY_SECTIONS = (
    "dependencies",
    "devDependencies",
    "optionalDependencies",
    "peerDependencies",
)


def node_setup_capabilities(
    package: Mapping[object, object],
    entry_names: Collection[str],
) -> tuple[str, ...]:
    """Report Node setup gaps caused by floating tags without a lockfile."""
    if _NODE_LOCKFILES.intersection(entry_names):
        return ()

    for section in _DEPENDENCY_SECTIONS:
        dependencies = package.get(section)
        if not isinstance(dependencies, Mapping):
            continue
        if any(
            isinstance(version, str)
            and version.strip().casefold() in _FLOATING_VERSION_SPECS
            for version in dependencies.values()
        ):
            return ("node_dependency_versions_unpinned",)
    return ()
