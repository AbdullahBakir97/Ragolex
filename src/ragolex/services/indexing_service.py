from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from ragolex.core.errors import FileNotFound, ProjectNotFound
from ragolex.domain.embedder import Embedder, embedding_version
from ragolex.domain.models import UnembeddedChunk
from ragolex.domain.repositories import UnitOfWork


@dataclass(frozen=True)
class IndexResult:
    """``embedded_count`` chunks were embedded now, of ``chunks_count`` in scope."""

    embedded_count: int
    chunks_count: int


class IndexingService:
    """Gives stored chunks an embedding, so that search can find them."""

    def __init__(self, uow: UnitOfWork, embedder: Embedder, batch_size: int):
        self.uow = uow
        self.embedder = embedder
        self.batch_size = batch_size

    async def index(self, project_name: str, file_key: str | None = None,
                    on_batch: Callable[[int], Awaitable[None]] | None = None,
                    stale_too: bool = False) -> IndexResult:
        """Embed the project's chunks, or one file's, that have no embedding yet.

        Each batch is committed on its own: after a failure the work done so
        far is kept, and calling again continues where it stopped. Chunks
        that already have an embedding are never sent again, unless
        ``stale_too``: then embeddings made with another model, vector length
        or document prefix (see ``embedding_version``) are made again too.
        ``on_batch`` hears how many chunks were embedded so far, after each
        batch. Each chunk is embedded with the embedder's document prefix,
        and with its context (such as its heading path) when it has one.
        """
        project = await self.uow.projects.get_by_name(project_name)
        if project is None:
            raise ProjectNotFound()
        file_id = None
        if file_key is not None:
            record = await self.uow.files.get_by_key(project.id, file_key)
            if record is None:
                raise FileNotFound()
            file_id = record.id

        version = embedding_version(self.embedder)
        prefix = self.embedder.document_prefix
        embedded = 0
        while pending := await self.uow.chunks.list_unembedded(
                project.id, file_id=file_id, limit=self.batch_size,
                stale_for=version if stale_too else None):
            vectors = await self.embedder.embed([prefix + _with_context(chunk)
                                                 for chunk in pending])
            await self.uow.chunks.set_embeddings(
                {chunk.id: vector for chunk, vector in zip(pending, vectors, strict=True)},
                version=version)
            await self.uow.commit()
            embedded += len(pending)
            if on_batch is not None:
                await on_batch(embedded)

        if file_id is None:
            total = await self.uow.chunks.count_for_project(project.id)
        else:
            total = await self.uow.chunks.count_for_file(file_id)
        return IndexResult(embedded_count=embedded, chunks_count=total)

    async def count_stale(self, project_name: str) -> int:
        """Chunks of the project without an embedding of the current version."""
        project = await self.uow.projects.get_by_name(project_name)
        if project is None:
            raise ProjectNotFound()
        return await self.uow.chunks.count_unembedded(
            project.id, stale_for=embedding_version(self.embedder))


def _with_context(chunk: UnembeddedChunk) -> str:
    """The text that is embedded: the chunk's context, then its text."""
    return f"{chunk.context}\n\n{chunk.text}" if chunk.context else chunk.text
