"""Request and response models, and the shared ID types used by routes."""

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import Path, Query
from pydantic import (
    AfterValidator,
    AnyHttpUrl,
    BaseModel,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from ragolex.connectors.github import parse_repository
from ragolex.connectors.google_drive import folder_id
from ragolex.connectors.notion import is_notion_url
from ragolex.core.errors import AppError
from ragolex.domain.chunking import (
    DEFAULT_CHUNK_SIZE,
    DEFAULT_OVERLAP_SIZE,
    ChunkingMode,
)
from ragolex.domain.file_metadata import MetadataError, clean_metadata
from ragolex.domain.globs import MAX_PATTERN_LENGTH, MAX_PATTERNS
from ragolex.domain.globs import check as check_patterns
from ragolex.domain.models import ReviewGrade, SearchFilters
from ragolex.domain.signals import ResponseSignal
from ragolex.domain.tags import MAX_TAGS_PER_FILE, normalize_tags

ProjectId = Annotated[str, Path(
    pattern=r"^[A-Za-z0-9_-]{1,64}$",
    description="Project name: letters, digits, '_' and '-' (1-64 characters).",
)]

FILE_ID_PATTERN = r"^[\w.]+$"
FILE_ID_DESCRIPTION = "The file_id returned by the upload endpoint."
# What the docs show for a file_id, so it looks like one the upload returned.
FILE_ID_EXAMPLE = "a16q20nzrtvj_notes.txt"
QUESTION_EXAMPLE = "What do my notes say about overlap?"

FileId = Annotated[str, Field(pattern=FILE_ID_PATTERN, max_length=255,
                              description=FILE_ID_DESCRIPTION, examples=[FILE_ID_EXAMPLE])]
FileIdPath = Annotated[str, Path(pattern=FILE_ID_PATTERN, max_length=255,
                                 description=FILE_ID_DESCRIPTION)]

TAGS_DESCRIPTION = ("Tags: letters, digits and hyphens, up to 32 characters each; they are "
                    "lowercased, with spaces and underscores turned into hyphens.")
# Normalized like stored tags, so "Release Notes" finds files tagged release-notes.
Tags = Annotated[list[str], AfterValidator(lambda tags: list(normalize_tags(tags))),
                 Field(max_length=MAX_TAGS_PER_FILE, description=TAGS_DESCRIPTION,
                       examples=[["guides", "v2"]])]
TagQuery = Annotated[str | None, Query(max_length=64, description="Only files with this tag.")]
MetadataQuery = Annotated[str | None, Query(
    max_length=2000, description="Only files whose metadata has these values: a JSON object, "
                                 "e.g. {\"kind\": \"decision\"}.")]


@dataclass
class Pagination:
    """Shared offset/limit query parameters for list endpoints."""

    offset: Annotated[int, Query(ge=0, description="Items to skip.")] = 0
    limit: Annotated[int, Query(ge=1, le=100, description="Items to return (1-100).")] = 20


def signal_field(signal: ResponseSignal, **kwargs: Any) -> Any:
    """A response's ``signal`` field, shown in the docs with the signal it carries."""
    return Field(examples=[signal.value], **kwargs)


class ErrorResponse(BaseModel):
    signal: ResponseSignal


def error_responses(*errors: type[AppError]) -> dict[int | str, dict[str, Any]]:
    """OpenAPI entries for the errors a route can raise, grouped by status.

    Each signal is a named example, so the docs show the real error bodies.
    """
    signals: dict[int, list[str]] = {}
    for error in errors:
        signals.setdefault(int(error.status_code), []).append(error.signal.value)
    return {
        status: {
            "model": ErrorResponse,
            "description": "Signal: " + ", ".join(f"`{signal}`" for signal in status_signals),
            "content": {"application/json": {"examples": {
                signal: {"value": {"signal": signal}} for signal in status_signals}}},
        }
        for status, status_signals in signals.items()
    }


class HealthResponse(BaseModel):
    status: Literal["ok", "unavailable"]
    database: Literal["ok", "unavailable"]


class WelcomeResponse(BaseModel):
    message: str
    app_name: str
    app_version: str


class UploadResponse(BaseModel):
    signal: ResponseSignal = signal_field(ResponseSignal.FILE_UPLOAD_SUCCESS)
    file_id: str = Field(examples=[FILE_ID_EXAMPLE])


METADATA_DESCRIPTION = (
    "What the file is, as a flat JSON object of text, numbers, true, false or null: e.g. "
    "{\"id\": \"U544\", \"kind\": \"decision\", \"status\": \"active\"}. At most 32 keys "
    "(letters, digits, _ - and ., starting with a letter), 8 KB in all. Its chunks carry it "
    "too, so searches can filter on it (filters.metadata). Keys Ragolex sets on chunks "
    "(source, section, page, title, language, ocr, record, row_key, context, part) are "
    "refused.")
CHUNKING_DESCRIPTION = (
    "How files are cut into chunks. `size`: filled up to chunk_size. `structure`: Markdown "
    "at its headings and into whole records: every table row a chunk of its own (with the "
    "table's header row), every list item whole, never a record cut in two; each chunk's "
    "heading path is embedded with it. Other file types are cut by size in either mode.")


class ProcessRequest(BaseModel):
    file_id: FileId
    chunk_size: int = Field(default=DEFAULT_CHUNK_SIZE, gt=0, le=100_000,
                            description="Maximum chunk length in characters, overlap included.")
    overlap_size: int = Field(default=DEFAULT_OVERLAP_SIZE, ge=0,
                              description="Characters of preceding text repeated at the start of each chunk.")
    chunking: ChunkingMode | None = Field(
        default=None, description=CHUNKING_DESCRIPTION + " Sets the file's own mode, kept "
                                  "for later processing; leave it out to keep the file's "
                                  "mode, or its project's.")

    @model_validator(mode="after")
    def check_overlap_smaller_than_chunk(self):
        if self.overlap_size >= self.chunk_size:
            raise ValueError("overlap_size must be smaller than chunk_size")
        return self


class ProcessResponse(BaseModel):
    signal: ResponseSignal = signal_field(ResponseSignal.PROCESSING_SUCCESS)
    file_id: str = Field(examples=[FILE_ID_EXAMPLE])
    chunks_count: int


class IndexRequest(BaseModel):
    file_id: FileId | None = Field(default=None,
                                   description="Index only this file; omit for the whole project.")


class IndexResponse(BaseModel):
    signal: ResponseSignal = signal_field(ResponseSignal.INDEXING_SUCCESS)
    embedded_count: int = Field(description="Chunks embedded by this request.")
    chunks_count: int = Field(description="All chunks of the project, or of the file.")


class SearchFiltersRequest(BaseModel):
    """Narrows the chunks searched; leave a field out not to narrow by it."""

    file_ids: list[FileId] = Field(default_factory=list, max_length=100,
                                   description="Only these files of the project.")
    tags: Tags = Field(default_factory=list,
                       description="Only files with at least one of these tags.")
    page_from: int | None = Field(default=None, ge=1,
                                  description="Only pages from this one on; leaves out chunks "
                                              "without a page (not from a PDF).")
    page_to: int | None = Field(default=None, ge=1, description="Only pages up to this one.")
    uploaded_after: datetime | None = Field(default=None,
                                            description="Only files uploaded at or after this.")
    uploaded_before: datetime | None = Field(default=None,
                                             description="Only files uploaded before this.")
    metadata: dict[str, str | int | float | bool] | None = Field(
        default=None, max_length=10,
        description="Only chunks whose metadata has these values, e.g. {\"page\": 3}.")
    max_per_file: int | None = Field(default=None, ge=1, le=50,
                                     description="At most this many results from one file.")
    exclude_status: list[Annotated[str, Field(max_length=64)]] | None = Field(
        default=None, max_length=20,
        description="Leave out chunks whose metadata status is one of these, whatever its "
                    "case, e.g. [\"superseded\"]; [] leaves none out. Left out: the server's "
                    "SEARCH_EXCLUDE_STATUSES.")
    demote_status: list[Annotated[str, Field(max_length=64)]] | None = Field(
        default=None, max_length=20,
        description="Rank chunks whose metadata status is one of these lower, whatever its "
                    "case, e.g. [\"superseded\", \"done\"]; [] demotes none. Left out: the "
                    "server's SEARCH_DEMOTE_STATUSES.")

    @model_validator(mode="after")
    def check_ranges(self) -> "SearchFiltersRequest":
        if self.page_from and self.page_to and self.page_from > self.page_to:
            raise ValueError("page_from must not be after page_to")
        if (self.uploaded_after and self.uploaded_before
                and self.uploaded_after >= self.uploaded_before):
            raise ValueError("uploaded_after must be before uploaded_before")
        return self

    def to_filters(self) -> SearchFilters:
        return SearchFilters(file_keys=tuple(self.file_ids), tags=tuple(self.tags),
                             page_from=self.page_from,
                             page_to=self.page_to, uploaded_after=self.uploaded_after,
                             uploaded_before=self.uploaded_before, metadata=self.metadata,
                             max_per_file=self.max_per_file,
                             exclude_statuses=None if self.exclude_status is None
                             else tuple(self.exclude_status),
                             demote_statuses=None if self.demote_status is None
                             else tuple(self.demote_status))


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000, description="The question or search text.",
                       examples=[QUESTION_EXAMPLE])
    top_k: int = Field(default=5, ge=1, le=50, description="Maximum number of results.")
    min_score: float | None = Field(default=None, ge=-1, le=1,
                                    description="Leave out results scoring below this.")
    filters: SearchFiltersRequest | None = None

    @field_validator("query")
    @classmethod
    def query_must_contain_text(cls, query: str) -> str:
        if not query.strip():
            raise ValueError("query must not be blank")
        return query


