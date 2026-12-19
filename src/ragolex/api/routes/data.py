from typing import Annotated, Any

from fastapi import APIRouter, Form, UploadFile

from ragolex.api.dependencies import WRITE, ProcessingServiceDep, UploadServiceDep
from ragolex.api.schemas import (
    CHUNKING_DESCRIPTION,
    METADATA_DESCRIPTION,
    TAGS_DESCRIPTION,
    ChunkingMode,
    ProcessRequest,
    ProcessResponse,
    ProjectId,
    UploadResponse,
    error_responses,
)
from ragolex.core.errors import (
    FileNotFound,
    FileTooLarge,
    MetadataInvalid,
    NoTextExtracted,
    OcrFailed,
    ProcessingFailed,
    TagInvalid,
    UnsupportedFileType,
    UploadFailed,
)
from ragolex.domain.file_metadata import MetadataError, clean_metadata
from ragolex.domain.signals import ResponseSignal
from ragolex.services.tag_service import split_tags

router = APIRouter(prefix="/api/v1/data", tags=["data"], dependencies=[WRITE])


def _metadata(value: str | None) -> dict[str, Any] | None:
    if value is None or not value.strip():
        return None
    try:
        return clean_metadata(value)
    except MetadataError as exc:
        raise MetadataInvalid(str(exc)) from exc


@router.post(
    "/upload/{project_id}",
    summary="Upload a file into a project",
    description="Content the project already has is not stored again: the response then has "
                "signal `file_already_uploaded` and the existing file's id, so uploading "
                "the same files again is safe; a duplicate gains the tags it did not have.",
    responses=error_responses(UnsupportedFileType, FileTooLarge, TagInvalid, MetadataInvalid,
                              UploadFailed),
)
async def upload_data(
    project_id: ProjectId, file: UploadFile, upload_service: UploadServiceDep,
    tags: Annotated[str | None, Form(max_length=1000,
                                     description="Comma-separated. " + TAGS_DESCRIPTION)] = None,
    chunking: Annotated[ChunkingMode | None, Form(
        description=CHUNKING_DESCRIPTION + " The new file's own mode; leave it out to follow "
                    "the project's.")] = None,
    metadata: Annotated[str | None, Form(
        max_length=16_384, description="A JSON object. " + METADATA_DESCRIPTION + " Given for "
                                       "content the project has already, it replaces that "
                                       "file's metadata.")] = None,
) -> UploadResponse:
    upload = await upload_service.save(
        project_name=project_id,
        filename=file.filename or "",
        content_type=file.content_type,
        stream=file,
        declared_size=file.size,
        tags=split_tags(tags),
        chunking=chunking,
        metadata=_metadata(metadata),
    )
    signal = (ResponseSignal.FILE_ALREADY_UPLOADED if upload.duplicate
              else ResponseSignal.FILE_UPLOAD_SUCCESS)
    return UploadResponse(signal=signal, file_id=upload.file_id)


@router.post(
    "/process/{project_id}",
    summary="Split an uploaded file into chunks and store them",
    description="Processing a file again replaces its previous chunks. "
                "Read the chunks with GET /api/v1/projects/{project_id}/files/{file_id}/chunks.",
    responses=error_responses(FileNotFound, UnsupportedFileType, NoTextExtracted, ProcessingFailed,
                              OcrFailed),
)
async def process_data(project_id: ProjectId, request: ProcessRequest,
                       processing_service: ProcessingServiceDep) -> ProcessResponse:
    chunks_count = await processing_service.process(
        project_name=project_id,
        file_key=request.file_id,
        chunk_size=request.chunk_size,
        overlap_size=request.overlap_size,
        chunking=request.chunking,
    )
    return ProcessResponse(
        signal=ResponseSignal.PROCESSING_SUCCESS,
        file_id=request.file_id,
        chunks_count=chunks_count,
    )
