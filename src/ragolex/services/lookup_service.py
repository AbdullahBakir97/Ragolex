"""Exact lookups, without embeddings: a file's whole text, and records by id or by word.

Search finds what is close in meaning; an agent that knows what it wants,
such as "decision U544" or "card O-128", needs it exactly. These lookups
read the database and the stored files only, so they work without an
embedding model and never miss an exact match.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import anyio.to_thread

from ragolex.core.errors import (
    AppError,
    FileNotFound,
    ProcessingFailed,
    ProjectNotFound,
)
from ragolex.domain.file_types import is_text_type
from ragolex.domain.models import FileChunk, FileRecord, Project
from ragolex.domain.repositories import UnitOfWork
from ragolex.loaders.registry import LoaderRegistry
from ragolex.storage.file_storage import FileStorage

# How much of a file one read returns at most, in characters.
MAX_READ_CHARACTERS = 100_000
DEFAULT_READ_CHARACTERS = 20_000


@dataclass(frozen=True)
class FileText:
    """Part of a file's text: characters ``offset`` to ``end`` of ``total``."""

    record: FileRecord
    text: str
    offset: int
    total: int

    @property
    def end(self) -> int:
        return self.offset + len(self.text)

    @property
    def next_offset(self) -> int | None:
        """Where the next read starts; None when this one reached the end."""
        return self.end if self.end < self.total else None


class LookupService:
    """A file's text by its id, and files or chunks by their metadata or an exact word."""

    def __init__(self, uow: UnitOfWork, storage: FileStorage, loaders: LoaderRegistry):
        self.uow = uow
        self.storage = storage
        self.loaders = loaders

    async def read_file(self, project_name: str, file_key: str, *, offset: int = 0,
                        limit: int = DEFAULT_READ_CHARACTERS) -> FileText:
        """Up to ``limit`` characters of the file's text from ``offset`` on.

        Text files (Markdown, plain text, code, HTML) are read as they are
        stored; PDFs and Word documents as the text their reader extracts.
        """
        project = await self._project(project_name)
        record = await self.uow.files.get_by_key(project.id, file_key)
        if record is None:
            raise FileNotFound()
        path = self.storage.get_file_path(project.folder, file_key)
        text = await anyio.to_thread.run_sync(self._text, record, path)
        limit = max(1, min(limit, MAX_READ_CHARACTERS))
        offset = max(0, min(offset, len(text)))
        return FileText(record=record, text=text[offset:offset + limit], offset=offset,
                        total=len(text))

    def _text(self, record: FileRecord, path: Path) -> str:
        try:
            with self.storage.plaintext(path) as plain:
                if is_text_type(record.content_type):
                    return plain.read_text(encoding="utf-8", errors="replace")
                documents = self.loaders.get(record.key).load(plain, source=record.key)
        except AppError:
            raise
        except FileNotFoundError as exc:
            raise FileNotFound("The file's content is missing from storage") from exc
        except Exception as exc:
            raise ProcessingFailed(f"Could not read {record.key}") from exc
        return "\n\n".join(document.text for document in documents)

    async def find_chunks(self, project_name: str, *, metadata: Mapping[str, Any] | None = None,
                          token: str | None = None, limit: int = 20) -> list[FileChunk]:
        """Chunks whose metadata has all of ``metadata``'s values (the file's or the
        chunk's own, such as ``{"row_key": "U544"}``) and whose text has ``token``
        as a whole word, ignoring case; in file and chunk order."""
        if not metadata and not token:
            raise ValueError("Give metadata, a token, or both")
        project = await self._project(project_name)
        return await self.uow.chunks.find(project.id, metadata=metadata, token=token,
                                          limit=limit)

    async def find_files(self, project_name: str, *, metadata: Mapping[str, Any],
                         limit: int = 20) -> list[FileRecord]:
        """Files whose own metadata has all of ``metadata``'s values, in upload order."""
        project = await self._project(project_name)
        return await self.uow.files.list_for_project(project.id, offset=0, limit=limit,
                                                     metadata=metadata)

    async def _project(self, name: str) -> Project:
        project = await self.uow.projects.get_by_name(name)
        if project is None:
            raise ProjectNotFound()
        return project