class SearchResult(BaseModel):
    file_id: str
    chunk_index: int
    score: float = Field(description="Cosine similarity to the query: 1 is the best match.")
    text: str
    metadata: dict[str, Any]


class SearchResponse(BaseModel):
    signal: ResponseSignal = signal_field(ResponseSignal.SEARCH_SUCCESS)
    results: list[SearchResult]


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000, description="The question to answer.",
                          examples=[QUESTION_EXAMPLE])
    top_k: int = Field(default=5, ge=1, le=20, description="Most chunks to answer from.")
    min_score: float | None = Field(
        default=None, ge=-1, le=1,
        description="Leave out chunks scoring below this; omit for the server's ANSWER_MIN_SCORE.")
    conversation_id: UUID | None = Field(
        default=None,
        description="Answer as a follow-up in this conversation, and add the question and the "
                    "answer to it. Omit for a question on its own.")
    filters: SearchFiltersRequest | None = Field(
        default=None, description="Answer only from the chunks these filters leave.")
    research: bool = Field(
        default=False,
        description="Research mode, for questions with several parts: the model plans the "
                    "searches, and reviews what they found, searching again for what is still "
                    "missing. Slower, and each step is a model call that counts in `usage`.")
    max_steps: int = Field(
        default=3, ge=1, le=5,
        description="In research mode, the most planning and review steps; the server's "
                    "RESEARCH_MAX_STEPS caps it.")

    @field_validator("question")
    @classmethod
    def question_must_contain_text(cls, question: str) -> str:
        if not question.strip():
            raise ValueError("question must not be blank")
        return question

    @property
    def research_steps(self) -> int:
        """The steps research mode may take; 0 without it."""
        return self.max_steps if self.research else 0


class SearchStepResponse(BaseModel):
    query: str = Field(description="What was searched for.")
    results: int = Field(description="How many chunks the search found.")


class CitationResponse(BaseModel):
    number: int = Field(description="The [n] marker that cites this source in the answer.")
    file_id: str
    chunk_index: int
    page: int | None = Field(description="Page number for PDFs, starting at 1; null otherwise.")
    section: str | None = Field(default=None, description=(
        "The headings above the passage in Markdown, HTML and Word files, "
        "e.g. \"Setup > Install\"; the function or class in source code, e.g. "
        "\"Parser.parse\"; null otherwise."))
    score: float = Field(description="Cosine similarity to the question: 1 is the best match.")
    text: str
    date: str | None = Field(default=None, description=(
        "The source's date, from its metadata (\"date\"), when it has one; answers name it "
        "so a reader can tell new from old."))
    row_key: str | None = Field(default=None, description=(
        "The table row the passage is, by its first cell (e.g. \"U544\"), with structure "
        "chunking; null otherwise."))
    location: str | None = Field(default=None, description=(
        "Where to open the source: its file id, then its heading path, table row and page as "
        "far as known, e.g. \"a16q20nzrtvj_decisions.md > Log > 2026 > row U544\"."))


class UsageResponse(BaseModel):
    input_tokens: int | None = Field(description="Prompt tokens; 0 when the model was not called, "
                                                 "null when the provider did not report them.")
    output_tokens: int | None = Field(description="Tokens the model wrote, as for input_tokens.")
    cost_usd: float | None = Field(description="US dollars; null when the usage or the model's "
                                               "prices (LLM_*_PRICE_PER_MILLION) are unknown.")


class AskResponse(BaseModel):
    signal: ResponseSignal = signal_field(
        ResponseSignal.ANSWER_SUCCESS, description="`answer_success`, or `no_answer` when the documents do not answer the question.")
    answer: str | None = Field(description="The answer with [n] citation markers; null for `no_answer`.")
    citations: list[CitationResponse] = Field(description="The sources the answer cites, in order of first citation.")
    prompt_version: str = Field(description="The prompt that produced the answer, e.g. `answer-v1`.")
    usage: UsageResponse = Field(description="Tokens and cost of this answer, including the "
                                             "rewriting of a follow-up question.")
    conversation_id: str | None = Field(
        default=None, description="The conversation the question was asked in, if any.")
    search_question: str | None = Field(
        default=None, description="In a conversation: the standalone question the sources were "
                                  "searched with, when the follow-up had to be rewritten.")
    message_id: int | None = Field(
        default=None, description="In a conversation: the answer's message, to rate it with "
                                  "PUT .../messages/{message_id}/feedback.")
    research: list[SearchStepResponse] | None = Field(
        default=None, description="In research mode: the searches made, in order; null otherwise.")


class ProjectResponse(BaseModel):
    name: str
    created_at: datetime
    files_count: int
    chunks_count: int
    embedded_chunks_count: int = Field(
        description="Chunks that are indexed for search; equals chunks_count when the index is complete.")
    chunking: ChunkingMode = Field(default="size", description=CHUNKING_DESCRIPTION)


class ProjectSettingsResponse(BaseModel):
    chunking: ChunkingMode = Field(description=CHUNKING_DESCRIPTION)


class ProjectSettingsUpdateRequest(BaseModel):
    """Only the fields sent are changed."""

    chunking: ChunkingMode | None = Field(
        default=None, description=CHUNKING_DESCRIPTION + " Applies to files processed from "
                                  "now on; process a file again to cut it the new way.")


class ProjectListItem(BaseModel):
    name: str
    created_at: datetime


class ProjectListResponse(BaseModel):
    total: int
    offset: int
    limit: int
    items: list[ProjectListItem]


