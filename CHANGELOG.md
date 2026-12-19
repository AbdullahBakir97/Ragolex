# Changelog

Notable changes to Ragolex, newest first. The API's promises are in [docs/versioning.md](docs/versioning.md); settings in [docs/configuration.md](docs/configuration.md).

## Unreleased

### Added

- **Embedding task prefixes.** `EMBEDDING_QUERY_PREFIX` and `EMBEDDING_DOCUMENT_PREFIX` (both empty by default) are put before queries and chunks when they are embedded, for models trained with them, such as `nomic-embed-text` (`"search_query: "`, `"search_document: "`), e5 and bge. See [Task prefixes](docs/configuration.md#task-prefixes).
- **`ragolex reembed`** embeds again every chunk whose vector was made with another model, vector length or document prefix, per project or for all, with progress. It is resumable, and search keeps working while it runs.
- **Structure-aware chunking for Markdown.** A `structure` chunking mode, set per project (`PATCH /api/v1/projects/{project_id}/settings`) and per file (`chunking` at upload or when processing), cuts Markdown at headings into whole records: every table row a chunk of its own with the table's header row (its first cell as `row_key`), every list item whole, never a record cut in two. The heading path is kept in the chunk's metadata (`context`) and embedded before its text. Cutting by size stays the default. See [Chunking by structure](docs/api.md#chunking-by-structure).
- **File metadata.** An upload (`metadata`, a JSON object, through the API, the SDKs and the new `ragolex upload` command) and GitHub sync (each file's `repository`, `path` and Markdown front matter) can say what a file is, such as its id, kind, status, date or lane. Its chunks carry it beside the chunker's own metadata, so the `metadata` search filter matches both; `PUT /api/v1/projects/{project_id}/files/{file_id}/metadata` replaces it. See [File metadata](docs/api.md#file-metadata).
- **Filters in the MCP tools.** `search_knowledge` and `ask` take `metadata`, `file_ids` and `max_per_file` besides `tags`.
- **`ragolex upload`** uploads local files into a project, with tags, metadata and a chunking mode, and queues them for the workers.
- **Exact lookups.** `GET /api/v1/projects/{project_id}/files/{file_id}/text` reads a file's text a part at a time; `POST /api/v1/projects/{project_id}/find` finds chunks or files by metadata values (such as `{"row_key": "U544"}`) or by a whole word or id in their text; file listings filter by metadata (`?metadata=`). The MCP server gains the matching read-only tools `get_file` and `find`, and `list_files` takes a `metadata` filter and shows each file's metadata. None of them needs an embedding model. See [Exact lookups](docs/api.md#exact-lookups).
- **Exact ids in hybrid search.** Full-text search splits hyphenated ids (`O-128` becomes `o` and `-128`), so they matched loosely. `SEARCH_EXACT_WEIGHT` (default `0`, off) adds a ranked list of the chunks holding the question's ids, such as `U544`, `O-128`, `C-61` or `L-10`, as whole phrases. `SEARCH_VECTOR_WEIGHT` and `SEARCH_TEXT_WEIGHT` (default `1.0`) weigh the other two lists. `FTS_CONFIG` (default `english`) sets PostgreSQL's text search configuration; changing it rebuilds the search column at the next start. See [Exact ids in search](docs/api.md#exact-ids-in-search).
- **A local reranker on the CPU.** The compose `rerank` profile runs Hugging Face's text-embeddings-inference with a small cross-encoder (`BAAI/bge-reranker-base` by default), off unless started and published on `127.0.0.1` only; `RERANK_API="tei"` speaks its API. See [Reranking on the CPU](docs/configuration.md#reranking-on-the-cpu) for its memory and speed.
- **Recency and supersession.** Searches, answers and the MCP tools can leave out (`exclude_status`) or rank lower (`demote_status`) the chunks whose metadata `status` is, for example, `superseded` or `done`; `SEARCH_EXCLUDE_STATUSES`, `SEARCH_DEMOTE_STATUSES` and `SEARCH_DEMOTE_FACTOR` set server defaults (none by default). Answers show each cited source's `date` from its metadata, and the model sees each source's date and status. See [Recency and supersession](docs/api.md#recency-and-supersession).

### Upgrading

- Migration `0029` adds `chunks.embedded_with` (run `alembic upgrade head`; the Docker stack does it on start). Existing vectors have none recorded, so the first `ragolex reembed` embeds them all again; until you run it, nothing changes.
- Migration `0030` adds `projects.chunking` (`size` for every existing project) and `files.chunking` (empty: the file follows its project). Nothing is cut again until you process files again.
- Migration `0031` adds `files.metadata` (empty for existing files).
