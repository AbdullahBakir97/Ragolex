"""Repository glob patterns follow .gitignore's rules ("PATTERN FORMAT" in git's docs)."""

import pytest

from ragolex.domain.globs import PatternError, check, matches


@pytest.mark.parametrize(("pattern", "path", "expected"), [
    # No slash: a name at any depth, a file's or a folder's.
    ("*.py", "build.py", True),
    ("*.py", "tools/build.py", True),
    ("*.py", "tools/build.pyc", False),
    ("confidential", "confidential", True),
    ("confidential", "confidential/plan.md", True),
    ("confidential", "docs/confidential/plan.md", True),
    ("confidential", "confidential.md", False),
    ("secrets*", "secrets.md", True),
    ("secrets*", "secrets/keys.md", True),
    ("secrets*", "config/secrets-prod/keys.md", True),
    ("secrets*", "my-secrets/keys.md", False),
    # Only a trailing slash: a folder at any depth, and everything in it.
    ("private/", "private/a.md", True),
    ("private/", "docs/private/salaries.md", True),
    ("private/", "docs/private/2026/salaries.md", True),
    ("private/", "private", False),  # a file named private: folders only
    ("private/", "docs/private.md", False),
    # A slash at the start or in the middle: from the repository's root.
    ("/build", "build/out.txt", True),
    ("/build", "src/build/out.txt", False),
    ("docs/*.md", "docs/a.md", True),
    ("docs/*.md", "docs/sub/a.md", False),
    ("docs/*.md", "other/docs/a.md", False),
    ("docs/private/", "docs/private/a.md", True),
    ("docs/private/", "x/docs/private/a.md", False),
    # "*", "?" and "[...]" never cross a slash.
    ("docs/*", "docs/a.md", True),
    ("docs/*", "docs/sub/a.md", True),  # docs/sub is matched, so all of it
    ("data/c?.json", "data/c1.json", True),
    ("data/c?.json", "data/c10.json", False),
    ("data/c?.json", "data/c/.json", False),
    ("data/[ab].json", "data/a.json", True),
    ("data/[ab].json", "data/c.json", False),
    ("data/[!ab].json", "data/c.json", True),
    ("data/[!ab].json", "data/a.json", False),
    ("data/[a-c]1.json", "data/b1.json", True),
    ("data/[a-c]1.json", "data/d1.json", False),
    ("a[/]b", "a/b", False),
    ("a[b", "a[b", True),  # an open bracket is a plain character
    # "**/" at the start, "/**" at the end, "/**/" in the middle.
    ("**/private", "private/a.md", True),
    ("**/private", "docs/private/a.md", True),
    ("**/private", "docs/x/private/a.md", True),
    ("**/foo/bar", "foo/bar", True),
    ("**/foo/bar", "a/b/foo/bar", True),
    ("confidential/**", "confidential/keys/a.json", True),
    ("confidential/**", "confidential/a.json", True),
    ("confidential/**", "public/confidential/a.json", False),
    ("**/confidential/**", "public/confidential/a.json", True),
    ("a/**/b", "a/b", True),
    ("a/**/b", "a/x/b", True),
    ("a/**/b", "a/x/y/b", True),
    ("a/**/b", "a/xb", False),
    ("docs/**/*.md", "docs/a.md", True),
    ("docs/**/*.md", "docs/sub/deeper/a.md", True),
    ("**", "anything/at/all.md", True),
    # Other runs of stars are plain stars.
    ("docs/***.md", "docs/a.md", True),
    ("docs/***.md", "docs/sub/a.md", False),
    # Case does not matter; regex characters are plain; backslash escapes.
    ("data/*.json", "Data/Cards.JSON", True),
    ("a+b(c).md", "a+b(c).md", True),
    ("\\!important.md", "!important.md", True),
    ("\\#notes.md", "#notes.md", True),
    ("x.md   ", "x.md", True),  # trailing spaces are dropped
    ("x.md\\ ", "x.md ", True),  # unless a backslash keeps one
])
def test_a_pattern_matches_as_gitignore_would(pattern, path, expected):
    assert matches(path, [pattern]) is expected


@pytest.mark.parametrize(("pattern", "path"), [
    # The three leaks found in review, verbatim.
    ("confidential", "confidential/plan.md"),
    ("private/", "docs/private/salaries.md"),
    ("secrets*", "secrets/keys.md"),
])
def test_the_leaking_exclusions_now_exclude(pattern, path):
    assert matches(path, [pattern]) is True


@pytest.mark.parametrize(("patterns", "path", "expected"), [
    # The last pattern that matches decides.
    (["*.md", "!README.md"], "docs/README.md", False),
    (["*.md", "!README.md"], "docs/guide.md", True),
    (["!README.md", "*.md"], "README.md", True),
    # git's own way to keep one folder: take the folder back, then its files.
    (["docs/**", "!docs/public/", "!docs/public/**"], "docs/public/a.md", False),
    (["docs/**", "!docs/public/", "!docs/public/**"], "docs/public/sub/a.md", False),
    (["docs/**", "!docs/public/", "!docs/public/**"], "docs/a.md", True),
    (["docs/**", "!docs/public/**"], "docs/public/a.md", True),  # its folder stays matched
    # A file whose folder is matched cannot be taken back, as in git.
    (["confidential/", "!confidential/public.md"], "confidential/public.md", True),
    (["confidential/", "!*.md"], "confidential/public.md", True),
    (["*.json", "!keep.json", "keep.json"], "keep.json", True),
])
def test_negation_follows_gitignore(patterns, path, expected):
    assert matches(path, patterns) is expected


def test_no_patterns_match_nothing():
    assert matches("a.md", []) is False


@pytest.mark.parametrize("patterns", [
    ["*.md"],
    ["*.md", "!README.md"],
    ["docs/**", "!docs/public/", "!docs/public/**"],
    ["confidential/**", "!confidential/public.md"],
    ["\\#notes.md", "\\!x"],
])
def test_patterns_that_do_what_they_say_pass(patterns):
    check(patterns)


@pytest.mark.parametrize(("patterns", "message"), [
    (["#confidential"], "comment"),
    ([""], "matches nothing"),
    (["   "], "matches nothing"),
    (["!"], "matches nothing"),
    (["confidential/", "!confidential/public.md"], "cannot take a file back"),
    (["private", "!private/2026/a.md"], "cannot take a file back"),
    (["docs/sub", "!docs/sub/x/a.md"], "cannot take a file back"),
    (["docs/**", "!docs/public/**"], "cannot take a file back"),
])
def test_patterns_that_would_mislead_are_refused(patterns, message):
    with pytest.raises(PatternError, match=message):
        check(patterns)