class ProjectUsageResponse(BaseModel):
    answers: int = Field(description="Questions asked, streamed or not.")
    answered: int = Field(description="Of those, how many got an answer rather than `no_answer`.")
    input_tokens: int = Field(description="Prompt tokens of all answers that reported usage.")
    output_tokens: int = Field(description="Tokens the model wrote, likewise.")
    cost_usd: float = Field(description="US dollars of all answers with a known cost.")
    unpriced_answers: int = Field(description="Model calls whose cost is unknown and not "
                                              "included in cost_usd.")


class FileResponse(BaseModel):
    file_id: str
    original_name: str
    content_type: str
    size_bytes: int
    created_at: datetime
    tags: list[str] = Field(description="The file's tags, in the order given.")
    chunking: ChunkingMode | None = Field(
        default=None, description="The file's own chunking mode; null follows its project's.")
    metadata: dict[str, Any] = Field(
        default_factory=dict, description=METADATA_DESCRIPTION)


ASSISTANT_NAME_DESCRIPTION = "The name the assistant goes by in its answers; null for none."
INSTRUCTIONS_DESCRIPTION = (
    "The project owner's instructions on tone, style and what to say, given to the model "
    "with every answer, below its rules: they cannot make it answer beyond the documents. "
    "Null for none.")


class AssistantResponse(BaseModel):
    name: str | None = Field(description=ASSISTANT_NAME_DESCRIPTION)
    instructions: str | None = Field(description=INSTRUCTIONS_DESCRIPTION)


class AssistantUpdateRequest(BaseModel):
    """Only the fields sent are changed."""

    name: str | None = Field(default=None, max_length=60, description=ASSISTANT_NAME_DESCRIPTION,
                             examples=["Ada"])
    instructions: str | None = Field(
        default=None, max_length=4000, description=INSTRUCTIONS_DESCRIPTION,
        examples=["Be warm and brief. Address the reader as 'you'. When the documents do not "
                  "cover a question, suggest writing to hr@example.com."])


class FileMetadataRequest(BaseModel):
    metadata: dict[str, Any] = Field(
        description="The file's metadata from now on; {} removes it. " + METADATA_DESCRIPTION,
        examples=[{"id": "U544", "kind": "decision", "status": "active", "date": "2026-11-02"}])

    @field_validator("metadata")
    @classmethod
    def check_metadata(cls, value: dict[str, Any]) -> dict[str, Any]:
        try:
            return clean_metadata(value)
        except MetadataError as exc:
            raise ValueError(str(exc)) from exc


class FileTagsRequest(BaseModel):
    tags: Tags = Field(description="The file's tags from now on; [] removes them all.")


class TagResponse(BaseModel):
    tag: str
    files: int = Field(description="How many of the project's files have it.")


class TagListResponse(BaseModel):
    items: list[TagResponse]


class FileListResponse(BaseModel):
    total: int
    offset: int
    limit: int
    items: list[FileResponse]


class ChunkResponse(BaseModel):
    chunk_index: int
    text: str
    metadata: dict[str, Any]


class ChunkListResponse(BaseModel):
    total: int
    offset: int
    limit: int
    items: list[ChunkResponse]


class FileTextResponse(BaseModel):
    file_id: str
    text: str = Field(description="The file's text from offset on, at most limit characters.")
    offset: int = Field(description="Where this text starts, in characters.")
    total_characters: int = Field(description="The length of the file's whole text.")
    next_offset: int | None = Field(
        description="The offset to read the rest from; null when this reached the end.")


MetadataValues = dict[str, str | int | float | bool]


class FindRequest(BaseModel):
    """Give metadata, text, or both; what is found has all of them."""

    metadata: MetadataValues | None = Field(
        default=None, max_length=10,
        description="Values the metadata must have: a file's own (e.g. {\"id\": \"U544\"}) "
                    "or, for chunks, the chunk's too (e.g. {\"row_key\": \"U544\"}).",
        examples=[{"id": "U544"}])
    text: str | None = Field(
        default=None, min_length=1, max_length=200,
        description="A word or id the chunk's text must contain as a whole word, ignoring "
                    "case: \"U544\" does not match \"U5440\". Not for files.")
    target: Literal["chunks", "files"] = Field(
        default="chunks", description="Find chunks (passages), or whole files by their metadata.")
    limit: int = Field(default=20, ge=1, le=100, description="Most results to return.")

    @model_validator(mode="after")
    def check_something_to_find(self) -> "FindRequest":
        if not self.metadata and not self.text:
            raise ValueError("give metadata, text, or both")
        if self.target == "files" and self.text:
            raise ValueError("files are found by their metadata only; leave out text")
        return self


class FoundChunkResponse(ChunkResponse):
    file_id: str


class FindResponse(BaseModel):
    files: list[FileResponse] = Field(description="With target files: the files found.")
    chunks: list[FoundChunkResponse] = Field(description="With target chunks: the chunks found.")


ConversationIdPath = Annotated[UUID, Path(description="The conversation's id.")]
MessageIdPath = Annotated[int, Path(ge=1, description="The answer's message id.")]


class ConversationCreateRequest(BaseModel):
    title: str | None = Field(default=None, max_length=200,
                              description="Omit to title it after the first question.")


class ConversationResponse(BaseModel):
    id: str
    title: str | None = Field(description="Null until the first question.")
    created_at: datetime
    updated_at: datetime = Field(description="When the last question was answered.")
    widget_id: str | None = Field(
        default=None, description="The chat widget a visitor started it in; null otherwise.")


class ConversationListResponse(BaseModel):
    total: int
    offset: int
    limit: int
    items: list[ConversationResponse]


class FeedbackRequest(BaseModel):
    rating: Literal["up", "down"] = Field(description="Thumbs up or down.")
    comment: str | None = Field(default=None, max_length=1000,
                                description="What was good or wrong, in a few words.")


class FeedbackResponse(BaseModel):
    rating: Literal["up", "down"]
    comment: str | None
    created_at: datetime


class MessageResponse(BaseModel):
    id: int
    role: Literal["user", "assistant"]
    content: str | None = Field(description="Null for an answer when the documents did not answer.")
    citations: list[CitationResponse] = Field(description="The sources an answer cited.")
    prompt_version: str | None
    search_question: str | None = Field(
        description="The standalone question an answer was searched with, when rewritten.")
    created_at: datetime
    feedback: FeedbackResponse | None = Field(default=None, description="An answer's rating, if any.")


class RatedAnswerResponse(BaseModel):
    conversation_id: str
    message_id: int
    question: str = Field(description="The question the answer answered.")
    answer: str | None = Field(description="Null when the documents did not answer.")
    citations: list[CitationResponse]
    feedback: FeedbackResponse


class FeedbackListResponse(BaseModel):
    up: int = Field(description="Answers rated thumbs up in the project.")
    down: int = Field(description="Answers rated thumbs down in the project.")
    total: int = Field(description="Rated answers matching the filter.")
    offset: int
    limit: int
    items: list[RatedAnswerResponse]


class ConversationDetailResponse(ConversationResponse):
    messages: list[MessageResponse] = Field(description="Questions and answers, oldest first.")


JobIdPath = Annotated[UUID, Path(description="The job's id.")]


class JobRequest(ProcessRequest):
    """The file to process and index, and how to split it."""


