"""Glob patterns for paths in a repository, matched by .gitignore's rules.

The rules are git's own ("PATTERN FORMAT" in git-scm.com/docs/gitignore):

- A pattern with no slash, or only a trailing one, matches a name at any
  depth: ``*.py``, ``confidential``, ``private/``.
- A pattern with a slash at the start or in the middle matches the path
  from the repository's root: ``docs/*.md``, ``/build``.
- A trailing slash matches folders only: ``private/``.
- A pattern that matches a folder matches everything under it:
  ``confidential``, ``confidential/``, ``secrets*`` and ``**/private`` all
  cover the folders' files.
- ``*``, ``?`` and ``[...]`` never match a ``/``. ``**/`` at the start
  matches in every folder, ``/**`` at the end everything inside, and
  ``/**/`` in the middle zero or more folders.
- ``!`` before a pattern takes back what an earlier pattern matched; the
  last pattern that matches decides. As in git, a file whose folder is
  matched cannot be taken back: ``!confidential/public.md`` after
  ``confidential/`` changes nothing, and is refused (see ``check``).
- ``\\`` makes the next character plain, e.g. ``\\!important.md``.

Matching ignores case.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache

MAX_PATTERNS = 50
MAX_PATTERN_LENGTH = 200


class PatternError(ValueError):
    """A pattern that would not do what it says."""


@dataclass(frozen=True)
class _Rule:
    regex: re.Pattern[str]
    negated: bool
    # Matched against the whole path, or else against the last name only.
    anchored: bool
    folders_only: bool

    def matches(self, path: str, is_folder: bool) -> bool:
        if self.folders_only and not is_folder:
            return False
        subject = path if self.anchored else path.rsplit("/", 1)[-1]
        return self.regex.fullmatch(subject) is not None


def matches(path: str, patterns: Sequence[str]) -> bool:
    """Whether the patterns match the repository file ``path``, as git would ignore it.

    Each folder above the file is looked at first, from the root down: a
    folder the patterns match matches everything in it. Then the file
    itself; the last pattern that matches it decides.
    """
    if not patterns:
        return False
    rules = [_compiled(pattern) for pattern in patterns]
    names = path.strip("/").split("/")
    for depth in range(1, len(names)):
        if _decide("/".join(names[:depth]), True, rules):
            return True
    return _decide("/".join(names), False, rules)


def check(patterns: Sequence[str]) -> None:
    """Raises PatternError for a pattern that matches nothing or does not do what it says.

    A pattern that is empty, a comment (``#...``) or a lone ``!`` matches
    nothing. A ``!`` pattern for a path under a folder an earlier pattern
    already matches cannot take it back, as in git, so it is refused rather
    than ignored.
    """
    for index, pattern in enumerate(patterns):
        body = _body(pattern)
        if pattern.startswith("#"):
            raise PatternError(f"{pattern!r} is a comment in .gitignore and matches nothing; "
                               "write \\# for a name that starts with #")
        if not body or body == "!":
            raise PatternError(f"{pattern!r} matches nothing")
        if not body.startswith("!"):
            continue
        target = body[1:].rstrip("/").lstrip("/")
        names = target.split("/")
        for depth in range(1, len(names)):
            folder = "/".join(names[:depth])
            if any(c in folder for c in "*?[\\") or folder == "**":
                break
            if _decide(folder, True, [_compiled(p) for p in patterns[:index]]):
                raise PatternError(
                    f"{pattern!r} cannot take a file back: its folder {folder!r} is already "
                    "matched by an earlier pattern, and git never looks inside a matched "
                    "folder. Match the folder's files instead, e.g. "
                    f"{folder + '/**'!r}, then take some back")


def _decide(path: str, is_folder: bool, rules: list[_Rule]) -> bool:
    matched = False
    for rule in rules:
        if rule.negated == matched and rule.matches(path, is_folder):
            matched = not rule.negated
    return matched


def _body(pattern: str) -> str:
    """The pattern without its trailing spaces, unless a backslash keeps one."""
    body = pattern
    while body.endswith(" ") and not body.endswith("\\ "):
        body = body[:-1]
    return body


@lru_cache(maxsize=1024)
def _compiled(pattern: str) -> _Rule:
    body = _body(pattern)
    negated = body.startswith("!")
    if negated:
        body = body[1:]
    folders_only = body.endswith("/") and not body.endswith("\\/")
    if folders_only:
        body = body.rstrip("/")
    anchored = "/" in body
    body = body.lstrip("/")
    return _Rule(re.compile(_translate(body), re.IGNORECASE | re.DOTALL), negated, anchored,
                 folders_only)


def _translate(pattern: str) -> str:
    """The regular expression for a pattern's wildcards, as git reads them."""
    parts: list[str] = []
    index, length = 0, len(pattern)
    while index < length:
        char = pattern[index]
        at_start = index == 0 or pattern[index - 1] == "/"
        if char == "*" and pattern.startswith("**", index) and at_start and (
                index + 2 == length or pattern[index + 2] == "/"):
            if index + 2 == length:
                # "/**" at the end, or "**" alone: everything, at any depth.
                parts.append(".*")
                index += 2
            else:
                # "**/" at the start, or "/**/" in the middle: any folders, or none.
                parts.append("(?:[^/]*/)*")
                index += 3
        elif char == "*":
            # Other runs of stars are plain stars, within one name.
            while index < length and pattern[index] == "*":
                index += 1
            parts.append("[^/]*")
        elif char == "?":
            parts.append("[^/]")
            index += 1
        elif char == "[":
            end, bracket = _bracket(pattern, index)
            parts.append(bracket)
            index = end
        elif char == "\\" and index + 1 < length:
            parts.append(re.escape(pattern[index + 1]))
            index += 2
        else:
            parts.append(re.escape(char))
            index += 1
    return "".join(parts)


def _bracket(pattern: str, start: int) -> tuple[int, str]:
    """A ``[...]`` set from ``start``: where it ends, and its expression; a plain ``[`` if open."""
    index = start + 1
    negated = index < len(pattern) and pattern[index] in "!^"
    if negated:
        index += 1
    members: list[str] = []
    # A "]" first in the set is one of its characters.
    if index < len(pattern) and pattern[index] == "]":
        members.append("\\]")
        index += 1
    while index < len(pattern) and pattern[index] != "]":
        char = pattern[index]
        if char == "\\" and index + 1 < len(pattern):
            members.append(re.escape(pattern[index + 1]))
            index += 2
            continue
        if char == "-" and members and index + 1 < len(pattern) and pattern[index + 1] != "]":
            members.append("-")
        elif char != "/":
            members.append(re.escape(char))
        index += 1
    if index >= len(pattern) or not members:
        return start + 1, re.escape("[")
    return index + 1, "(?!/)[" + ("^" if negated else "") + "".join(members) + "]"
