from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response, status

from ragolex.api.dependencies import (
    ADMIN,
    READ,
    WRITE,
    AssistantServiceDep,
    DeletionServiceDep,
    LookupServiceDep,
    ProjectServiceDep,
    TagServiceDep,
)
from ragolex.api.schemas import (
    AssistantResponse,
    AssistantUpdateRequest,
    ChunkListResponse,
    ChunkResponse,
    FileIdPath,
    FileListResponse,
    FileMetadataRequest,
    FileResponse,
    FileTagsRequest,
    FileTextResponse,
    FindRequest,
    FindResponse,
    FoundChunkResponse,
    MetadataQuery,
    Pagination,
    ProjectId,
    ProjectListItem,
    ProjectListResponse,
    ProjectResponse,
    ProjectSettingsResponse,
    ProjectSettingsUpdateRequest,
    ProjectUsageResponse,
    TagListResponse,
    TagQuery,
    TagResponse,
    error_responses,
)
from ragolex.core.errors import (
    FileNotFound,
    MetadataInvalid,
    ProcessingFailed,
    ProjectNotFound,
    TagInvalid,
)
from ragolex.domain.file_metadata import MetadataError, clean_metadata
from ragolex.domain.models import FileRecord, Project
from ragolex.services.lookup_service import DEFAULT_READ_CHARACTERS, MAX_READ_CHARACTERS
from ragolex.services.tag_service import clean_tags

router = APIRouter(prefix="/api/v1/projects", tags=["projects"])

PaginationDep = Annotated[Pagination, Depends()]


def _file_response(record: FileRecord) -> FileResponse:
    return FileResponse(file_id=record.key, original_name=record.original_name,
                        content_type=record.content_type, size_bytes=record.size_bytes,
                        created_at=record.created_at, tags=list(record.tags),
                        chunking=record.chunking, metadata=dict(record.metadata))


@router.get("", dependencies=[READ], summary="List projects in name order")
async def list_projects(page: PaginationDep, service: ProjectServiceDep) -> ProjectListResponse:
    result = await service.list_projects(offset=page.offset, limit=page.limit)
    return ProjectListResponse(
        total=result.total, offset=result.offset, limit=result.limit,
        items=[ProjectListItem(name=project.name, created_at=project.created_at)
               for project in result.items])


@router.get("/{project_id}", dependencies=[READ],
            summary="Project details with file, chunk and index counts",
            responses=error_responses(ProjectNotFound))
async def get_project(project_id: ProjectId, service: ProjectServiceDep) -> ProjectResponse:
    summary = await service.get_summary(project_id)
    return ProjectResponse(name=summary.project.name, created_at=summary.project.created_at,
                           files_count=summary.files_count, chunks_count=summary.chunks_count,
                           embedded_chunks_count=summary.embedded_chunks_count,
                           chunking=summary.project.chunking)


@router.get("/{project_id}/settings", dependencies=[READ],
            summary="The project's settings: how its files are cut into chunks",
            responses=error_responses(ProjectNotFound))
async def get_settings(project_id: ProjectId, service: ProjectServiceDep) -> ProjectSettingsResponse:
    project = await service.get_settings(project_id)
    return ProjectSettingsResponse(chunking=project.chunking)


@router.patch("/{project_id}/settings", dependencies=[WRITE],
              summary="Change the project's settings",
              description="Only the fields sent change. The project is created if it does not "
                          "exist yet, so it can be set up before its first upload.")
async def update_settings(project_id: ProjectId, request: ProjectSettingsUpdateRequest,
                          service: ProjectServiceDep) -> ProjectSettingsResponse:
    project = await service.update_settings(project_id, chunking=request.chunking)
    return ProjectSettingsResponse(chunking=project.chunking)


def _assistant(project: Project) -> AssistantResponse:
    return AssistantResponse(name=project.assistant_name, instructions=project.instructions)


@router.get("/{project_id}/assistant", dependencies=[READ],
            summary="The project's assistant: its name and its owner's instructions",
            responses=error_responses(ProjectNotFound))
async def get_assistant(project_id: ProjectId, service: AssistantServiceDep) -> AssistantResponse:
    return _assistant(await service.get(project_id))


@router.patch("/{project_id}/assistant", dependencies=[ADMIN],
              summary="Change the project's assistant",
              description="Only the fields sent change; null or blank clears one. Answers "
                          "follow the instructions in the tone and style they set, but always "
                          "answer from the documents only, with citations.",
              responses=error_responses(ProjectNotFound))
async def update_assistant(project_id: ProjectId, request: AssistantUpdateRequest,
                           service: AssistantServiceDep) -> AssistantResponse:
    changes = request.model_dump(exclude_unset=True)
    if "name" in changes:
        changes["assistant_name"] = changes.pop("name")
    return _assistant(await service.update(project_id, changes))


@router.get("/{project_id}/usage", dependencies=[READ],
            summary="Token usage and cost of the project's answers",
            responses=error_responses(ProjectNotFound))
async def get_usage(project_id: ProjectId, service: ProjectServiceDep) -> ProjectUsageResponse:
    totals = await service.get_usage(project_id)
    return ProjectUsageResponse(answers=totals.answers, answered=totals.answered,
                                input_tokens=totals.input_tokens,
                                output_tokens=totals.output_tokens, cost_usd=totals.cost_usd,
                                unpriced_answers=totals.unpriced_answers)


@router.get("/{project_id}/files", dependencies=[READ],
            summary="List a project's files in upload order",
            responses=error_responses(ProjectNotFound, TagInvalid, MetadataInvalid))
