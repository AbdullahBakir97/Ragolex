from dataclasses import replace
from pathlib import Path

import anyio.to_thread

from ragolex.core.errors import (
    AppError,
    FileNotFound,
    NoTextExtracted,
    ProcessingFailed,
)
from ragolex.domain.chunking import ChunkingMode
from ragolex.domain.models import Chunk, Document
from ragolex.domain.repositories import UnitOfWork
from ragolex.loaders.base import DocumentLoader
from ragolex.loaders.markdown_loader import MarkdownLoader
from ragolex.loaders.registry import LoaderRegistry
from ragolex.storage.file_storage import FileStorage
from ragolex.text.splitter import RecursiveTextSplitter
from ragolex.text.structure import StructureSplitter

Splitter = RecursiveTextSplitter | StructureSplitter


class ProcessingService:
    """Turns an uploaded file into stored chunks: find, load, split, save."""

    def __init__(self, storage: FileStorage, loaders: LoaderRegistry, uow: UnitOfWork):
        self.storage = storage
        self.loaders = loaders
        self.uow = uow

    async def process(self, project_name: str, file_key: str,
                      chunk_size: int, overlap_size: int, chunking: ChunkingMode | None = None) -> int:
        """Split the file into chunks, replacing any it had, and return how many.

        Processing a file again (e.g. with other chunk settings) replaces its
        previous chunks in the same transaction, so readers never see a mix.
        The file is cut as its own chunking mode says, or else its project's
        (see domain.chunking); ``chunking`` sets the file's mode first, and
        is kept for later processing. Only Markdown is cut by structure;
        other types are cut by size in either mode.
        """
        project = await self.uow.projects.get_by_name(project_name)
        record = await self.uow.files.get_by_key(project.id, file_key) if project else None
        if project is None or record is None:
            raise FileNotFound()
        if chunking is not None and chunking != record.chunking:
            record = await self.uow.files.set_chunking(project.id, file_key, chunking) or record

        path = self.storage.get_file_path(project.folder, file_key)
        loader = self.loaders.get(file_key)
        splitter: Splitter
        if (record.chunking or project.chunking) == "structure" and isinstance(
                loader, MarkdownLoader):
            splitter = StructureSplitter(chunk_size=chunk_size, overlap_size=overlap_size)
        else:
            splitter = RecursiveTextSplitter(chunk_size=chunk_size, overlap_size=overlap_size)

        # Decrypting, parsing and splitting are CPU-bound; keep them off the event loop.
        chunks = await anyio.to_thread.run_sync(
            self._load_and_split, loader, path, file_key, splitter, self.storage)

        if record.metadata:
            # The file's metadata goes onto each chunk; what the chunker set stays.
            chunks = [replace(chunk, metadata={**record.metadata, **chunk.metadata})
                      for chunk in chunks]
        await self.uow.chunks.replace_for_file(record, chunks)
        await self.uow.commit()
        return len(chunks)

    @staticmethod
    def _load_and_split(loader: DocumentLoader, path: Path, source: str,
                        splitter: Splitter, storage: FileStorage) -> list[Chunk]:
        try:
            with storage.plaintext(path) as plain:
                documents = loader.load(plain, source=source)
        except AppError:
            raise  # e.g. OcrFailed, which says what failed, and may pass on a retry
        except Exception as exc:
            raise ProcessingFailed(f"Could not read {source}") from exc

        chunks = ProcessingService._split(documents, splitter)
        if not chunks:
            raise NoTextExtracted()
        return chunks

    @staticmethod
    def _split(documents: list[Document], splitter: Splitter) -> list[Chunk]:
        if isinstance(splitter, StructureSplitter):
            return structure_chunks(documents, splitter)
        chunks: list[Chunk] = []
        for document in documents:
            # NUL characters (some PDFs and exports have them) cannot be stored as text.
            for text in splitter.split(document.text.replace("\x00", "")):
                chunks.append(Chunk(index=len(chunks), text=text, metadata=dict(document.metadata)))
        return chunks


def structure_chunks(documents: list[Document], splitter: StructureSplitter) -> list[Chunk]:
    """Each section's whole records as chunks, with the section's heading path as context."""
    chunks: list[Chunk] = []
    for document in documents:
        section = document.metadata.get("section")
        # NUL characters (some exports have them) cannot be stored as text.
        for text, extra in splitter.split(document.text.replace("\x00", "")):
            metadata = {**document.metadata, **extra}
            if section:
                metadata["context"] = section
            chunks.append(Chunk(index=len(chunks), text=text, metadata=metadata))
    return chunks
