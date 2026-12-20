"""Metadata a file carries from its upload: what it is, for filtering and citing.

A file's metadata is a flat JSON object of plain values, such as
``{"id": "U544", "kind": "decision", "status": "active", "date": "2026-11-02"}``.
Its chunks carry it too, together with what the chunker found (their
section, page, row key...), so searches can filter on either. The chunker's
keys are reserved, so a file's metadata never hides them.
"""

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

MAX_KEYS = 32
MAX_VALUE_LENGTH = 1000
MAX_JSON_BYTES = 8192
# Front matter read at most: more than metadata holds, so what is left out can be named.
MAX_FRONT_MATTER_KEYS = 256
# Names the keys fit_metadata had to leave out, comma-separated.
LEFT_OUT_KEY = "metadata_left_out"
KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
# Set by loaders and chunkers on each chunk; a file's metadata may not use them.
RESERVED_KEYS = frozenset({"source", "section", "page", "title", "language", "ocr", "record",
                           "row_key", "context", "part"})

Scalar = str | int | float | bool | None


class MetadataError(ValueError):
    """Why the metadata is not acceptable; the message names the key."""


def clean_metadata(value: Any) -> dict[str, Scalar]:
    """``value`` checked as file metadata, or MetadataError saying what is wrong."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError as exc:
            raise MetadataError("metadata must be a JSON object") from exc
    if not isinstance(value, Mapping):
        raise MetadataError("metadata must be a JSON object")
    if len(value) > MAX_KEYS:
        raise MetadataError(f"metadata may have at most {MAX_KEYS} keys")
    cleaned: dict[str, Scalar] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not KEY.match(key):
            raise MetadataError(f"metadata key {key!r} must start with a letter and hold only "
                                "letters, digits, '_', '-' and '.' (at most 64)")
        if key in RESERVED_KEYS:
            raise MetadataError(f"metadata key {key!r} is set by Ragolex itself")
        if isinstance(item, float) and item != item:
            raise MetadataError(f"metadata {key!r} is not a number")
        if not isinstance(item, str | int | float | bool) and item is not None:
            raise MetadataError(f"metadata {key!r} must be text, a number, true, false or null")
        if isinstance(item, str) and len(item) > MAX_VALUE_LENGTH:
            raise MetadataError(f"metadata {key!r} is longer than {MAX_VALUE_LENGTH} characters")
        cleaned[key] = item
    if len(json.dumps(cleaned).encode()) > MAX_JSON_BYTES:
        raise MetadataError(f"metadata is larger than {MAX_JSON_BYTES} bytes")
    return cleaned


def fit_metadata(value: Mapping[str, Any],
                 first: Sequence[str] = ()) -> tuple[dict[str, Scalar], list[str]]:
    """As much of ``value`` as metadata holds, and the keys left out, in order.

    The keys in ``first`` come first, then the others in their order, each
    kept while the whole stays within the limits; a key that is not
    acceptable, or does not fit, is left out. Unless all fit, the result
    names the keys left out under ``LEFT_OUT_KEY``, so a reader sees the
    metadata is incomplete.
    """
    try:
        return clean_metadata(value), []
    except MetadataError:
        pass
    ordered = [key for key in first if key in value] + [key for key in value if key not in first]
    kept: dict[str, Scalar] = {}
    left_out: list[str] = []
    # Room for the list of what was left out: one key and its longest value.
    room_keys = MAX_KEYS - 1
    room_bytes = MAX_JSON_BYTES - MAX_VALUE_LENGTH - len(LEFT_OUT_KEY) - 16
    for key in ordered:
        try:
            item = clean_metadata({key: value[key]})[key]
        except MetadataError:
            left_out.append(str(key))
            continue
        candidate = {**kept, key: item}
        if len(candidate) > room_keys or len(json.dumps(candidate).encode()) > room_bytes:
            left_out.append(key)
            continue
        kept = candidate
    if left_out:
        kept[LEFT_OUT_KEY] = ", ".join(left_out)[:MAX_VALUE_LENGTH]
    return kept, left_out


_FRONT_MATTER_LINE = re.compile(r"^([A-Za-z][A-Za-z0-9_.-]{0,63})[ \t]*:[ \t]*(.*?)[ \t]*$")


def front_matter(text: str) -> dict[str, Scalar]:
    """The plain ``key: value`` lines of a Markdown file's YAML front matter.

    Values are text (quotes removed), numbers, true, false or null; lists,
    nested maps, reserved keys and anything else not fit for metadata are
    left out, so a file's own front matter never makes it unacceptable.
    More keys than metadata holds may be returned (up to
    ``MAX_FRONT_MATTER_KEYS``): fit_metadata keeps what fits and names the
    rest.
    """
    lines = text.lstrip("\ufeff").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    found: dict[str, Scalar] = {}
    for line in lines[1:]:
        if line.strip() in ("---", "..."):
            break
        match = _FRONT_MATTER_LINE.match(line)
        if (match is None or match[1] in RESERVED_KEYS
                or len(found) >= MAX_FRONT_MATTER_KEYS):
            continue
        value = _scalar(match[2])
        if value is not _SKIP and not (isinstance(value, str) and len(value) > MAX_VALUE_LENGTH):
            found[match[1]] = value
    else:
        return {}  # no closing line: not front matter
    return found


_SKIP = object()


def _scalar(raw: str) -> Any:
    if not raw or raw[0] in "[{|>&*!#":
        return _SKIP  # empty (a nested block follows), a list, a map, or YAML syntax
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        return raw[1:-1]
    lowered = raw.lower()
    if lowered in ("true", "false"):
        return lowered == "true"
    if lowered in ("null", "~"):
        return None
    if re.fullmatch(r"-?\d{1,15}", raw):
        return int(raw)
    if re.fullmatch(r"-?\d{1,15}\.\d{1,15}", raw):
        return float(raw)
    return raw.split(" #", 1)[0].rstrip()


def source_date(metadata: Mapping[str, Any]) -> str | None:
    """A source's date from its metadata, as text; None when it has none."""
    value = metadata.get("date")
    if isinstance(value, bool) or not isinstance(value, str | int) or value == "":
        return None
    return str(value)[:64]


def source_location(file_key: str, metadata: Mapping[str, Any]) -> str:
    """Where a source is, for a reader to open it: its file, then its heading path,
    table row and page as far as known, e.g. "a1b2_decisions.md > Log > 2026 > row U544"."""
    parts = [file_key]
    if isinstance(section := metadata.get("section"), str) and section:
        parts.append(section)
    if isinstance(row := metadata.get("row_key"), str) and row:
        parts.append(f"row {row}")
    if (page := metadata.get("page")) is not None and not isinstance(page, bool):
        parts.append(f"page {page}")
    return " > ".join(parts)
