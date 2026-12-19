"""Structure-aware splitting of Markdown sections into whole records.

The size-based splitter (text/splitter.py) fills chunks up to a size, so a
long file of many short records, such as a decision log of 500 table rows
or a list of facts, comes out as chunks holding parts of several records,
cut wherever the size runs out. This splitter keeps records whole instead:

- every table row is a chunk of its own, with the table's header row and
  its delimiter row put before it, so the row still says what its columns
  are; its first cell is the chunk's ``row_key``. Tables are found as
  GitHub Flavored Markdown defines them: by a delimiter row (``--- | :-:``)
  under a header row with as many cells, outer pipes optional, and
  ``\\|`` a pipe inside a cell;
- every top-level list item is a chunk of its own, with its nested items
  and continuation lines;
- a fenced code block is kept whole;
- paragraphs are joined up to the chunk size, never across a record.

A record longer than ``MAX_RECORD_FACTOR`` times the chunk size is the only
thing cut, by the size-based splitter, so no chunk grows without bound.

Each piece comes with its own metadata: the kind of record, a table row's
``row_key``, and a ``part`` number for a record that had to be cut. The
processing service adds the section's heading path as the chunk's
``context``, which indexing puts before the chunk's text when it embeds
it, so a row of a long table is found by its section's words too.
"""

import re
from dataclasses import dataclass, field
from typing import Literal

from ragolex.text.splitter import RecursiveTextSplitter

# A record is cut only when it is longer than this many chunk sizes.
MAX_RECORD_FACTOR = 4

RecordKind = Literal["text", "table_row", "list_item", "code"]
# A chunk's text and the metadata the splitter gives it.
Piece = tuple[str, dict[str, str]]

_HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+\S")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_LIST_ITEM = re.compile(r"^ {0,3}(?:[-*+]|\d{1,9}[.)])[ \t]+\S")
_BLOCK_QUOTE = re.compile(r"^ {0,3}>")
_THEMATIC_BREAK = re.compile(r"^ {0,3}(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,})$")
# A pipe that separates cells: one not escaped with a backslash.
_CELL_PIPE = re.compile(r"(?<!\\)\|")
_DELIMITER_CELL = re.compile(r"^:?-+:?$")
# Emphasis and code marks around a cell's text: **U544**, `O-128`, _x_.
_CELL_MARKS = re.compile(r"^[*_`~]+|[*_`~]+$")


@dataclass
class _Record:
    kind: RecordKind
    lines: list[str]
    metadata: dict[str, str] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return "\n".join(self.lines).strip()


class StructureSplitter:
    """Splits Markdown sections into chunks of whole records (see the module)."""

    def __init__(self, chunk_size: int, overlap_size: int = 0):
        self.chunk_size = chunk_size
        # Long records are cut with the usual splitter, overlap included.
        self._long = RecursiveTextSplitter(chunk_size=chunk_size, overlap_size=overlap_size)

    def split(self, text: str) -> list[Piece]:
        """One section's Markdown (its heading line is left out) as whole records."""
        pieces: list[Piece] = []
        paragraphs: list[str] = []

        def flush_paragraphs():
            # Whole paragraphs joined up to the chunk size.
            group: list[str] = []
            for paragraph in paragraphs:
                if group and len("\n\n".join([*group, paragraph])) > self.chunk_size:
                    pieces.extend(self._cut("\n\n".join(group), {"record": "text"}))
                    group = []
                group.append(paragraph)
            if group:
                pieces.extend(self._cut("\n\n".join(group), {"record": "text"}))
            paragraphs.clear()

        for record in parse_records(text):
            if record.kind == "text":
                paragraphs.append(record.text)
                continue
            flush_paragraphs()
            pieces.extend(self._cut(record.text, {"record": record.kind, **record.metadata}))
        flush_paragraphs()
        return pieces

    def _cut(self, text: str, metadata: dict[str, str]) -> list[Piece]:
        """The record as one chunk; in parts only when it is far too long."""
        if not text:
            return []
        if len(text) <= self.chunk_size * MAX_RECORD_FACTOR:
            return [(text, metadata)]
        parts = self._long.split(text)
        return [(part, {**metadata, "part": str(number)})
                for number, part in enumerate(parts, start=1)]