class JobResponse(BaseModel):
    id: str
    file_id: str
    status: Literal["queued", "running", "succeeded", "failed"] = Field(
        description="queued, then running, then succeeded or failed. A failure that may pass "
                    "(the embedding provider failing) queues the job again, until "
                    "`max_attempts`.")
    stage: Literal["processing", "indexing"] | None = Field(
        description="The step a running job is at; the last one it reached otherwise.")
    progress: float = Field(ge=0, le=1, description="Share of the chunks indexed, from 0 to 1.")
    chunks_count: int | None = Field(description="Chunks made, once the job succeeded.")
    attempts: int
    max_attempts: int
    chunk_size: int
    overlap_size: int
    error: str | None = Field(
        description="The signal of the last failure, e.g. `embedding_failed`; null after "
                    "success. A queued job with an error waits to try again.")
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class JobListResponse(BaseModel):
    total: int
    offset: int
    limit: int
    items: list[JobResponse]


WebhookIdPath = Annotated[UUID, Path(description="The webhook's id.")]
WebhookEvent = Literal["file.uploaded", "file.deleted", "job.succeeded", "job.failed",
                       "source.synced", "budget.alert"]


class WebhookRequest(BaseModel):
    url: AnyHttpUrl = Field(description="Where to POST events: an http or https URL.",
                            examples=["https://example.com/hooks/ragolex"])
    events: list[WebhookEvent] = Field(min_length=1, max_length=10,
                                       description="The events to send.")
    description: str | None = Field(default=None, max_length=200)

    @field_validator("url")
    @classmethod
    def check_length(cls, url: AnyHttpUrl) -> AnyHttpUrl:
        if len(str(url)) > 2000:
            raise ValueError("the URL is longer than 2000 characters")
        return url


class WebhookResponse(BaseModel):
    id: str
    url: str
    events: list[str]
    description: str | None
    created_at: datetime


class WebhookCreatedResponse(WebhookResponse):
    secret: str = Field(description="Signs every delivery; shown only now, so keep it.")


class WebhookListResponse(BaseModel):
    total: int
    offset: int
    limit: int
    items: list[WebhookResponse]


class DeliveryResponse(BaseModel):
    id: str = Field(description="Also sent as X-Ragolex-Delivery; the same on every attempt.")
    event: str
    status: Literal["pending", "delivered", "failed"]
    attempts: int
    response_status: int | None = Field(description="The receiver's HTTP status, last attempt.")
    error: str | None = Field(description="Why the last attempt failed, e.g. `HTTP 500` or "
                                          "`timed out`.")
    created_at: datetime
    next_attempt_at: datetime | None
    delivered_at: datetime | None
    payload: dict[str, Any] = Field(description="The body sent, without its `id`.")


class DeliveryListResponse(BaseModel):
    total: int
    offset: int
    limit: int
    items: list[DeliveryResponse]


KeyIdPath = Annotated[UUID, Path(description="The API key's id.")]
UserIdPath = Annotated[int, Path(ge=1, description="The member's user id.")]
DomainIdPath = Annotated[UUID, Path(description="The domain's id.")]
InvitationIdPath = Annotated[UUID, Path(description="The invitation's id.")]


class AuditActor(BaseModel):
    key_id: str
    name: str | None = Field(description="The key's name; null once the key is gone.")


class AuditUser(BaseModel):
    id: int
    email: str | None = Field(description="The user's email; null once the account is gone.")


class AuditEventResponse(BaseModel):
    id: int
    action: str = Field(examples=["api_key.created"],
                        description="What was done, as `<thing>.<what happened>`.")
    target: str | None = Field(description="What it was done to: an id or a name.")
    details: dict[str, Any] = Field(description="The action's particulars, e.g. a new key's "
                                                "name and scopes. Never a secret.")
    actor: AuditActor | None = Field(description="The API key that did it; null for the "
                                                 "server's operators (the command line, or "
                                                 "requests while authentication is off).")
    request_id: str | None = Field(description="The request it came from, as in the logs.")
    created_at: datetime
    user: AuditUser | None = Field(
        default=None, description="The signed-in user that did it; null for API keys and the "
                                  "server's operators.")


class AuditListResponse(BaseModel):
    total: int
    offset: int
    limit: int
    items: list[AuditEventResponse]


class ApiKeyRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100, description="What the key is for.")
    scopes: list[Literal["read", "write", "ask", "admin"]] = Field(
        min_length=1, description="read: list and search; write: upload, process, index and "
                                  "delete; ask: questions and conversations; admin: keys and "
                                  "webhooks.")


class ApiKeyResponse(BaseModel):
    id: str
    name: str
    prefix: str = Field(description="The start of the key, to recognise it.")
    scopes: list[str]
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None


class ApiKeyCreatedResponse(ApiKeyResponse):
    key: str = Field(description="The key itself: shown only now, so keep it safe.")


class UserResponse(BaseModel):
    id: int
    email: str
    name: str


class MeResponse(BaseModel):
    tenant: str
    scopes: list[str]
    key_id: str | None = Field(description="The API key used; null for a signed-in user and "
                                           "when authentication is off.")
    auth_enabled: bool
    user: UserResponse | None = Field(
        default=None, description="The signed-in user; null for API keys and when "
                                  "authentication is off.")
    role: Literal["owner", "admin", "editor", "viewer"] | None = Field(
        default=None, description="The signed-in user's role in the workspace.")


# Workspace (tenant) names a person can choose: lower case, digits, `-` and `_`.
WORKSPACE_NAME = r"^[a-z0-9][a-z0-9_-]{1,63}$"
# Enough to catch typos; whether the address works is up to its owner.
EMAIL = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class SignupRequest(BaseModel):
    email: str = Field(max_length=254, pattern=EMAIL, examples=["ada@example.com"])
    password: str = Field(min_length=10, max_length=128,
                          description="At least 10 characters. Only an Argon2 hash is stored.")
    name: str = Field(min_length=1, max_length=100, examples=["Ada Lovelace"])
    workspace: str = Field(pattern=WORKSPACE_NAME, examples=["acme"],
                           description="The new workspace's name: 2 to 64 lower-case letters, "
                                       "digits, `-` and `_`. You become its owner.")


SsoRole = Literal["admin", "editor", "viewer"]
SsoProtocol = Literal["oidc", "saml"]


class SsoSettingsRequest(BaseModel):
    protocol: SsoProtocol = Field(
        default="oidc", description="`oidc` (OpenID Connect) or `saml` (SAML 2.0).")
    issuer: str = Field(max_length=500,
                        description="OpenID Connect: the identity provider's issuer URL, whose "
                                    "`/.well-known/openid-configuration` is read. SAML: its "
                                    "entity ID, which its assertions name as their issuer.",
                        examples=["https://login.microsoftonline.com/<tenant id>/v2.0"])
    client_id: str | None = Field(default=None, min_length=1, max_length=255,
                                  description="OpenID Connect only, and needed there.")
    client_secret: str | None = Field(
        default=None, min_length=1, max_length=1000,
        description="OpenID Connect: needed the first time; leave it out to keep the one "
                    "already set. Stored encrypted and never returned.")
    sso_url: str | None = Field(
        default=None, max_length=2000, pattern=r"^https?://\S+$",
        description="SAML only, and needed there: the identity provider's sign-in URL "
                    "(its single sign-on service, HTTP-Redirect binding).")
    certificate: str | None = Field(
        default=None, min_length=1, max_length=20000,
        description="SAML: the identity provider's signing certificate, as PEM or the base64 "
                    "in its metadata. Needed the first time; leave it out to keep it.")
    default_role: SsoRole = Field(default="viewer",
                                  description="The role of people added by their first sign-in.")
    enabled: bool = True
    required: bool = Field(
        default=False,
        description="Members other than owners sign in only through the provider: not with a "
                    "password, nor by invitation. Only an owner changes it, and it needs a "
                    "verified domain.")

    @model_validator(mode="after")
    def _protocol_fields(self) -> "SsoSettingsRequest":
        if not re.fullmatch(r"\S+", self.issuer):
            raise ValueError("issuer must be one word, without spaces")
        if self.protocol == "oidc" and not re.match(r"https?://", self.issuer):
            raise ValueError("an OpenID Connect issuer is an http(s) URL")
        if self.protocol == "oidc" and not self.client_id:
            raise ValueError("OpenID Connect needs client_id")
        if self.protocol == "saml" and not self.sso_url:
            raise ValueError("SAML needs sso_url")
        return self


