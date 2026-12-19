# Changelog

Notable changes to Ragolex, newest first. The API's promises are in [docs/versioning.md](docs/versioning.md); settings in [docs/configuration.md](docs/configuration.md).

## Unreleased

### Added

- **Embedding task prefixes.** `EMBEDDING_QUERY_PREFIX` and `EMBEDDING_DOCUMENT_PREFIX` (both empty by default) are put before queries and chunks when they are embedded, for models trained with them, such as `nomic-embed-text` (`"search_query: "`, `"search_document: "`), e5 and bge. See [Task prefixes](docs/configuration.md#task-prefixes).
- **`ragolex reembed`** embeds again every chunk whose vector was made with another model, vector length or document prefix, per project or for all, with progress. It is resumable, and search keeps working while it runs.

### Upgrading

- Migration `0029` adds `chunks.embedded_with` (run `alembic upgrade head`; the Docker stack does it on start). Existing vectors have none recorded, so the first `ragolex reembed` embeds them all again; until you run it, nothing changes.
