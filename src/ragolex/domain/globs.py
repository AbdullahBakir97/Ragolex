"""Glob patterns for paths in a repository, as .gitignore writes them.

- A pattern without a slash matches a file's name in any folder: ``*.py``.
- A pattern with a slash matches the path from the repository's root:
  ``docs/*.md`` the Markdown files right in ``docs``, ``docs/**/*.md`` those
  in ``docs`` and every folder under it, ``confidential/**`` (or
  ``confidential/``) everything under ``confidential``.
- ``*`` matches within a name, ``**`` any number of folders, ``?`` one
  character. Matching ignores case.
"""

import re
from collections.abc import Iterable
from functools import lru_cache

MAX_PATTERNS = 50
MAX_PATTERN_LENGTH = 200


def matches_any(path: str, patterns: Iterable[str]) -> bool:
    """Whether the repository path matches any of the patterns."""
    return any(_compiled(pattern).fullmatch(path) for pattern in patterns)


@lru_cache(maxsize=1024)
def _compiled(pattern: str) -> re.Pattern[str]:
    pattern = pattern.strip().lstrip("/")
    if pattern.endswith("/"):
        pattern += "**"
    if "/" not in pattern:
        pattern = "**/" + pattern
    parts: list[str] = []
    index = 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            parts.append("(?:.*/)?")
            index += 3
        elif pattern.startswith("**", index):
            parts.append(".*")
            index += 2
        elif pattern[index] == "*":
            parts.append("[^/]*")
            index += 1
        elif pattern[index] == "?":
            parts.append("[^/]")
            index += 1
        else:
            parts.append(re.escape(pattern[index]))
            index += 1
    return re.compile("".join(parts), re.IGNORECASE)
