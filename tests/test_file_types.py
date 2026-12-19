"""Data and scripts: their content types, and that they must be text."""

import pytest

from ragolex.domain.file_types import content_mismatch, content_type_for, is_text_type


@pytest.mark.parametrize(("name", "declared", "expected"), [
    ("cards.json", "text/plain", "application/json"),
    ("cards.csv", None, "text/csv"),
    ("game.yaml", "application/octet-stream", "application/yaml"),
    ("game.yml", "text/yaml", "application/yaml"),
    ("game.toml", None, "application/toml"),
    ("deploy.ps1", "application/octet-stream", "text/x-powershell"),
    ("run.sh", "application/x-sh", "text/x-shellscript"),
])
def test_the_extension_decides_the_type_of_data_and_scripts(name, declared, expected):
    assert content_type_for(name, declared) == expected


def test_data_types_must_be_text():
    assert is_text_type("application/json") and is_text_type("text/csv")
    assert not is_text_type("application/pdf")
    assert content_mismatch("application/json", b'{"a": 1}') is None
    assert content_mismatch("application/yaml", b"\x00\x01\x02\x03" * 10) == \
        "it is binary, not text"
