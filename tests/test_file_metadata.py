"""File metadata: what it may hold, and what a Markdown file's front matter gives."""

import pytest

from ragolex.domain.file_metadata import MetadataError, clean_metadata, front_matter


def test_plain_values_are_kept_and_json_text_is_read():
    value = {"id": "U544", "kind": "decision", "rank": 3, "score": 0.5, "active": True,
             "superseded_by": None}

    assert clean_metadata(value) == value
    assert clean_metadata('{"id": "O-128"}') == {"id": "O-128"}


@pytest.mark.parametrize(("value", "message"), [
    ("[1, 2]", "JSON object"),
    ("not json", "JSON object"),
    ({"1st": "x"}, "must start with a letter"),
    ({"a b": "x"}, "must start with a letter"),
    ({"section": "x"}, "set by Ragolex itself"),
    ({"row_key": "x"}, "set by Ragolex itself"),
    ({"list": [1]}, "text, a number"),
    ({"nested": {"a": 1}}, "text, a number"),
    ({"long": "x" * 1001}, "longer than 1000"),
    ({f"k{n}": n for n in range(33)}, "at most 32 keys"),
    ({f"k{n}": "x" * 900 for n in range(10)}, "larger than 8192 bytes"),
    ({"nan": float("nan")}, "not a number"),
])
def test_what_is_not_flat_plain_metadata_is_refused(value, message):
    with pytest.raises(MetadataError, match=message):
        clean_metadata(value)


def test_front_matter_gives_its_plain_values():
    text = ("---\n"
            "id: U544\n"
            "title: Use pgvector\n"            # reserved: left out
            'status: "active"\n'
            "rank: 3\n"
            "weight: 0.25\n"
            "draft: false\n"
            "owner: ~\n"
            "lane: art # the art lane\n"
            "tags: [a, b]\n"                   # a list: left out
            "links:\n"                          # a nested block: left out
            "  - one\n"
            "---\n"
            "# Body\n")

    assert front_matter(text) == {"id": "U544", "status": "active", "rank": 3, "weight": 0.25,
                                  "draft": False, "owner": None, "lane": "art"}


@pytest.mark.parametrize("text", ["# No front matter\n", "---\nid: U1\nnever closed\n", ""])
def test_no_front_matter_gives_nothing(text):
    assert front_matter(text) == {}
