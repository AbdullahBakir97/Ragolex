# Changelog

Notable changes to Ragolex, newest first. The API's promises are in [docs/versioning.md](docs/versioning.md); settings in [docs/configuration.md](docs/configuration.md).

## Unreleased

### Added

- **Embedding task prefixes.** `EMBEDDING_QUERY_PREFIX` and `EMBEDDING_DOCUMENT_PREFIX` (both empty by default) are put before queries and chunks when they are embedded, for models trained with them, such as `nomic-embed-text` (`"search_query: "`, `"search_document: "`), e5 and bge. See [Task prefixes](docs/configuration.md#task-prefixes).
- **`ragolex reembed`** embeds again every chunk whose vector was made with another model, vector length or document prefix, per project or for all, with progress. It is resumable, and search keeps working while it runs.
- **Structure-aware chunking for Markdown.** A `structure` chunking mode, set per project (`PATCH /api/v1/projects/{project_id}/settings`) and per file (`chunking` at upload or when processing), cuts Markdown at headings into whole records: every table row a chunk of its own with the table's header row (its first cell as `row_key`), every list item whole, never a record cut in two. The heading path is kept in the chunk's metadata (`context`) and embedded before its text. Cutting by size stays the default. See [Chunking by structure](docs/api.md#chunking-by-structure).

### Upgrading

- Migration `0029` adds `chunks.embedded_with` (run `alembic upgrade head`; the Docker stack does it on start). Existing vectors have none recorded, so the first `ragolex reembed` embeds them all again; until you run it, nothing changes.
- Migration `0030` adds `projects.chunking` (`size` for every existing project) and `files.chunking` (empty: the file follows its project). Nothing is cut again until you process files again.
