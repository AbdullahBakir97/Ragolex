from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit

from ragolex.core.errors import (
    ConnectionNotFound,
    FileNotFound,
    ProjectNotFound,
    SourceNotFound,
    SourcePatternsNotAllowed,
    SourceUrlNotAllowed,
)
from ragolex.core.network import is_local_host
from ragolex.domain.models import (
    CONNECTED_SOURCE_KINDS,
    Project,
    Source,
    SourceKind,
    SourcePage,
)
from ragolex.domain.repositories import UnitOfWork
from ragolex.services.audit import record
from ragolex.services.connection_service import ConnectionService
from ragolex.services.deletion_service import DeletionService
from ragolex.services.tag_service import clean_tags
from ragolex.storage.file_storage import FileStorage


class SourceService:
    """Adds, lists and removes a project's sources; a SourceSyncer keeps them in sync."""

    def __init__(self, uow: UnitOfWork, storage: FileStorage, allow_private_urls: bool):
        self.uow = uow
        self.storage = storage
        self.allow_private_urls = allow_private_urls

    async def create(self, project_name: str, url: str, max_pages: int,
                     sync_interval_hours: int, tags: Sequence[str] = (),
                     kind: SourceKind = "website", connection_id: str | None = None,
                     include: Sequence[str] = (), exclude: Sequence[str] = (),
                     max_file_kb: int | None = None) -> Source:
        """Add a source, synced at once; the project is created if it has no files yet.

        Its pages get ``tags``. Notion and Google Drive sources read through
        ``connection_id``, one of the workspace's connections of that kind.
        A repository keeps the files matching ``include`` (by default its
        documents), leaves out those matching ``exclude`` before fetching
        them, and those larger than ``max_file_kb``.
        """
        host = urlsplit(url).hostname or ""
        if not self.allow_private_urls and is_local_host(host):
            raise SourceUrlNotAllowed()
        project = await self.uow.projects.get_or_create(project_name)
        if kind in CONNECTED_SOURCE_KINDS:
            if connection_id is None:
                raise ConnectionNotFound(f"a {kind} source needs a connection_id")
            await ConnectionService(self.uow, {}).get(project.tenant_id, connection_id, kind)
        else:
            connection_id = None
        source = await self.uow.sources.create(project_id=project.id, kind=kind, url=url,
                                               max_pages=max_pages,
                                               sync_interval_hours=sync_interval_hours,
                                               tags=clean_tags(tags),
                                               connection_id=connection_id,
                                               include=include, exclude=exclude,
                                               max_file_kb=max_file_kb)
        await record(self.uow, project.tenant_id, "source.created", source.id,
                     project=project.name, kind=kind, url=url, max_pages=max_pages,
                     sync_interval_hours=sync_interval_hours, tags=list(source.tags),
                     connection_id=connection_id, include=list(include),
                     exclude=list(exclude), max_file_kb=max_file_kb)
        await self.uow.commit()
        return source

    async def list(self, project_name: str) -> list[Source]:
        project = await self._project(project_name)
        return await self.uow.sources.list_for_project(project.id)

    async def get(self, project_name: str, source_id: str) -> Source:
        project = await self._project(project_name)
        source = await self.uow.sources.get(project.id, source_id)
        if source is None:
            raise SourceNotFound()
        return source

    async def pages(self, project_name: str, source_id: str, *, offset: int,
                    limit: int) -> tuple[Source, Sequence[SourcePage]]:
        source = await self.get(project_name, source_id)
        return source, await self.uow.sources.pages(source.id, offset=offset, limit=limit)

    async def sync(self, project_name: str, source_id: str) -> Source:
        """Sync the source as soon as a worker is free."""
        source = await self.get(project_name, source_id)
        await self.uow.sources.request_sync(source.id)
        await self.uow.commit()
        return await self.get(project_name, source_id)

    async def set_patterns(self, project_name: str, source_id: str,
                           changes: Mapping[str, Any]) -> Source:
        """Change the fields given of which repository files the source keeps:
        ``include``, ``exclude`` (None or empty for none) or ``max_file_kb``
        (None for the server's limit).

        A change syncs the source as soon as a worker is free, so files a
        wider exclusion now covers leave the index without waiting for the
        next scheduled sync; a sync running meanwhile is followed by another
        with the new patterns.
        """
        source = await self.get(project_name, source_id)
        if source.kind != "github":
            raise SourcePatternsNotAllowed("include, exclude and max_file_kb are for github "
                                           "sources")
        include = tuple(changes["include"] or ()) if "include" in changes else source.include
        exclude = tuple(changes["exclude"] or ()) if "exclude" in changes else source.exclude
        max_file_kb = changes["max_file_kb"] if "max_file_kb" in changes else source.max_file_kb
        if (include, exclude, max_file_kb) == (source.include, source.exclude,
                                               source.max_file_kb):
            return source
        await self.uow.sources.set_patterns(source.id, include=include, exclude=exclude,
                                            max_file_kb=max_file_kb)
        await self.uow.sources.request_sync(source.id)
        await record(self.uow, source.tenant_id, "source.updated", source.id,
                     project=source.project_name, include=list(include),
                     exclude=list(exclude), max_file_kb=max_file_kb)
        await self.uow.commit()
        return await self.get(project_name, source_id)

    async def delete(self, project_name: str, source_id: str, *, keep_files: bool) -> None:
        """Remove the source, and unless ``keep_files`` the files its syncs stored."""
        source = await self.get(project_name, source_id)
        pages = [] if keep_files else await self.uow.sources.pages(source.id)
        await self.uow.sources.delete(source.project_id, source.id)
        await record(self.uow, source.tenant_id, "source.deleted", source.id,
                     project=source.project_name, url=source.url, kept_files=keep_files)
        await self.uow.commit()
        deletion = DeletionService(self.uow, self.storage)
        for page in pages:
            if page.owns_file and not await self.uow.sources.file_used_elsewhere(
                    page.file_id, source.id, page.url):
                try:
                    await deletion.delete_file(source.project_name, page.file_key)
                except FileNotFound:
                    pass  # Deleted by hand already.

    async def _project(self, name: str) -> Project:
        project = await self.uow.projects.get_by_name(name)
        if project is None:
            raise ProjectNotFound()
        return project
