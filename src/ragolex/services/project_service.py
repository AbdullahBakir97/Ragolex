from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

from ragolex.core.errors import FileNotFound, ProjectNotFound
from ragolex.domain.chunking import ChunkingMode
from ragolex.domain.models import Chunk, FileRecord, Project, UsageTotals
from ragolex.domain.repositories import UnitOfWork


@dataclass(frozen=True)
class ProjectSummary:
    project: Project
    files_count: int
    chunks_count: int
    embedded_chunks_count: int


T = TypeVar("T")


@dataclass(frozen=True)
class Page(Generic[T]):
    items: list[T]
    total: int
    offset: int
    limit: int


class ProjectService:
    """Queries about projects, their files and their chunks, and the projects' settings."""

    def __init__(self, uow: UnitOfWork):
        self.uow = uow

    async def list_projects(self, offset: int, limit: int) -> Page[Project]:
        """Projects in name order. A project exists once a file was uploaded into it."""
        return Page(
            items=await self.uow.projects.list_all(offset=offset, limit=limit),
            total=await self.uow.projects.count(),
            offset=offset, limit=limit,
        )

    async def get_summary(self, project_name: str) -> ProjectSummary:
        project = await self._project(project_name)
        return ProjectSummary(
            project=project,
            files_count=await self.uow.files.count_for_project(project.id),
            chunks_count=await self.uow.chunks.count_for_project(project.id),
            embedded_chunks_count=await self.uow.chunks.count_embedded_for_project(project.id),
        )

    async def list_files(self, project_name: str, offset: int, limit: int,
                         tag: str | None = None,
                         metadata: Mapping[str, Any] | None = None) -> Page[FileRecord]:
        """Files in upload order; ``tag`` keeps those that have it, ``metadata``
        those whose metadata has all its values."""
        project = await self._project(project_name)
        return Page(
            items=await self.uow.files.list_for_project(project.id, offset=offset, limit=limit,
                                                        tag=tag, metadata=metadata),
            total=await self.uow.files.count_for_project(project.id, tag=tag,
                                                         metadata=metadata),
            offset=offset, limit=limit,
        )

    async def list_chunks(self, project_name: str, file_key: str,
                          offset: int, limit: int) -> Page[Chunk]:
        project = await self._project(project_name)
        record = await self.uow.files.get_by_key(project.id, file_key)
        if record is None:
            raise FileNotFound()
        return Page(
            items=await self.uow.chunks.list_for_file(record.id, offset=offset, limit=limit),
            total=await self.uow.chunks.count_for_file(record.id),
            offset=offset, limit=limit,
        )

    async def get_usage(self, project_name: str) -> UsageTotals:
        """Token usage and cost of all the project's answers."""
        project = await self._project(project_name)
        return await self.uow.answers.totals_for_project(project.id)

    async def get_settings(self, project_name: str) -> Project:
        return await self._project(project_name)

    async def update_settings(self, project_name: str, *, chunking: ChunkingMode | None = None) -> Project:
        """Change the settings given; the project is created if it does not exist yet,
        so it can be set up before its first upload."""
        project = await self.uow.projects.get_or_create(project_name)
        if chunking is not None and chunking != project.chunking:
            project = await self.uow.projects.set_chunking(project.id, chunking)
        await self.uow.commit()
        return project

    async def set_file_metadata(self, project_name: str, file_key: str,
                                metadata: Mapping[str, Any]) -> FileRecord:
        """Replace a file's metadata (already checked), on its chunks too."""
        project = await self._project(project_name)
        record = await self.uow.files.set_metadata(project.id, file_key, metadata)
        if record is None:
            raise FileNotFound()
        await self.uow.commit()
        return record

    async def _project(self, name: str) -> Project:
        project = await self.uow.projects.get_by_name(name)
        if project is None:
            raise ProjectNotFound()
        return project