async def list_files(project_id: ProjectId, page: PaginationDep,
                     service: ProjectServiceDep, tag: TagQuery = None,
                     metadata: MetadataQuery = None) -> FileListResponse:
    tag = clean_tags([tag])[0] if tag is not None else None
    result = await service.list_files(project_id, offset=page.offset, limit=page.limit, tag=tag,
                                      metadata=_metadata_query(metadata))
    return FileListResponse(total=result.total, offset=result.offset, limit=result.limit,
                            items=[_file_response(record) for record in result.items])


@router.put("/{project_id}/files/{file_id}/tags", dependencies=[WRITE],
            summary="Replace a file's tags",
            description="Tags group files into collections: searches, answers and widgets "
                        "can be limited to files with some tags.",
            responses=error_responses(ProjectNotFound, FileNotFound))
async def set_file_tags(project_id: ProjectId, file_id: FileIdPath, request: FileTagsRequest,
                        service: TagServiceDep) -> FileResponse:
    return _file_response(await service.set_file_tags(project_id, file_id, request.tags))


@router.put("/{project_id}/files/{file_id}/metadata", dependencies=[WRITE],
            summary="Replace a file's metadata",
            description="Its chunks carry the new metadata at once, so searches filtering on "
                        "it see the change without processing the file again.",
            responses=error_responses(ProjectNotFound, FileNotFound))
async def set_file_metadata(project_id: ProjectId, file_id: FileIdPath,
                            request: FileMetadataRequest,
                            service: ProjectServiceDep) -> FileResponse:
    return _file_response(await service.set_file_metadata(project_id, file_id, request.metadata))


@router.get("/{project_id}/files/{file_id}/text", dependencies=[READ],
            summary="Read a file's text, a part at a time",
            description="Text files (Markdown, plain text, code, HTML) as they are stored; PDFs "
                        "and Word documents as the text read from them. Read on from "
                        "next_offset until it is null. Needs no embedding model.",
            responses=error_responses(ProjectNotFound, FileNotFound, ProcessingFailed))
async def read_file_text(
        project_id: ProjectId, file_id: FileIdPath, service: LookupServiceDep,
        offset: Annotated[int, Query(ge=0, description="The first character to return.")] = 0,
        limit: Annotated[int, Query(ge=1, le=MAX_READ_CHARACTERS,
                                    description="Most characters to return.")]
        = DEFAULT_READ_CHARACTERS) -> FileTextResponse:
    part = await service.read_file(project_id, file_id, offset=offset, limit=limit)
    return FileTextResponse(file_id=part.record.key, text=part.text, offset=part.offset,
                            total_characters=part.total, next_offset=part.next_offset)


@router.post("/{project_id}/find", dependencies=[READ],
             summary="Find files or chunks exactly: by metadata, or by a word in their text",
             description="An exact lookup, unlike search: {\"metadata\": {\"row_key\": "
                         "\"U544\"}} finds the table row of decision U544, {\"text\": \"O-128\"} "
                         "every passage that names card O-128. Needs no embedding model.",
             responses=error_responses(ProjectNotFound))
async def find(project_id: ProjectId, request: FindRequest,
               service: LookupServiceDep) -> FindResponse:
    if request.target == "files":
        files = await service.find_files(project_id, metadata=request.metadata or {},
                                         limit=request.limit)
        return FindResponse(files=[_file_response(record) for record in files], chunks=[])
    found = await service.find_chunks(project_id, metadata=request.metadata,
                                      token=request.text, limit=request.limit)
    return FindResponse(files=[], chunks=[
        FoundChunkResponse(file_id=hit.file_key, chunk_index=hit.chunk.index,
                           text=hit.chunk.text, metadata=hit.chunk.metadata) for hit in found])


def _metadata_query(value: str | None) -> dict[str, Any] | None:
    """The ?metadata= JSON object, checked like file metadata."""
    if value is None or not value.strip():
        return None
    try:
        return clean_metadata(value)
    except MetadataError as exc:
        raise MetadataInvalid(str(exc)) from exc


@router.get("/{project_id}/tags", dependencies=[READ],
            summary="List a project's tags by name, with how many files have each",
            responses=error_responses(ProjectNotFound))
async def list_tags(project_id: ProjectId, service: TagServiceDep) -> TagListResponse:
    return TagListResponse(items=[TagResponse(tag=count.tag, files=count.files)
                                  for count in await service.list_tags(project_id)])


@router.get("/{project_id}/files/{file_id}/chunks", dependencies=[READ],
            summary="List a file's chunks in order",
            responses=error_responses(ProjectNotFound, FileNotFound))
async def list_chunks(project_id: ProjectId, file_id: FileIdPath, page: PaginationDep,
                      service: ProjectServiceDep) -> ChunkListResponse:
    result = await service.list_chunks(project_id, file_id, offset=page.offset, limit=page.limit)
    return ChunkListResponse(
        total=result.total, offset=result.offset, limit=result.limit,
        items=[ChunkResponse(chunk_index=chunk.index, text=chunk.text, metadata=chunk.metadata)
               for chunk in result.items])


@router.delete("/{project_id}", dependencies=[WRITE], status_code=status.HTTP_204_NO_CONTENT,
               summary="Delete a project with all its files, chunks, answers and conversations",
               responses=error_responses(ProjectNotFound))
async def delete_project(project_id: ProjectId, service: DeletionServiceDep) -> Response:
    await service.delete_project(project_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/{project_id}/files/{file_id}", dependencies=[WRITE],
               status_code=status.HTTP_204_NO_CONTENT,
               summary="Delete a file with its chunks",
               description="Answers that cited the file keep their copy of the cited text.",
               responses=error_responses(ProjectNotFound, FileNotFound))
async def delete_file(project_id: ProjectId, file_id: FileIdPath,
                      service: DeletionServiceDep) -> Response:
    await service.delete_file(project_id, file_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
