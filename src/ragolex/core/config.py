import os
from functools import lru_cache
from importlib.metadata import version
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from ragolex.core.encryption import KeyRing, parse_keys
from ragolex.domain.file_types import CODE_TYPES, DATA_TYPES
from ragolex.domain.llm import TokenPrices
from ragolex.domain.models import Limits
from ragolex.domain.search import HybridSettings

BYTES_PER_MB = 1024 * 1024

# The database in compose.yaml, reached from the host.
LOCAL_DATABASE_URL = "postgresql+asyncpg://ragolex:ragolex@localhost:5432/ragolex"

# pgvector's HNSW index supports vectors of up to 2000 dimensions.
MAX_INDEXED_DIMENSIONS = 2000

# Settings that were renamed, old name -> new name. Using an old name fails
# loudly instead of being silently ignored.
RENAMED_SETTINGS = {"OPEN_API_KEY": "OPENAI_API_KEY"}


class Settings(BaseSettings):

    # Settings hold secrets (API key, database password): keep their values
    # out of validation errors, which end up in logs and terminals.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    APP_NAME: str = "Ragolex"
    APP_VERSION: str = Field(default_factory=lambda: version("ragolex"))
    OPENAI_API_KEY: str = Field(
        default="", description="OpenAI API key; may stay empty with EMBEDDING_BASE_URL")
    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    # Required as a bearer token by /metrics when set; unset, /metrics is open.
    METRICS_TOKEN: str | None = None
    # "json" writes one JSON object per line, for log collectors.
    LOG_FORMAT: Literal["text", "json"] = "text"
    # Spans to the OTLP collector named by the OTEL_* variables (see core/tracing).
    TRACING_ENABLED: bool = False

    DATABASE_URL: str = Field(
        default=LOCAL_DATABASE_URL,
        description="PostgreSQL URL for SQLAlchemy, e.g. postgresql+asyncpg://user:password@host:5432/db",
    )

    # Uploaded files are stored under FILES_DIR/<project_id>/.
    FILES_DIR: Path = Path("assets/files")
    FILE_ALLOWED_TYPES: list[str] = [
        "text/plain", "text/markdown", "text/html", "application/pdf",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        *sorted(set(CODE_TYPES.values())),
        *sorted(set(DATA_TYPES.values())),
    ]
    FILE_MAX_SIZE: int = Field(default=10, gt=0, description="Maximum upload size in MB")
    FILE_DEFAULT_CHUNK_SIZE: int = Field(default=512_000, gt=0,
                                         description="Bytes read per upload chunk")

    # Embeddings come from the OpenAI API, or from any OpenAI-compatible
    # server (such as Ollama) when EMBEDDING_BASE_URL is set.
    EMBEDDING_BASE_URL: str | None = None
    EMBEDDING_MODEL: str = "text-embedding-3-small"
    EMBEDDING_DIMENSIONS: int = Field(
        default=1536, gt=0, le=MAX_INDEXED_DIMENSIONS,
        description="Vector length; must match the chunks.embedding column")
    EMBEDDING_BATCH_SIZE: int = Field(default=64, gt=0, le=2048,
                                      description="Texts sent per embedding request")
    # Models trained with task prefixes (nomic-embed-text, e5, bge) embed
    # questions and passages differently: "search_query: " and
    # "search_document: " for nomic-embed-text. After changing either, run
    # `ragolex reembed` so stored vectors match.
    EMBEDDING_QUERY_PREFIX: str = Field(
        default="", max_length=200,
        description="Put before every search query and question when it is embedded")
    EMBEDDING_DOCUMENT_PREFIX: str = Field(
        default="", max_length=200,
        description="Put before every chunk's text when it is embedded")

    # Answers come from the OpenAI API, or from any OpenAI-compatible server
    # when LLM_BASE_URL is set; it may differ from the embedding server.
    LLM_BASE_URL: str | None = None
    LLM_MODEL: str = "gpt-4.1-mini"
    LLM_MAX_TOKENS: int = Field(default=1024, gt=0, le=100_000,
                                description="Most tokens the model may write per answer")
    # Answers (ask, conversations, widgets, bots, the MCP ask tool) may use
    # another model than study material and the rest: empty settings fall
    # back to the LLM_* ones above.
    LLM_ASK_MODEL: str = Field(
        default="", description="The model that answers questions; empty uses LLM_MODEL")
    LLM_ASK_BASE_URL: str | None = Field(
        default=None, description="Its OpenAI-compatible server; empty uses LLM_BASE_URL")
    LLM_ASK_MAX_TOKENS: int | None = Field(
        default=None, gt=0, le=100_000,
        description="Most tokens it may write per answer; empty uses LLM_MAX_TOKENS")
    LLM_ASK_CONTEXT_TOKENS: int = Field(
        default=0, ge=0, le=1_000_000,
        description="Most tokens of sources given to it per answer, counted as 4 characters a "
                    "token: the best sources first, at least one; 0 gives every source found. "
                    "Keep it, with the question and the answer, within the model's context "
                    "size (for Ollama, num_ctx)")
    LLM_TEMPERATURE: float | None = Field(
        default=None, ge=0, le=2, description="Sampling temperature; empty uses the model's default")
    LLM_STREAM_USAGE: bool = Field(
        default=True, description="Ask for token usage at the end of streamed answers")
    RESEARCH_MAX_STEPS: int = Field(
        default=3, ge=1, le=5,
        description="The most planning and review steps research mode may take per question; "
                    "each is one model call before the answer, followed by its searches")
    LLM_INPUT_PRICE_PER_MILLION: float | None = Field(
        default=None, ge=0, description="US dollars per million prompt tokens; empty: cost unknown")
    LLM_OUTPUT_PRICE_PER_MILLION: float | None = Field(
        default=None, ge=0, description="US dollars per million reply tokens; empty: cost unknown")
    ANSWER_MIN_SCORE: float = Field(
        default=0.3, ge=-1, le=1,
        description="Chunks scoring below this are not used for answers; none left means no answer")
    RERANK_BASE_URL: str | None = Field(
        default=None, description="A server with the common POST /rerank API (Cohere, Jina, "
                                  "vLLM, Infinity); empty turns reranking off")
    RERANK_MODEL: str = ""
    RERANK_API: Literal["common", "tei"] = Field(
        default="common",
        description="common: the POST /rerank API of Cohere, Jina, vLLM and Infinity "
                    "(documents in, results out); tei: Hugging Face's "
                    "text-embeddings-inference (texts in, a list of scores out), as in the "
                    "compose rerank profile")
    RERANK_API_KEY: str = ""
    RERANK_CANDIDATES: int = Field(
        default=20, ge=1, le=100, description="Results reranked per search; the best top_k stay")
    FTS_CONFIG: str = Field(
        default="english", pattern=r"^[a-z][a-z0-9_]{0,62}$",
        description="PostgreSQL's text search configuration for the full-text half of hybrid "
                    "search: english stems English words; simple keeps every word as written, "
                    "for other or mixed languages. Changing it rebuilds the search column at "
                    "the next start")
    SEARCH_VECTOR_WEIGHT: float = Field(
        default=1.0, ge=0, le=10, description="Weight of the closest-in-meaning list in hybrid "
                                              "search's rank fusion")
    SEARCH_TEXT_WEIGHT: float = Field(
        default=1.0, ge=0, le=10, description="Weight of the shared-words list in hybrid "
                                              "search's rank fusion")
    SEARCH_EXACT_WEIGHT: float = Field(
        default=0.0, ge=0, le=10,
        description="Weight of the exact-terms list in hybrid search: chunks holding the "
                    "query's ids (letters with digits, such as U544 or O-128) as whole "
                    "phrases; 0 leaves it out")
    SEARCH_EXCLUDE_STATUSES: Annotated[list[str], NoDecode] = Field(
        default_factory=list,
        description="Comma-separated: chunks whose metadata status is one of these are never "
                    "found, unless a search says otherwise, e.g. superseded")
    SEARCH_DEMOTE_STATUSES: Annotated[list[str], NoDecode] = Field(
        default_factory=list,
        description="Comma-separated: chunks whose metadata status is one of these rank "
                    "lower, unless a search says otherwise, e.g. superseded,done")
    SEARCH_DEMOTE_FACTOR: float = Field(
        default=0.5, gt=0, le=1,
        description="How much lower a demoted chunk ranks: its rank score is multiplied by this")
    SEARCH_MODE: Literal["hybrid", "vector"] = Field(
        default="hybrid",
        description="hybrid: chunks close in meaning or sharing the question's words; "
                    "vector: close in meaning only")
    AUTH_ENABLED: bool = Field(
        default=False, description="Require an API key or a signed-in user on every request "
                                   "(except health and the welcome); off, everything acts for "
                                   "the default tenant")
    SIGNUP_ENABLED: bool = Field(
        default=True, description="Let anyone sign up with an email and password, and get a "
                                  "workspace of their own (needs AUTH_ENABLED); off, accounts "
                                  "are added with `ragolex users add`")
    SESSION_DAYS: int = Field(
        default=30, ge=1, le=365, description="How long a sign-in lasts, in days")
    SESSION_COOKIE_SECURE: bool = Field(
        default=True, description="Send the session cookie over HTTPS only (browsers treat "
                                  "localhost as secure); turn off only to sign in over plain "
                                  "HTTP on another host")
    APP_URL: str = Field(
        default="http://localhost:3000", pattern=r"^https?://[^/\s]+(/[^\s]*)?$",
        description="Where people open the web app: invitation and password reset links "
                    "start with it")
    SMTP_HOST: str = Field(
        default="", description="Mail server for invitations and password resets; empty sends "
                                "no email (invitation links are still shown to copy)")
    SMTP_PORT: int = Field(default=587, ge=1, le=65535)
    SMTP_SECURITY: Literal["starttls", "tls", "none"] = Field(
        default="starttls", description="starttls: upgrade the connection (port 587); tls: "
                                        "encrypted from the start (port 465); none: plain, "
                                        "for a local relay only")
    SMTP_USERNAME: str = Field(default="", description="Empty for a server without sign-in")
    SMTP_PASSWORD: str = ""
    SMTP_FROM: str = Field(
        default="", description='The sender, e.g. "Ragolex <ragolex@example.com>"; needed '
                                "with SMTP_HOST")
    SMTP_TIMEOUT_SECONDS: float = Field(default=10, gt=0, le=60)
    RATE_LIMIT_PER_MINUTE: int = Field(
        default=0, ge=0, description="Requests per minute per tenant; 0 is unlimited")
    ANSWERS_PER_MONTH: int = Field(
        default=0, ge=0, description="Answers per calendar month per tenant; 0 is unlimited")
    STORAGE_MB_PER_TENANT: int = Field(
        default=0, ge=0, description="Megabytes of uploaded files per tenant; 0 is unlimited")
    BUDGET_USD_PER_MONTH: float = Field(
        default=0, ge=0, le=1_000_000_000,
        description="US dollars of answers per calendar month per tenant; 0 is unlimited")
    STUDY_MAX_CHARACTERS: int = Field(
        default=32_000, ge=1_000, le=1_000_000,
        description="Characters of a document given to the model for study material; a longer "
                    "document is given in chunks spread over it")
    JOB_WORKERS: int = Field(
        default=1, ge=0, le=32,
        description="Background jobs the app runs at once; 0 leaves them to `ragolex worker`")
    JOB_MAX_ATTEMPTS: int = Field(
        default=3, ge=1, le=10, description="Tries per job before it fails, for passing errors")
    WEBHOOK_ALLOW_PRIVATE_URLS: bool = Field(
        default=False, description="Let webhooks reach localhost and private networks, e.g. "
                                   "n8n next to the API; off, only public addresses")
    # Uploads are scanned by ClamAV's daemon when its address is set, e.g.
    # tcp://clamav:3310; a file that cannot be scanned is refused.
    CLAMAV_URL: str | None = Field(default=None, pattern=r"^tcp://[^/:]+:\d+$")
    CLAMAV_TIMEOUT_SECONDS: float = Field(default=60, gt=0, le=600)
    # Website sources: crawls reach only public addresses unless allowed.
    CRAWLER_ALLOW_PRIVATE_URLS: bool = False
    # Single sign-on: let a workspace's identity provider be on this server's
    # network (a Keycloak on the intranet). Off, it must be a public address.
    SSO_ALLOW_PRIVATE_URLS: bool = False
    CRAWLER_DELAY_SECONDS: float = Field(default=0.5, ge=0, le=10)
    CRAWLER_TIMEOUT_SECONDS: float = Field(default=15, gt=0, le=120)
    # GitHub sources: a token reads private repositories and raises the
    # API's rate limit (60 requests an hour without one, 5000 with).
    GITHUB_TOKEN: str | None = None
    # Notion and Google Drive sources: the server's OAuth app with each, whose
    # redirect URI is APP_URL + /api/v1/connections/callback. Unset, that
    # service cannot be connected.
    NOTION_CLIENT_ID: str | None = None
    NOTION_CLIENT_SECRET: str | None = None
    GOOGLE_CLIENT_ID: str | None = None
    GOOGLE_CLIENT_SECRET: str | None = None
    # OCR reads PDF pages that are pictures of text (scans): with "tesseract",
    # the tesseract program; with "vision", LLM_BASE_URL's model or OCR_MODEL.
    OCR_ENGINE: Literal["", "tesseract", "vision"] = ""
    OCR_LANGUAGES: str = Field(default="eng", pattern=r"^[A-Za-z_]+(\+[A-Za-z_]+)*$")
    OCR_MODEL: str | None = None
    OCR_TIMEOUT_SECONDS: float = Field(default=120, gt=0, le=600)
    BOT_TIMEOUT_SECONDS: float = Field(
        default=15, gt=0, le=60, description="How long Telegram, Slack and WhatsApp have to "
                                             "answer a bot's call")
    BOT_CHAT_MESSAGES_PER_MINUTE: int = Field(
        default=10, ge=0, le=1000,
        description="The most messages one chat may send a bot in a minute; past it the bot "
                    "asks to slow down once, then ignores them for the minute (0: no limit)")
    WEBHOOK_TIMEOUT_SECONDS: float = Field(
        default=10, gt=0, le=60, description="How long a webhook's receiver has to answer")
    ENCRYPTION_KEYS: str = Field(
        default="", description="Comma-separated keys from `ragolex encryption new-key`: "
                                "uploaded files and webhook secrets are encrypted with the "
                                "first, and any of them decrypts; empty stores them as they are")

    @model_validator(mode="before")
    @classmethod
    def reject_renamed_settings(cls, data: Any) -> Any:
        # Unknown keys from .env arrive here (lower-cased); environment
        # variables do not, so check those directly.
        given = {key.upper() for key in data} if isinstance(data, dict) else set()
        given |= {key.upper() for key in os.environ}
        for old, new in RENAMED_SETTINGS.items():
            if old in given:
                raise ValueError(f"{old} was renamed to {new}; update your .env or environment")
        return data

    @field_validator("SEARCH_EXCLUDE_STATUSES", "SEARCH_DEMOTE_STATUSES", mode="before")
    @classmethod
    def comma_separated(cls, value: Any) -> Any:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("DATABASE_URL")
    @classmethod
    def check_async_postgres_url(cls, url: str) -> str:
        if not url.startswith("postgresql+asyncpg://"):
            raise ValueError("DATABASE_URL must start with postgresql+asyncpg://")
        return url

    @model_validator(mode="after")
    def check_mail_sender(self) -> "Settings":
        if self.SMTP_HOST and not self.SMTP_FROM:
            raise ValueError("SMTP_HOST needs SMTP_FROM, the address emails are sent from")
        return self

    @field_validator("APP_URL")
    @classmethod
    def no_trailing_slash(cls, url: str) -> str:
        return url.rstrip("/")

    @field_validator("ENCRYPTION_KEYS")
    @classmethod
    def check_encryption_keys(cls, value: str) -> str:
        parse_keys(value)
        return value

    @field_validator("EMBEDDING_BASE_URL", "LLM_BASE_URL", "RERANK_BASE_URL",
                     "LLM_ASK_BASE_URL")
    @classmethod
    def empty_base_url_means_default(cls, url: str | None) -> str | None:
        return url or None

    @field_validator("LLM_TEMPERATURE", "LLM_INPUT_PRICE_PER_MILLION",
                     "LLM_OUTPUT_PRICE_PER_MILLION", "LLM_ASK_MAX_TOKENS", mode="before")
    @classmethod
    def empty_number_means_unset(cls, value: Any) -> Any:
        return None if value == "" else value

    @property
    def embeddings_configured(self) -> bool:
        """Whether there is an API key, or a server that may not need one."""
        return bool(self.OPENAI_API_KEY or self.EMBEDDING_BASE_URL)

    @property
    def llm_configured(self) -> bool:
        """Whether there is an API key, or a server that may not need one."""
        return bool(self.OPENAI_API_KEY or self.LLM_BASE_URL)

    @property
    def ask_llm_separate(self) -> bool:
        """Whether answers use another model, server or length than LLM_* set."""
        return bool(self.LLM_ASK_MODEL or self.LLM_ASK_BASE_URL or self.LLM_ASK_MAX_TOKENS)

    @property
    def llm_prices(self) -> TokenPrices | None:
        """The model's prices, when both are set; otherwise costs are unknown."""
        if self.LLM_INPUT_PRICE_PER_MILLION is None or self.LLM_OUTPUT_PRICE_PER_MILLION is None:
            return None
        return TokenPrices(input_per_million=self.LLM_INPUT_PRICE_PER_MILLION,
                           output_per_million=self.LLM_OUTPUT_PRICE_PER_MILLION)

    @property
    def hybrid(self) -> HybridSettings:
        """How hybrid search ranks: its text configuration and the lists' weights."""
        return HybridSettings(text_config=self.FTS_CONFIG,
                              vector_weight=self.SEARCH_VECTOR_WEIGHT,
                              text_weight=self.SEARCH_TEXT_WEIGHT,
                              exact_weight=self.SEARCH_EXACT_WEIGHT)

    @property
    def default_limits(self) -> Limits:
        """What a tenant may use when its own limits do not say otherwise."""
        return Limits(requests_per_minute=self.RATE_LIMIT_PER_MINUTE,
                      answers_per_month=self.ANSWERS_PER_MONTH,
                      storage_mb=self.STORAGE_MB_PER_TENANT,
                      budget_usd_per_month=self.BUDGET_USD_PER_MONTH)

    @property
    def max_upload_bytes(self) -> int:
        return self.FILE_MAX_SIZE * BYTES_PER_MB

    @property
    def encryption_keys(self) -> KeyRing | None:
        """The keys that encrypt data at rest; None when it is stored as it is."""
        return _key_ring(self.ENCRYPTION_KEYS)


@lru_cache
def _key_ring(value: str) -> KeyRing | None:
    return KeyRing.from_setting(value)


@lru_cache
def get_settings() -> Settings:
    return Settings()