class SsoProviderResponse(BaseModel):
    protocol: SsoProtocol
    issuer: str = Field(description="The OpenID Connect issuer, or the SAML entity ID.")
    client_id: str = Field(description="OpenID Connect's; empty for SAML.")
    sso_url: str | None = Field(description="SAML's sign-in URL; null for OpenID Connect.")
    certificate_expires_at: datetime | None = Field(
        description="When SAML's signing certificate expires; null for OpenID Connect.")
    default_role: SsoRole
    enabled: bool
    required: bool
    created_at: datetime
    updated_at: datetime


class SsoSettingsResponse(BaseModel):
    provider: SsoProviderResponse | None = Field(description="Null until one is set.")
    redirect_uri: str = Field(description="The redirect URI to register with the provider.")
    saml_entity_id: str = Field(
        description="For SAML: this server's entity ID (its metadata's address), the audience "
                    "the provider must name.")
    saml_acs_url: str = Field(
        description="For SAML: where the provider posts its responses (the assertion consumer "
                    "service URL).")
    email_domains: list[str] = Field(
        description="The workspace's verified domains: only emails on them sign in through "
                    "the provider. Add the company's email domain (`acme.com`) under domains "
                    "and prove it with its TXT record.")


class SsoDiscoverRequest(BaseModel):
    email: str = Field(max_length=254, pattern=EMAIL, examples=["ada@acme.com"])


class SsoDiscoverResponse(BaseModel):
    workspace: str
    start_url: str = Field(description="Open it in the browser, with `&next=<path>` for the "
                                       "page to open after signing in.")


class LoginRequest(BaseModel):
    email: str = Field(max_length=254, examples=["ada@example.com"])
    password: str = Field(min_length=1, max_length=128)


class WorkspaceRequest(BaseModel):
    workspace: str = Field(min_length=1, max_length=64, examples=["acme"])


class WorkspaceResponse(BaseModel):
    name: str
    role: Literal["owner", "admin", "editor", "viewer"]


class SessionResponse(BaseModel):
    user: UserResponse
    workspace: WorkspaceResponse = Field(description="The workspace the session works in.")
    workspaces: list[WorkspaceResponse] = Field(description="Every workspace the user is a "
                                                            "member of, by name.")
    expires_at: datetime = Field(description="When the sign-in ends.")


class DomainRequest(BaseModel):
    domain: str = Field(min_length=3, max_length=253, examples=["help.acme.com"],
                        description="A host name, without `https://` or a path.")


class DnsRecord(BaseModel):
    type: Literal["TXT", "CNAME"]
    name: str
    value: str


class DomainResponse(BaseModel):
    id: str
    domain: str
    verified: bool = Field(description="Whether its TXT record was found: only then does it "
                                       "serve the workspace.")
    created_at: datetime
    verified_at: datetime | None
    checked_at: datetime | None = Field(description="When its TXT record was last looked up.")
    records: list[DnsRecord] = Field(
        description="What to add at the domain's DNS provider: the TXT record that proves "
                    "it, and a CNAME that points it at this server.")


class SiteResponse(BaseModel):
    workspace: str | None = Field(description="The workspace whose own domain this is; null "
                                              "on the server's own domain.")
    accounts_enabled: bool = Field(description="Whether people sign in (`AUTH_ENABLED`).")
    signup_enabled: bool = Field(description="Whether people may sign up here: never on a "
                                             "workspace's own domain, where they are invited.")


MemberRoleField = Literal["owner", "admin", "editor", "viewer"]
PASSWORD_DESCRIPTION = "At least 10 characters. Only an Argon2 hash is stored."


class MemberResponse(BaseModel):
    id: int = Field(description="The user's id.")
    email: str
    name: str
    role: MemberRoleField
    joined_at: datetime
    last_login_at: datetime | None


class RoleRequest(BaseModel):
    role: MemberRoleField = Field(description="Only an owner makes someone an owner, or changes "
                                              "an owner's role.")


class InvitationRequest(BaseModel):
    email: str = Field(max_length=254, pattern=EMAIL, examples=["grace@example.com"])
    role: MemberRoleField = Field(examples=["editor"],
                                  description="Only an owner invites an owner.")


class InvitationResponse(BaseModel):
    id: str
    email: str
    role: MemberRoleField
    invited_by: UserResponse | None = Field(
        description="Who invited; null for an API key, or an account that is gone.")
    created_at: datetime
    expires_at: datetime = Field(description="The link works until then (a week).")


class InvitationCreatedResponse(InvitationResponse):
    link: str = Field(description="The link to send: shown only now, so copy it.")
    emailed: bool = Field(description="Whether the link is on its way by email too (the server "
                                      "has `SMTP_HOST` set).")


class InvitationTokenRequest(BaseModel):
    token: str = Field(min_length=1, max_length=128,
                       description="The part of the invitation link after `#`.")


class InvitationPreviewResponse(BaseModel):
    workspace: str
    email: str = Field(description="The address invited; it accepts as this account.")
    role: MemberRoleField
    invited_by: str | None = Field(description="The name of who invited, if a user.")
    expires_at: datetime
    has_account: bool = Field(description="Whether the email has an account: it signs in to "
                                          "accept. Without one, accepting makes it.")


class AcceptInvitationRequest(InvitationTokenRequest):
    name: str | None = Field(default=None, min_length=1, max_length=100,
                             description="For a new account; leave out when signed in.")
    password: str | None = Field(default=None, min_length=10, max_length=128,
                                 description="For a new account. " + PASSWORD_DESCRIPTION)


class PasswordResetRequest(BaseModel):
    email: str = Field(max_length=254, examples=["ada@example.com"])


class PasswordResetConfirmRequest(BaseModel):
    token: str = Field(min_length=1, max_length=128,
                       description="The part of the reset link after `#`.")
    password: str = Field(min_length=10, max_length=128, description=PASSWORD_DESCRIPTION)


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=10, max_length=128, description=PASSWORD_DESCRIPTION)


class Meter(BaseModel):
    used: int
    limit: int | None = Field(description="Null when unlimited.")


class TenantUsageResponse(BaseModel):
    tenant: str
    period_start: datetime = Field(description="Start of the calendar month (UTC) counted.")
    requests_per_minute: int | None = Field(description="The rate limit; null when unlimited.")
    answers: Meter = Field(description="Answers this month, and the monthly quota.")
    storage_bytes: Meter = Field(description="Bytes of files stored now, and the limit.")
    input_tokens: int = Field(description="Prompt tokens of this month's answers.")
    output_tokens: int
    cost_usd: float = Field(description="Known cost of this month's answers, in US dollars.")
    budget_usd: float | None = Field(
        default=None, description="The monthly budget, in US dollars; null when there is none. "
                                  "Asking is refused once `cost_usd` reaches it.")


class UsageTotalResponse(BaseModel):
    answers: int = Field(description="Questions asked, streamed or not.")
    input_tokens: int
    output_tokens: int
    cost_usd: float = Field(description="Known cost, in US dollars.")


class DayUsageResponse(UsageTotalResponse):
    day: date = Field(description="The day, in UTC.")


class ProjectShareResponse(UsageTotalResponse):
    project: str


