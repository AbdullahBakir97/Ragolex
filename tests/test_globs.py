import pytest

from ragolex.domain.globs import matches_any


@pytest.mark.parametrize(("path", "pattern", "matches"), [
    ("tools/build.py", "*.py", True),
    ("build.py", "*.py", True),
    ("tools/build.pyc", "*.py", False),
    ("docs/a.md", "docs/*.md", True),
    ("docs/sub/a.md", "docs/*.md", False),
    ("docs/sub/a.md", "docs/**/*.md", True),
    ("docs/a.md", "docs/**/*.md", True),
    ("confidential/keys/a.json", "confidential/**", True),
    ("confidential/a.json", "confidential/", True),
    ("public/confidential/a.json", "confidential/**", False),
    ("public/confidential/a.json", "**/confidential/**", True),
    ("Data/Cards.JSON", "data/*.json", True),
    ("data/c1.json", "data/c?.json", True),
    ("data/c10.json", "data/c?.json", False),
    ("/data/x.csv", "/data/*.csv", False),
    ("data/x.csv", "/data/*.csv", True),
    ("a+b(c).md", "a+b(c).md", True),
])
def test_patterns_match_like_gitignore(path, pattern, matches):
    assert matches_any(path, [pattern]) is matches


def test_no_patterns_match_nothing():
    assert matches_any("a.md", []) is False
