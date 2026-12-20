"""File metadata: what it may hold, and what a Markdown file's front matter gives."""

import pytest

from ragolex.domain.file_metadata import (
    LEFT_OUT_KEY,
    MetadataError,
    clean_metadata,
    fit_metadata,
    front_matter,
)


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


def test_metadata_that_fits_is_kept_whole():
    value = {f"k{n}": n for n in range(32)}

    assert fit_metadata(value, first=("k31",)) == (value, [])


def test_too_many_keys_keep_the_first_ones_then_the_rest_in_order():
    value = {**{f"key{n:02d}": "x" for n in range(1, 41)}, "repository": "acme/game",
             "path": "docs/card.md"}

    kept, left_out = fit_metadata(value, first=("repository", "path"))

    assert list(kept)[:2] == ["repository", "path"]
    assert list(kept)[2:31] == [f"key{n:02d}" for n in range(1, 30)]
    assert left_out == [f"key{n:02d}" for n in range(30, 41)]
    assert kept[LEFT_OUT_KEY] == ", ".join(left_out)
    assert clean_metadata(kept) == kept


def test_metadata_too_large_in_bytes_and_unacceptable_keys_are_left_out():
    value = {"path": "a.md", "bad key": 1, "section": "x", "nested": [1],
             **{f"long{n}": "y" * 900 for n in range(12)}}

    kept, left_out = fit_metadata(value, first=("path",))

    assert kept["path"] == "a.md"
    assert left_out[:3] == ["bad key", "section", "nested"]
    assert any(key.startswith("long") for key in left_out)
    assert clean_metadata(kept) == kept


def test_front_matter_is_read_past_the_key_limit_so_what_is_left_out_can_be_named():
    text = "---\n" + "".join(f"key{n}: {n}\n" for n in range(40)) + "---\n# Body\n"

    assert len(front_matter(text)) == 40