class ModelShareResponse(UsageTotalResponse):
    model: str | None = Field(description="The language model; null for questions that "
                                          "matched no source, so no model was called.")


class UsageHistoryResponse(BaseModel):
    start: datetime = Field(description="Start of the first day counted (UTC).")
    days: list[DayUsageResponse] = Field(description="Every day, oldest first; days without "
                                                     "answers have zeros.")
    projects: list[ProjectShareResponse] = Field(description="Projects with answers in the "
                                                             "period, costliest first.")
    models: list[ModelShareResponse] = Field(description="Likewise, per model.")



WidgetIdPath = Annotated[str, Path(pattern=r"^wgt_[A-Za-z0-9_-]{22}$",
                                   description="The widget's id, from its script tag.")]
ACCENT = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$",
               description="The widget's colour, as #rrggbb; #2563eb when omitted.",
               examples=["#0f766e"])
WIDGET_NAME = Field(min_length=1, max_length=100,
                    description="Shown in the widget's header, e.g. the assistant's name.",
                    examples=["Handbook assistant"])
WELCOME = Field(default=None, max_length=500,
                description="The first message visitors see, before they ask.",
                examples=["Hi! Ask me anything about our employee handbook."])
ORIGINS = Field(min_length=1, max_length=20,
                description="The websites that may embed the widget, as origins such as "
                            "`https://example.com` (scheme, host and any port; no path), or "
                            "`*` for any website.",
                examples=[["https://example.com", "https://www.example.com"]])


LOGO = Field(default=None, max_length=2000,
             description="An https URL of an image shown in the widget's header (square, "
                         "at least 64 pixels); null for none.",
             examples=["https://example.com/logo.png"])


def _check_logo(url: str | None) -> str | None:
    """An https URL, so pages on https websites can show it; blank is none."""
    if url is None or not url.strip():
        return None
    parts = urlsplit(url.strip())
    if parts.scheme != "https" or not parts.netloc or any(c.isspace() for c in url.strip()):
        raise ValueError("logo_url must be an https URL")
    return url.strip()


def _check_origin_lengths(origins: list[str] | None) -> list[str] | None:
    if origins is not None and any(len(origin) > 255 for origin in origins):
        raise ValueError("an origin is longer than 255 characters")
    return origins


WIDGET_TAGS: Any = Field(default_factory=list, description="Answer only from files with any of these tags; [] for all files.")


class WidgetRequest(BaseModel):
    name: str = WIDGET_NAME
    welcome: str | None = WELCOME
    accent: str | None = ACCENT
    allowed_origins: list[str] = ORIGINS
    tags: Tags = WIDGET_TAGS
    logo_url: str | None = LOGO

    _origins = field_validator("allowed_origins")(_check_origin_lengths)
    _logo = field_validator("logo_url")(_check_logo)

    @field_validator("name")
    @classmethod
    def name_must_contain_text(cls, name: str) -> str:
        if not name.strip():
            raise ValueError("name must not be blank")
        return name