def parse_records(text: str) -> list[_Record]:
    """The records of a section's Markdown, in order; its heading line is left out."""
    lines = text.splitlines()
    records: list[_Record] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip() or _HEADING.match(line):
            index += 1
        elif fence := _FENCE.match(line):
            end = _fence_end(lines, index, fence.group(1))
            records.append(_Record("code", lines[index:end]))
            index = end
        elif table_starts(lines, index):
            index = _table(lines, index, records)
        elif _LIST_ITEM.match(line):
            index = _list_item(lines, index, records)
        else:
            end = index
            while (end < len(lines) and lines[end].strip() and not _starts_record(lines, end)):
                end += 1
            records.append(_Record("text", lines[index:max(end, index + 1)]))
            index = max(end, index + 1)
    return records


def _starts_record(lines: list[str], index: int) -> bool:
    line = lines[index]
    return bool(_HEADING.match(line) or _FENCE.match(line) or _LIST_ITEM.match(line)
                or table_starts(lines, index))


def _fence_end(lines: list[str], start: int, fence: str) -> int:
    for index in range(start + 1, len(lines)):
        if lines[index].strip().startswith(fence):
            return index + 1
    return len(lines)  # an unclosed fence runs to the end


def cells(line: str) -> list[str]:
    """A table line's cells, as GFM splits them: at pipes not escaped with a backslash, the
    line's leading and trailing pipe optional. ``\\|`` stays in its cell."""
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|") and not text.endswith("\\|"):
        text = text[:-1]
    return [cell.strip() for cell in _CELL_PIPE.split(text)]


def _is_delimiter_row(line: str) -> bool:
    """A GFM delimiter row: cells of hyphens, each with an optional colon at either end."""
    if len(line) - len(line.lstrip(" ")) > 3:
        return False
    found = cells(line)
    return bool(found) and all(_DELIMITER_CELL.match(cell) for cell in found)


def table_starts(lines: list[str], index: int) -> bool:
    """Whether a GFM table starts at ``index``: a header row, then a delimiter row with as
    many cells. One of the two must have a pipe, so ``Title`` over ``---`` stays a
    heading."""
    if index + 1 >= len(lines):
        return False
    header, delimiter = lines[index], lines[index + 1]
    if not header.strip() or len(header) - len(header.lstrip(" ")) > 3:
        return False
    if not _is_delimiter_row(delimiter):
        return False
    if not (_CELL_PIPE.search(header) or "|" in delimiter):
        return False
    return len(cells(header)) == len(cells(delimiter))


def _ends_table(line: str) -> bool:
    """A blank line, or the start of another block, ends a table's body."""
    return (not line.strip() or bool(_HEADING.match(line) or _FENCE.match(line)
                                     or _BLOCK_QUOTE.match(line) or _THEMATIC_BREAK.match(line)
                                     or _LIST_ITEM.match(line)))


def _table(lines: list[str], start: int, records: list[_Record]) -> int:
    """One record per body row, each with the header and delimiter rows first."""
    header, separator = lines[start], lines[start + 1]
    index = start + 2
    while index < len(lines) and not _ends_table(lines[index]):
        row = lines[index]
        record = _Record("table_row", [header, separator, row])
        if key := row_key(row):
            record.metadata["row_key"] = key
        records.append(record)
        index += 1
    if index == start + 2:  # a header without rows: keep it as text
        records.append(_Record("text", [header, separator]))
    return index


def _list_item(lines: list[str], start: int, records: list[_Record]) -> int:
    """A top-level item with its nested items and continuation lines."""
    indent = _indent(lines[start])
    end = start + 1
    while end < len(lines):
        line = lines[end]
        if not line.strip():
            # A blank line ends the item unless indented text continues it.
            following = end + 1
            if (following < len(lines) and lines[following].startswith(("  ", "\t"))
                    and lines[following].strip()):
                end = following
                continue
            break
        if _LIST_ITEM.match(line) and _indent(line) <= indent:
            break  # the next item of the same list
        if _HEADING.match(line) or (_FENCE.match(line) and _indent(line) <= indent) or (
                table_starts(lines, end) and _indent(line) <= indent):
            break
        end += 1
    records.append(_Record("list_item", lines[start:end]))
    return end


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" \t"))


def row_key(row: str) -> str | None:
    """A table row's first non-empty cell, without emphasis marks: its usual id."""
    for cell in cells(row):
        value = _CELL_MARKS.sub("", cell.replace("\\|", "|")).strip()
        if value:
            return value[:200]
    return None
