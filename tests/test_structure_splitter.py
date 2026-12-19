"""Structure-aware chunking: Markdown cut at headings into whole records."""

from ragolex.loaders.markdown_loader import parse
from ragolex.loaders.sections import documents_by_section
from ragolex.services.processing_service import structure_chunks
from ragolex.text.structure import MAX_RECORD_FACTOR, StructureSplitter, row_key

HEADER = "| Id | Decision | Status | Date |"
SEPARATOR = "|----|----------|--------|------|"


def split(markdown: str, chunk_size: int = 1000, overlap_size: int = 0):
    documents = documents_by_section(parse(markdown), "doc.md")
    return structure_chunks(documents, StructureSplitter(chunk_size, overlap_size))


def decision_log(rows: int) -> str:
    lines = [f"| U{n} | Decision number {n} about the build | "
             f"{'superseded' if n % 7 == 0 else 'active'} | 2026-11-{n % 28 + 1:02d} |"
             for n in range(1, rows + 1)]
    return "\n".join(["# Project", "", "## Decision log", "",
                      "Every decision, one row each.", "", HEADER, SEPARATOR, *lines, ""])


def test_every_row_of_a_500_row_table_is_a_chunk_of_its_own_with_its_header():
    chunks = split(decision_log(500))

    rows = [chunk for chunk in chunks if chunk.metadata.get("record") == "table_row"]
    assert len(rows) == 500
    for number, chunk in enumerate(rows, start=1):
        lines = chunk.text.splitlines()
        assert lines[:2] == [HEADER, SEPARATOR]
        assert len(lines) == 3 and lines[2].startswith(f"| U{number} |")
        assert chunk.metadata["row_key"] == f"U{number}"
        assert chunk.metadata["section"] == "Project > Decision log"
        assert chunk.metadata["context"] == "Project > Decision log"
    # The paragraph before the table is a chunk too; no row was joined with it.
    [intro] = [chunk for chunk in chunks if chunk.metadata["record"] == "text"]
    assert intro.text == "Every decision, one row each."
    assert [chunk.index for chunk in chunks] == list(range(len(chunks)))


def test_every_item_of_a_long_bullet_list_is_kept_whole():
    items = [f"- F-{n}: fact number {n}, which is " + "quite " * (n % 9) + "true." for n in
             range(1, 301)]
    markdown = "# Facts\n\n" + "\n".join(items) + "\n"

    chunks = split(markdown, chunk_size=200)

    assert [chunk.text for chunk in chunks] == items
    assert all(chunk.metadata["record"] == "list_item" for chunk in chunks)
    assert all(chunk.metadata["context"] == "Facts" for chunk in chunks)


def test_a_list_item_keeps_its_nested_items_and_continuation_lines():
    markdown = ("# Rules\n\n"
                "- Rule one\n  - detail a\n  - detail b\n  more about rule one\n\n"
                "  a second paragraph of rule one\n"
                "- Rule two\n"
                "1. step one\n2. step two\n")

    texts = [chunk.text for chunk in split(markdown)]

    assert texts == ["- Rule one\n  - detail a\n  - detail b\n  more about rule one\n\n"
                     "  a second paragraph of rule one", "- Rule two", "1. step one",
                     "2. step two"]


def test_paragraphs_are_joined_up_to_the_chunk_size_but_never_cut():
    paragraphs = [f"Paragraph {n} " + "word " * 30 for n in range(6)]
    markdown = "# Notes\n\n" + "\n\n".join(paragraphs)

    chunks = split(markdown, chunk_size=400)

    assert "\n\n".join(chunk.text for chunk in chunks) == "\n\n".join(
        paragraph.strip() for paragraph in paragraphs)
    assert all(len(chunk.text) <= 400 for chunk in chunks)
    assert len(chunks) == 3


def test_a_code_block_stays_whole_even_with_blank_lines_and_list_like_lines():
    code = "```python\ndef f():\n    return 1\n\n- not a list\n| not | a table |\n```"
    chunks = split("# Code\n\n" + code + "\n\nAfter the code.")

    assert [(chunk.text, chunk.metadata["record"]) for chunk in chunks] == [
        (code, "code"), ("After the code.", "text")]


def test_only_a_record_far_longer_than_the_chunk_size_is_cut():
    long_row = "| L-10 | " + "very long cell " * 100 + "|"
    fits = "| L-11 | " + "a cell " * 60 + "|"
    markdown = f"# Log\n\n| Id | Text |\n|---|---|\n{long_row}\n{fits}\n"

    chunks = split(markdown, chunk_size=300)

    assert len(long_row) > 300 * MAX_RECORD_FACTOR
    parts = [chunk for chunk in chunks if chunk.metadata["row_key"] == "L-10"]
    assert len(parts) > 1 and [chunk.metadata["part"] for chunk in parts] == [
        str(n) for n in range(1, len(parts) + 1)]
    [whole] = [chunk for chunk in chunks if chunk.metadata["row_key"] == "L-11"]
    assert len(whole.text) > 300 and "part" not in whole.metadata


def test_text_before_the_first_heading_has_no_context():
    [chunk] = split("Just a line.")

    assert chunk.text == "Just a line."
    assert "context" not in chunk.metadata and "section" not in chunk.metadata


def test_a_table_without_rows_is_kept_as_text():
    [chunk] = split("# T\n\n| A | B |\n|---|---|\n")

    assert chunk.metadata["record"] == "text"
    assert chunk.text == "| A | B |\n|---|---|"


def test_row_keys_drop_emphasis_and_skip_empty_cells():
    assert row_key("| **U544** | x |") == "U544"
    assert row_key("| `O-128` | x |") == "O-128"
    assert row_key("|  | C-61 |") == "C-61"
    assert row_key("| | |") is None
