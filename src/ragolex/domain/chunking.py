"""How documents are split by default: for uploads, website pages and evaluations.

Measured with `ragolex tune` on the handbook dataset, and kept: see
docs/evaluation.md for the results and why. The web app keeps a copy
(DEFAULT_PROCESS_OPTIONS in frontend/src/api/types.ts), checked against
the API's schema.
"""

from typing import Literal, get_args

DEFAULT_CHUNK_SIZE = 1000
DEFAULT_OVERLAP_SIZE = 200

# How files are cut into chunks. "size": filled up to the chunk size (the
# default). "structure": Markdown at headings and into whole records, one
# chunk per table row or list item (text/structure.py); other file types
# are cut by size either way. Set per project, and per file to override it.
ChunkingMode = Literal["size", "structure"]
CHUNKING_MODES: tuple[ChunkingMode, ...] = get_args(ChunkingMode)
