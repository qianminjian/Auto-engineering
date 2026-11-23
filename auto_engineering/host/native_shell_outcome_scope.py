"""从组合 Shell 命令中排除可证明只读的结果目录查看。"""

from __future__ import annotations

from collections.abc import Sequence

_SEPARATORS = {"&&", "||", ";", "|", "&"}


def _plain_listing(tokens: Sequence[str]) -> bool:
    return bool(tokens) and tokens[0] == "ls" and all(
        not any(char in token for char in "<>$`\n")
        for token in tokens[1:]
    )


def mutation_scope_tokens(tokens: Sequence[str]) -> list[str]:
    """只跳过独立、无重定向/展开的 ls 段；其余路径仍严格校验。"""

    selected: list[str] = []
    segment: list[str] = []
    for token in tokens:
        if token in _SEPARATORS:
            if not _plain_listing(segment):
                selected.extend(segment)
            selected.append(token)
            segment = []
        else:
            segment.append(token)
    if not _plain_listing(segment):
        selected.extend(segment)
    return selected