class WidgetUpdateRequest(BaseModel):
    """Only the fields sent are changed."""

    name: str | None = Field(default=None, min_length=1, max_length=100)
    welcome: str | None = WELCOME
    accent: str | None = ACCENT
    allowed_origins: list[str] | None = Field(default=None, min_length=1, max_length=20)
    tags: Tags | None = Field(default=None, description="Answer only from files with any of "
                                                        "these tags; [] or null for all files.")
    logo_url: str | None = LOGO

    _origins = field_validator("allowed_origins")(_check_origin_lengths)
    _logo = field_validator("logo_url")(_check_logo)

    @model_validator(mode="after")
    def required_fields_not_null(self) -> "WidgetUpdateRequest":
        for name in ("name", "allowed_origins"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        if self.name is not None and not self.name.strip():
            raise ValueError("name must not be blank")
        return self


class WidgetResponse(BaseModel):
    id: str = Field(description="Public: it goes in the script tag.")
    project: str
    name: str
    welcome: str | None
    accent: str
    allowed_origins: list[str]
    tags: list[str] = Field(description="Its answers come only from files with any of these; "
                                        "[] for all files.")
    logo_url: str | None = Field(description="The image in the widget's header, if any.")
    created_at: datetime


class WidgetListResponse(BaseModel):
    items: list[WidgetResponse]


BotIdPath = Annotated[str, Path(pattern=r"^bot_[A-Za-z0-9_-]{22}$",
                                description="The bot's id, from its webhook URL.")]
BOT_NAME: Any = Field(min_length=1, max_length=100, examples=["Help desk"])
BOT_TAGS: Any = Field(default_factory=list, description="Answer only from files with any of these "
                                                   "tags; empty for all files.")
CREDENTIALS: Any = Field(
    examples=[{"token": "123456:ABC-…"}],
    description="Telegram: `token` (from @BotFather). Slack: `bot_token` (xoxb-…) and "
                "`signing_secret`. WhatsApp: `access_token`, `phone_number_id` and "
                "`app_secret`. Stored encrypted, and never returned.")


class BotRequest(BaseModel):
    kind: Literal["telegram", "slack", "whatsapp"]
    name: str = BOT_NAME
    credentials: dict[str, Annotated[str, Field(max_length=4096)]] = CREDENTIALS
    tags: Tags = BOT_TAGS

    @field_validator("name")
    @classmethod
    def name_must_contain_text(cls, name: str) -> str:
        if not name.strip():
            raise ValueError("name must not be blank")
        return name


class BotUpdateRequest(BaseModel):
    """Only the fields sent are changed; new `credentials` replace the old ones whole."""

    name: str | None = Field(default=None, min_length=1, max_length=100)
    tags: Tags | None = Field(default=None, description="[] or null for all files.")
    enabled: bool | None = Field(default=None, description="A bot turned off ignores messages.")
    credentials: dict[str, Annotated[str, Field(max_length=4096)]] | None = None

    @model_validator(mode="after")
    def required_fields_not_null(self) -> "BotUpdateRequest":
        for name in ("name", "enabled", "credentials"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


class BotResponse(BaseModel):
    id: str
    project: str
    kind: Literal["telegram", "slack", "whatsapp"]
    name: str
    account: str = Field(description="The bot in the chat app, such as `@acme_help_bot`.")
    tags: list[str]
    enabled: bool
    webhook_url: str = Field(description="Where the chat app sends messages: set by API for "
                                         "Telegram; paste it into Slack's Event Subscriptions "
                                         "or WhatsApp's Callback URL.")
    verify_token: str | None = Field(description="WhatsApp only: the Verify token to paste "
                                                 "next to the Callback URL.")
    created_at: datetime
    last_message_at: datetime | None
    last_error: str | None = Field(description="Why the last message it failed on failed.")
    last_error_at: datetime | None


class BotListResponse(BaseModel):
    items: list[BotResponse]


class WidgetConfigResponse(BaseModel):
    """What the widget shows; nothing about the tenant or its project."""

    id: str
    name: str
    welcome: str | None
    accent: str
    logo_url: str | None = Field(default=None, description="The image in its header, if any.")


class WidgetAskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000, description="The visitor's question.",
                          examples=[QUESTION_EXAMPLE])
    conversation_id: UUID | None = Field(
        default=None, description="The visitor's conversation, from an earlier answer; omit to "
                                  "start one.")

    @field_validator("question")
    @classmethod
    def question_must_contain_text(cls, question: str) -> str:
        if not question.strip():
            raise ValueError("question must not be blank")
        return question


class WidgetCitation(BaseModel):
    number: int = Field(description="The [n] the answer cites it by.")
    file_name: str | None = Field(description="The document's name, as it was uploaded.")
    page: int | None
    section: str | None
    text: str = Field(description="The passage the answer drew on.")


class WidgetAnswer(BaseModel):
    """The `answer` event: no ids of files, scores or costs, which visitors have no use for."""

    signal: ResponseSignal
    answer: str | None
    citations: list[WidgetCitation]
    conversation_id: str = Field(description="Send it with the visitor's next question.")
    message_id: int | None = Field(description="The answer's id, to rate it.")


SourceIdPath = Annotated[UUID, Path(description="The source's id.")]


SourceKind = Literal["website", "feed", "github", "notion", "google_drive"]
ConnectionKind = Literal["notion", "google_drive"]
ConnectionId = Annotated[str, Field(pattern=r"^con_[A-Za-z0-9_-]{22}$")]
# What a Notion or Google Drive source reads when it is given no URL.
DEFAULT_CONNECTED_URLS = {"notion": "https://www.notion.so/",
                          "google_drive": "https://drive.google.com/drive/my-drive"}


GlobPattern = Annotated[str, Field(min_length=1, max_length=MAX_PATTERN_LENGTH,
                                   pattern=r"^[^\x00-\x1f]+$")]
INCLUDE_DESCRIPTION = (
    "GitHub only: the files to keep, by pattern as .gitignore writes them: \"*.py\" in any "
    "folder, \"tools/**/*.py\" from the repository's root, \"data/\" every file in a data "
    "folder; \"!\" takes back an earlier match. Of any readable type: documents, source code, "
    "data (JSON, CSV, YAML, TOML) and scripts (PowerShell, shell). Empty keeps the repository's "
    "documents.")
EXCLUDE_DESCRIPTION = (
    "GitHub only: files to leave out, by pattern as .gitignore writes them, whatever include "
    "says: \"confidential\" or \"confidential/\" a folder of that name at any depth and "
    "everything in it, \"/drafts\" only at the root, \"*.secret.json\" such files anywhere. "
    "They are never fetched, so they never reach the server, and files already stored that a "
    "pattern covers are deleted at the next sync. A \"!\" pattern cannot take back a file "
    "whose folder is excluded, as in git, and is refused.")


def checked_patterns(patterns: list[str]) -> list[str]:
    """The patterns, if each does what it says (domain.globs.check); a 422 otherwise."""
    check_patterns(patterns)  # PatternError is a ValueError: a 422 that says why
    return patterns


class SourceRequest(BaseModel):
    kind: SourceKind = Field(
        default="website",
        description="`website`: the site's pages under the URL's folder, found by following "
                    "their links. `feed`: an RSS or Atom feed's entries. `github`: the "
                    "documents (Markdown, text, HTML, PDF) of a GitHub repository, or of one "
                    "folder of it. `notion`: the Notion pages a connection can read, or one "
                    "page and the pages under it. `google_drive`: the files of a Google Drive "
                    "folder and its subfolders. Notion and Google Drive sources need a "
                    "`connection_id`.")
    url: AnyHttpUrl | None = Field(
        default=None,
        description="The website's start page, the feed's address, or the repository's: "
                    "`https://github.com/owner/repo`, optionally with "
                    "`/tree/<branch>/<folder>`. For Notion, a page's address (omit it for "
                    "every page the connection can read); for Google Drive, a folder's "
                    "address (omit it for all of My Drive). Required for the other kinds.",
        examples=["https://docs.example.com/guide/"])
    connection_id: ConnectionId | None = Field(
        default=None, description="The workspace's connection a Notion or Google Drive source "
                                  "reads through, from `GET /api/v1/connections`.")
    max_pages: int = Field(default=50, ge=1, le=1000, description="Most pages to keep.")
    sync_interval_hours: int = Field(
        default=24, ge=0, le=24 * 30,
        description="Sync again after this many hours; 0 syncs only when asked.")
    tags: Tags = Field(default_factory=list, description="Given to the pages it stores.")
    include: list[GlobPattern] = Field(
        default_factory=list, max_length=MAX_PATTERNS, description=INCLUDE_DESCRIPTION,
        examples=[["*.md", "*.py", "data/**/*.json"]])
    exclude: list[GlobPattern] = Field(
        default_factory=list, max_length=MAX_PATTERNS, description=EXCLUDE_DESCRIPTION,
        examples=[["confidential/", "*.secret.json"]])
    max_file_kb: int | None = Field(
        default=None, ge=1, le=1024 * 1024,
        description="GitHub only: leave out files larger than this many kilobytes; empty keeps "
                    "the server's upload limit (FILE_MAX_SIZE).")

    @field_validator("url")
    @classmethod
    def check_length(cls, url: AnyHttpUrl | None) -> AnyHttpUrl | None:
        if url is not None and len(str(url)) > 2000:
            raise ValueError("the URL is longer than 2000 characters")
        return url

    @field_validator("include", "exclude")
    @classmethod
    def check_patterns(cls, patterns: list[str]) -> list[str]:
        return checked_patterns(patterns)

    @model_validator(mode="after")
    def check_kind(self) -> "SourceRequest":
        url = str(self.url) if self.url is not None else None
        if self.kind in DEFAULT_CONNECTED_URLS:
            if self.connection_id is None:
                raise ValueError(f"a {self.kind} source needs a connection_id")
            if url is None:
                self.url = AnyHttpUrl(DEFAULT_CONNECTED_URLS[self.kind])
            elif self.kind == "notion" and not is_notion_url(url):
                raise ValueError("a notion source's url must be a page on notion.so")
            elif self.kind == "google_drive" and folder_id(url) is None:
                raise ValueError("a google_drive source's url must be a folder: "
                                 "https://drive.google.com/drive/folders/<id>")
            return self
        if self.connection_id is not None:
            raise ValueError("only notion and google_drive sources take a connection_id")
        if url is None:
            raise ValueError(f"a {self.kind} source needs a url")
        if self.kind != "github" and (self.include or self.exclude or self.max_file_kb):
            raise ValueError("include, exclude and max_file_kb are for github sources")
        if self.kind == "github" and parse_repository(url) is None:
            raise ValueError("a github source's url must be https://github.com/<owner>/<repo>, "
                             "optionally with /tree/<branch>/<folder>")
        return self


class SourcePatternsRequest(BaseModel):
    """A change to which of a repository's files a source keeps; omitted fields stay as they are."""

    include: list[GlobPattern] | None = Field(
        default=None, max_length=MAX_PATTERNS,
        description=INCLUDE_DESCRIPTION + " Omit it to keep the current list; [] for none.",
        examples=[["*.md", "*.py"]])
    exclude: list[GlobPattern] | None = Field(
        default=None, max_length=MAX_PATTERNS,
        description=EXCLUDE_DESCRIPTION + " Omit it to keep the current list; [] for none.",
        examples=[["confidential/", "private/"]])
    max_file_kb: int | None = Field(
        default=None, ge=1, le=1024 * 1024,
        description="Leave out files larger than this many kilobytes; null for the server's "
                    "upload limit (FILE_MAX_SIZE). Omit it to keep the current limit.")

    @field_validator("include", "exclude")
    @classmethod
    def check_patterns(cls, patterns: list[str] | None) -> list[str] | None:
        return None if patterns is None else checked_patterns(patterns)


class SourceResponse(BaseModel):
    id: str
    kind: SourceKind
    url: str
    connection_id: str | None = Field(description="The connection a Notion or Google Drive "
                                                  "source reads through.")
    max_pages: int
    sync_interval_hours: int
    pages_count: int = Field(description="Pages stored by the last syncs.")
    syncing: bool = Field(description="Whether a worker is syncing it now.")
    last_synced_at: datetime | None
    next_sync_at: datetime | None = Field(description="When it is next due; null when it is "
                                                      "synced only when asked.")
    last_error: str | None = Field(description="Why the last sync could not crawl the site; "
                                               "the pages it had are kept meanwhile.")
    tags: list[str] = Field(description="Given to the pages it stores.")
    include: list[str] = Field(default_factory=list,
                               description="A repository's files kept, by glob pattern.")
    exclude: list[str] = Field(default_factory=list,
                               description="A repository's files left out, by glob pattern.")
    max_file_kb: int | None = Field(default=None, description="The largest file kept, in KB.")
    created_at: datetime


ConnectionIdPath = Annotated[str, Path(pattern=r"^con_[A-Za-z0-9_-]{22}$",
                                       description="The connection's id.")]


class ConnectionStartRequest(BaseModel):
    kind: ConnectionKind
    return_to: str | None = Field(
        default=None, max_length=2000,
        description="The web app page to come back to after signing in, on this server or "
                    "one of the workspace's verified domains; the Admin page otherwise. "
                    "`connected=<id>` or `connection_error=<signal>` is added to it.")


class ConnectionStartResponse(BaseModel):
    authorize_url: str = Field(description="Send the person here to sign in and allow "
                                           "reading; it is valid for 15 minutes, once.")


class ConnectionResponse(BaseModel):
    id: str
    kind: ConnectionKind
    account: str = Field(description="The Notion workspace, or the Google account's email.")
    created_by: str | None = Field(description="The email of who connected it.")
    sources_count: int = Field(description="Sources that read through it.")
    created_at: datetime
    last_error: str | None = Field(description="Why the service last refused its tokens; "
                                               "connect again to fix it.")
    last_error_at: datetime | None


class ConnectionListResponse(BaseModel):
    items: list[ConnectionResponse]
    available: list[ConnectionKind] = Field(
        description="The services this server can connect (it has an OAuth app with them).")
    redirect_uri: str = Field(description="The redirect URI to register with each OAuth app.")


class SourceListResponse(BaseModel):
    items: list[SourceResponse]


class SourcePageResponse(BaseModel):
    url: str
    file_id: str = Field(description="The file the page is stored as.")
    synced_at: datetime


class SourcePagesResponse(BaseModel):
    total: int
    offset: int
    limit: int
    items: list[SourcePageResponse]


class EvaluationRunResponse(BaseModel):
    id: str
    dataset: str = Field(description="The dataset's name, e.g. `handbook`.")
    dataset_version: str | None
    cases: int = Field(description="Questions in the dataset.")
    parameters: dict[str, Any] = Field(
        description="What the run measured: embedding model, search mode, reranker, top_k, "
                    "chunk and overlap sizes, minimum score. Runs compare only with the same.")
    metrics: dict[str, Any] = Field(
        description="Retrieval: `hit_rate`, `recall`, `mrr`, `above_min_score`, `rejected` "
                    "(0 to 1, null when not measurable), and the counts of cases.")
    answer_metrics: dict[str, Any] | None = Field(
        description="When the run answered the questions (`--answers`): `answered`, "
                    "`abstained`, `citation_precision`, `grounded`, `correct`.")
    version: str = Field(description="The version of Ragolex that ran it.")
    created_at: datetime


class EvaluationRunListResponse(BaseModel):
    total: int
    offset: int
    limit: int
    items: list[EvaluationRunResponse]
class StudyRequest(BaseModel):
    file_id: FileId = Field(description="The document to study; it must be processed.")
    kind: Literal["summary", "flashcards", "quiz"] = Field(
        description="`summary`: key points in the document's order. `flashcards`: a question "
                    "or term on the front, its answer on the back. `quiz`: multiple-choice "
                    "questions with four choices, the right one and why.")
    count: int = Field(default=10, ge=1, le=30, description="Most items to write.")


class StudySourceResponse(BaseModel):
    number: int = Field(description="What items cite in their `sources`.")
    chunk_index: int
    page: int | None = Field(description="Page number for PDFs, starting at 1; null otherwise.")
    section: str | None = Field(description="The headings above the passage, when known.")
    text: str


class KeyPointResponse(BaseModel):
    text: str
    sources: list[int]


class FlashcardResponse(BaseModel):
    front: str
    back: str
    sources: list[int]


class QuizQuestionResponse(BaseModel):
    question: str
    choices: list[str] = Field(description="Four choices.")
    answer: int = Field(description="The position of the right choice, from 0.")
    explanation: str = Field(description="Why it is right, from the document.")
    sources: list[int]


class StudyResponse(BaseModel):
    kind: Literal["summary", "flashcards", "quiz"]
    file_id: str
    original_name: str
    items: list[KeyPointResponse] | list[FlashcardResponse] | list[QuizQuestionResponse] = Field(
        description="Of the requested kind; each cites the passages it comes from. Empty when "
                    "the model wrote nothing usable.")
    sources: list[StudySourceResponse] = Field(description="The passages the items cite.")
    prompt_version: str
    usage: UsageResponse
    passages: int = Field(description="Chunks given to the model.")
    chunks: int = Field(description="Chunks of the document: more than `passages` when the "
                                    "document is longer than the model reads at once, and only "
                                    "chunks spread over it were used.")


DeckIdPath = Annotated[UUID, Path(description="The deck's id.")]
CardIdPath = Annotated[UUID, Path(description="The card's id.")]
DeckName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class CardRequest(BaseModel):
    front: str = Field(min_length=1, max_length=2000, description="The question or term.")
    back: str = Field(min_length=1, max_length=2000, description="Its answer.")
    file_id: FileId | None = Field(default=None, description="The document it comes from.")
    chunk_index: int | None = Field(default=None, ge=0, description="The passage it comes from.")
    page: int | None = Field(default=None, ge=1)
    section: str | None = Field(default=None, max_length=500)


class DeckRequest(BaseModel):
    name: DeckName
    cards: list[CardRequest] = Field(default_factory=list, max_length=500,
                                     description="Flashcards to start with, e.g. from "
                                                 "`POST /study` with `kind: flashcards`.")


class CardsRequest(BaseModel):
    cards: list[CardRequest] = Field(min_length=1, max_length=500)


class ReviewRequest(BaseModel):
    grade: ReviewGrade = Field(description="How well the card was remembered: `again` (not at "
                                           "all), `hard`, `good` or `easy`.")


class DeckResponse(BaseModel):
    id: str
    name: str
    cards: int = Field(description="Cards in the deck.")
    due: int = Field(description="Cards due for review now.")
    created_at: datetime


class CardSourceResponse(BaseModel):
    file_id: str | None
    chunk_index: int | None
    page: int | None
    section: str | None


class CardResponse(BaseModel):
    id: str
    front: str
    back: str
    source: CardSourceResponse = Field(description="Where it comes from; all null when unknown.")
    due_at: datetime = Field(description="When it is next due for review.")
    interval_days: float = Field(description="Days from the last review to `due_at`; 0 for a "
                                             "card never reviewed.")
    ease: float = Field(description="How much the interval grows after a good review.")
    repetitions: int = Field(description="Reviews in a row it was remembered.")
    lapses: int = Field(description="Times it was forgotten after being learnt.")
    last_reviewed_at: datetime | None
    created_at: datetime


class CardListResponse(BaseModel):
    total: int
    offset: int
    limit: int
    items: list[CardResponse]


class ReviewCardResponse(CardResponse):
    intervals: dict[ReviewGrade, float] = Field(
        description="Days until the card is due again for each grade, to show on the buttons.")


class ReviewQueueResponse(BaseModel):
    deck: DeckResponse
    cards: list[ReviewCardResponse] = Field(description="Cards due now, the longest due first.")
