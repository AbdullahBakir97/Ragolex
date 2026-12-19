"""Database tables (SQLAlchemy 2 declarative models).

These are persistence details: the rest of the app works with the domain
models, and the repositories translate between the two.
"""

from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    MetaData,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from ragolex.persistence.encrypted import EncryptedString

# Deterministic constraint names, so migrations are reproducible and
# constraints can be referenced (and dropped) by name.
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

# Length of chunks.embedding as the migrations create it. A database can be
# switched to another length with `ragolex resize-embeddings`, for a model
# with other vectors; EMBEDDING_DIMENSIONS must match the database (checked
# when the app starts).
EMBEDDING_DIMENSIONS = 1536


# The text search configuration of chunks.search_vector.
FULL_TEXT_CONFIG = "english"


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


class TenantRow(Base):
    """An organisation or app; its projects are invisible to other tenants."""

    __tablename__ = "tenants"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = _created_at()
    # NULL keeps the server's default (settings); 0 is unlimited.
    requests_per_minute: Mapped[int | None] = mapped_column(Integer)
    answers_per_month: Mapped[int | None] = mapped_column(Integer)
    storage_mb: Mapped[int | None] = mapped_column(Integer)
    budget_usd_per_month: Mapped[float | None] = mapped_column(Numeric(12, 2, asdecimal=False))


class BudgetAlertRow(Base):
    """A budget threshold a tenant reached in a month: each is announced once."""

    __tablename__ = "budget_alerts"

    tenant_id: Mapped[int] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True)
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    # Percent of the budget: 80 or 100.
    threshold: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = _created_at()


class RequestCountRow(Base):
    """Requests a tenant made in one minute, for its rate limit."""

    __tablename__ = "request_counts"

    tenant_id: Mapped[int] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    count: Mapped[int] = mapped_column(Integer)


class ApiKeyRow(Base):
    """A tenant's API key: only a SHA-256 of it is kept."""

    __tablename__ = "api_keys"

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    tenant_id: Mapped[int] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    # The start of the key, to tell keys apart; not enough to use it.
    prefix: Mapped[str] = mapped_column(String(16))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    scopes: Mapped[list[str]] = mapped_column(ARRAY(String(16)))
    created_at: Mapped[datetime] = _created_at()
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class UserRow(Base):
    """A person's account: an email and an Argon2 hash of their password."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    # Stored in lower case, so one address has one account.
    email: Mapped[str] = mapped_column(String(254), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    password_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = _created_at()
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Failed sign-ins since the last good one; too many lock the account for a while.
    failed_logins: Mapped[int] = mapped_column(Integer, server_default="0")
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MembershipRow(Base):
    """A user's role in a tenant (workspace)."""

    __tablename__ = "memberships"
    __table_args__ = (
        CheckConstraint("role IN ('owner', 'admin', 'editor', 'viewer')", name="role"),
    )

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    tenant_id: Mapped[int] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True, index=True)
    role: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = _created_at()


class UserSessionRow(Base):
    """A signed-in browser: only a SHA-256 of its token is kept."""

    __tablename__ = "user_sessions"

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    # The workspace the session works in; deleting it signs the session out.
    tenant_id: Mapped[int] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The workspace whose identity provider signed it in; null for a password.
    sso_tenant_id: Mapped[int | None] = mapped_column(
        ForeignKey("tenants.id", ondelete="SET NULL"), index=True)


class TenantDomainRow(Base):
    """A domain a tenant serves on, once a TXT record proves the tenant owns it."""

    __tablename__ = "tenant_domains"
    __table_args__ = (
        UniqueConstraint("tenant_id", "domain"),
        # Several tenants may claim a domain; only one can have it verified.
        Index("uq_tenant_domains_verified_domain", "domain", unique=True,
              postgresql_where=text("verified_at IS NOT NULL")),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    tenant_id: Mapped[int] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    # In lower case, without a trailing dot.
    domain: Mapped[str] = mapped_column(String(253))
    # What the TXT record must hold; public once it is in DNS, so not a secret.
    token: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = _created_at()
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class InvitationRow(Base):
    """An invitation to a tenant for one email; only a SHA-256 of its token is kept."""

    __tablename__ = "invitations"
    __table_args__ = (
        CheckConstraint("role IN ('owner', 'admin', 'editor', 'viewer')", name="role"),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    tenant_id: Mapped[int] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    # In lower case, as users.email.
    email: Mapped[str] = mapped_column(String(254))
    role: Mapped[str] = mapped_column(String(16))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    # Who invited: a user, or NULL for an API key or an operator.
    invited_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PasswordResetRow(Base):
    """A password reset link sent to a user; only a SHA-256 of its token is kept."""

    __tablename__ = "password_resets"

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ConnectionRow(Base):
    """A tenant's sign-in to Notion or Google Drive, which its sources read through."""

    __tablename__ = "connections"
    __table_args__ = (
        CheckConstraint("kind IN ('notion', 'google_drive')", name="kind"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    tenant_id: Mapped[int] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    # The Notion workspace's name, or the Google account's email.
    account: Mapped[str] = mapped_column(String(255))
    # The access and refresh tokens as JSON, encrypted with ENCRYPTION_KEYS when set.
    credentials: Mapped[str] = mapped_column(EncryptedString())
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True)
    created_at: Mapped[datetime] = _created_at()
    last_error: Mapped[str | None] = mapped_column(Text)
    last_error_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ConnectionRequestRow(Base):
    """A sign-in to Notion or Google Drive that was started, for minutes, until it comes back."""

    __tablename__ = "connection_requests"

    # SHA-256 of the state sent to the provider.
    state_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[int] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"),
                                                index=True)
    # Useless without the code, which only the provider's redirect carries.
    code_verifier: Mapped[str] = mapped_column(String(128))
    return_to: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # SHA-256 of the cookie of the browser that started it, which must finish it.
    browser_hash: Mapped[str] = mapped_column(String(64))


class SsoProviderRow(Base):
    """A workspace's OpenID Connect identity provider, which its people sign in through."""

    __tablename__ = "sso_providers"
    __table_args__ = (
        CheckConstraint("default_role IN ('admin', 'editor', 'viewer')", name="default_role"),
        CheckConstraint("protocol IN ('oidc', 'saml')", name="protocol"),
    )

    tenant_id: Mapped[int] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True)
    issuer: Mapped[str] = mapped_column(Text)
    client_id: Mapped[str] = mapped_column(String(255))
    # Encrypted with ENCRYPTION_KEYS when set.
    client_secret: Mapped[str] = mapped_column(EncryptedString())
    default_role: Mapped[str] = mapped_column(String(16))
    enabled: Mapped[bool] = mapped_column(Boolean)
    # Members other than owners sign in only through it.
    required: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    # "oidc", or "saml" with the provider's sign-in URL and signing certificate (PEM).
    protocol: Mapped[str] = mapped_column(String(8), server_default="oidc")
    sso_url: Mapped[str | None] = mapped_column(Text)
    certificate: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _created_at()


class SsoRequestRow(Base):
    """A sign-in through a workspace's identity provider, for minutes, until it comes back."""

    __tablename__ = "sso_requests"

    state_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[int] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    nonce: Mapped[str] = mapped_column(String(64))
    code_verifier: Mapped[str] = mapped_column(String(128))
    next_url: Mapped[str] = mapped_column(Text)
    browser_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # What a SAML provider's checked response vouched for, until the browser finishes.
    vouched_email: Mapped[str | None] = mapped_column(String(254))
    vouched_name: Mapped[str | None] = mapped_column(String(200))


class SourceRow(Base):
    """A website a project's documents are crawled from and kept in sync with."""

    __tablename__ = "sources"
    __table_args__ = (
        # Workers look for sources due for a sync.
        Index("ix_sources_next_sync_at", "next_sync_at",
              postgresql_where=text("next_sync_at IS NOT NULL")),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    url: Mapped[str] = mapped_column(Text)
    max_pages: Mapped[int] = mapped_column(Integer)
    # 0: synced only when asked.
    sync_interval_hours: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = _created_at()
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # A sync in progress holds the source until then.
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    tags: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    # Notion and Google Drive sources read through a connection, which cannot be
    # removed while they do (checked at the end of a statement, so deleting a
    # tenant removes both).
    connection_id: Mapped[str | None] = mapped_column(ForeignKey("connections.id"), index=True)
    # A repository's files to keep and to leave out, by glob, and the largest kept.
    include: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    exclude: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    max_file_kb: Mapped[int | None] = mapped_column(Integer)


class SourcePageRow(Base):
    """A page of a source, and the file it is stored as."""

    __tablename__ = "source_pages"
    __table_args__ = (UniqueConstraint("source_id", "url"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"))
    url: Mapped[str] = mapped_column(Text)
    # Deleting the file forgets the page; the next sync stores it again.
    file_id: Mapped[int] = mapped_column(ForeignKey("files.id", ondelete="CASCADE"), index=True)
    content_sha256: Mapped[str] = mapped_column(String(64))
    owns_file: Mapped[bool] = mapped_column(Boolean)
    synced_at: Mapped[datetime] = _created_at()


class AuditEventRow(Base):
    """An administrative action in a tenant, kept as long as the tenant."""

    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_events_tenant_id_created_at", "tenant_id", "created_at"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"))
    action: Mapped[str] = mapped_column(String(64))
    target: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    # The API key that did it; NULL for the server's own operators.
    actor_key_id: Mapped[str | None] = mapped_column(
        ForeignKey("api_keys.id", ondelete="SET NULL"))
    # The signed-in user that did it; NULL for API keys and the server's operators.
    actor_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"))
    request_id: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = _created_at()


class ProjectRow(Base):
    __tablename__ = "projects"
    __table_args__ = (UniqueConstraint("tenant_id", "name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(64))
    # The project's folder under FILES_DIR; unique across tenants.
    storage_name: Mapped[str] = mapped_column(String(100), unique=True)
    assistant_name: Mapped[str | None] = mapped_column(String(60))
    instructions: Mapped[str | None] = mapped_column(Text)
    # How its files are cut into chunks (domain.chunking.CHUNKING_MODES).
    chunking: Mapped[str] = mapped_column(String(16), server_default="size")
    created_at: Mapped[datetime] = _created_at()


class FileRow(Base):
    __tablename__ = "files"
    __table_args__ = (
        UniqueConstraint("project_id", "key"),
        # The same content is kept once per project.
        Index("uq_files_project_id_content_sha256", "project_id", "content_sha256", unique=True,
              postgresql_where=text("content_sha256 IS NOT NULL")),
        Index("ix_files_tags", "tags", postgresql_using="gin"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    # The file_id clients use; also the file name in storage.
    key: Mapped[str] = mapped_column(String(255))
    original_name: Mapped[str] = mapped_column(Text)
    content_type: Mapped[str] = mapped_column(String(255))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    # Hex SHA-256 of the content; NULL for files uploaded before it was kept.
    content_sha256: Mapped[str | None] = mapped_column(String(64))
    tags: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    # Overrides the project's chunking for this file; NULL follows the project.
    chunking: Mapped[str | None] = mapped_column(String(16))
    # What the uploader said the file is; copied onto its chunks too.
    meta: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, server_default="{}", default=dict)
    created_at: Mapped[datetime] = _created_at()


class ChunkRow(Base):
    __tablename__ = "chunks"
    __table_args__ = (
        UniqueConstraint("file_id", "chunk_index"),
        # Approximate nearest-neighbour search by cosine distance. HNSW needs
        # no training data, so it works from the first row.
        Index("ix_chunks_embedding", "embedding", postgresql_using="hnsw",
              postgresql_ops={"embedding": "vector_cosine_ops"}),
        # Full-text search, the other half of hybrid search.
        Index("ix_chunks_search_vector", "search_vector", postgresql_using="gin"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("files.id", ondelete="CASCADE"))
    # Denormalised from files, so per-project queries need no join.
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    chunk_index: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    # "metadata" is reserved on declarative classes, hence the attribute name.
    meta: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, server_default="{}", default=dict)
    # NULL until the chunk is indexed; deleted together with the chunk.
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIMENSIONS))
    # What the embedding was made with (domain.embedder.embedding_version);
    # NULL for embeddings made before it was kept. `ragolex reembed` redoes
    # the embeddings of another version.
    embedded_with: Mapped[str | None] = mapped_column(Text)
    # The chunk's words, kept up to date by PostgreSQL. English stemming lets
    # "deploys" match "deploy"; words of other languages match as written.
    search_vector: Mapped[str] = mapped_column(
        TSVECTOR, Computed(f"to_tsvector('{FULL_TEXT_CONFIG}', text)", persisted=True))
    created_at: Mapped[datetime] = _created_at()


class AnswerRow(Base):
    """One answer's usage and cost; the question and answer text are not stored."""

    __tablename__ = "answers"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    prompt_version: Mapped[str] = mapped_column(String(64))
    # NULL when the model was not called (no source matched).
    model: Mapped[str | None] = mapped_column(String(255))
    streamed: Mapped[bool] = mapped_column(Boolean)
    answered: Mapped[bool] = mapped_column(Boolean)
    # NULL when the provider did not report them.
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    # US dollars; NULL when the tokens or the model's prices are unknown.
    cost_usd: Mapped[float | None] = mapped_column(Numeric(14, 8, asdecimal=False))
    created_at: Mapped[datetime] = _created_at()

    __table_args__ = (Index("ix_answers_project_id_created_at", "project_id", "created_at"),)


class WidgetRow(Base):
    """A chat widget that websites embed to ask one project."""

    __tablename__ = "widgets"

    # Public: it is in the script tag of the pages that embed the widget.
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    welcome: Mapped[str | None] = mapped_column(Text)
    accent: Mapped[str] = mapped_column(String(7))
    allowed_origins: Mapped[list[str]] = mapped_column(ARRAY(String(255)))
    tags: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    logo_url: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()


class BotRow(Base):
    """A project's assistant in a chat app (Telegram, Slack or WhatsApp)."""

    __tablename__ = "bots"
    __table_args__ = (
        CheckConstraint("kind IN ('telegram', 'slack', 'whatsapp')", name="kind"),
    )

    # Public: it is in the webhook URL the chat app sends messages to.
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(100))
    account: Mapped[str] = mapped_column(String(255))
    # The app's tokens and secrets as JSON, encrypted with ENCRYPTION_KEYS when set.
    credentials: Mapped[str] = mapped_column(EncryptedString())
    webhook_secret: Mapped[str] = mapped_column(EncryptedString(255))
    tags: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = _created_at()
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    last_error_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BotChatRow(Base):
    """The conversation a chat or thread keeps with a bot, so follow-ups work."""

    __tablename__ = "bot_chats"

    bot_id: Mapped[str] = mapped_column(
        ForeignKey("bots.id", ondelete="CASCADE"), primary_key=True)
    chat_key: Mapped[str] = mapped_column(String(255), primary_key=True)
    # Deleting the conversation starts the chat afresh.
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True)


class BotDeliveryRow(Base):
    """A message a chat app delivered, so a delivery sent again is answered once, and a
    chat that sends too many is slowed down. Kept for a week."""

    __tablename__ = "bot_deliveries"
    __table_args__ = (
        # Counting a chat's recent messages, and forgetting old deliveries.
        Index("ix_bot_deliveries_chat", "bot_id", "chat_key", "created_at"),
        Index("ix_bot_deliveries_created_at", "created_at"),
    )

    bot_id: Mapped[str] = mapped_column(
        ForeignKey("bots.id", ondelete="CASCADE"), primary_key=True)
    update_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    chat_key: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = _created_at()


class ConversationRow(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        Index("ix_conversations_project_id_updated_at", "project_id", "updated_at"),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    title: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _created_at()
    # The chat widget it was started in; deleting the widget keeps its conversations.
    widget_id: Mapped[str | None] = mapped_column(
        ForeignKey("widgets.id", ondelete="SET NULL"), index=True)


class ConversationMessageRow(Base):
    """A question or an answer in a conversation, with the sources the answer cited."""

    __tablename__ = "conversation_messages"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(16))
    # NULL for an answer when the documents did not answer.
    content: Mapped[str | None] = mapped_column(Text)
    citations: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, server_default="[]", default=list)
    prompt_version: Mapped[str | None] = mapped_column(String(64))
    search_question: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()
    # Thumbs up or down on an answer, with an optional comment.
    feedback_rating: Mapped[str | None] = mapped_column(String(8))
    feedback_comment: Mapped[str | None] = mapped_column(Text)
    feedback_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("feedback_rating IN ('up', 'down')", name="feedback_rating"),
        Index("ix_conversation_messages_feedback_at", "feedback_at",
              postgresql_where=text("feedback_at IS NOT NULL")),
    )


class JobRow(Base):
    """Processing and indexing one file in the background."""

    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint("status IN ('queued', 'running', 'succeeded', 'failed')", name="status"),
        CheckConstraint("stage IN ('processing', 'indexing')", name="stage"),
        Index("ix_jobs_project_id_created_at", "project_id", "created_at"),
        # Workers look for due jobs: queued ones, and running ones whose lease ran out.
        Index("ix_jobs_run_after", "run_after", postgresql_where=text("status = 'queued'")),
        Index("ix_jobs_locked_until", "locked_until", postgresql_where=text("status = 'running'")),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    # Deleting the file deletes its jobs.
    file_id: Mapped[int] = mapped_column(ForeignKey("files.id", ondelete="CASCADE"), index=True)
    chunk_size: Mapped[int] = mapped_column(Integer)
    overlap_size: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), server_default="queued")
    stage: Mapped[str | None] = mapped_column(String(16))
    progress: Mapped[float] = mapped_column(Float, server_default="0")
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer)
    chunks_count: Mapped[int | None] = mapped_column(Integer)
    # Why the last attempt failed; the details are in the worker's log.
    error_signal: Mapped[str | None] = mapped_column(String(64))
    # A queued job waits until then (retries back off).
    run_after: Mapped[datetime] = _created_at()
    # A running job belongs to its worker until then; after, another may take it.
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WebhookRow(Base):
    """A URL that hears about a project's events."""

    __tablename__ = "webhooks"

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    url: Mapped[str] = mapped_column(Text)
    events: Mapped[list[str]] = mapped_column(ARRAY(String(32)))
    # Signs each delivery, so it is kept, not hashed: encrypted with
    # ENCRYPTION_KEYS when set (an encrypted secret is about 120 characters).
    secret: Mapped[str] = mapped_column(EncryptedString(128))
    description: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()


class WebhookDeliveryRow(Base):
    """One event sent to one webhook, with the outcome of its last attempt."""

    __tablename__ = "webhook_deliveries"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'delivered', 'failed')", name="status"),
        Index("ix_webhook_deliveries_webhook_id_created_at", "webhook_id", "created_at"),
        # Dispatchers look for pending deliveries that are due.
        Index("ix_webhook_deliveries_next_attempt_at", "next_attempt_at",
              postgresql_where=text("status = 'pending'")),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    webhook_id: Mapped[str] = mapped_column(ForeignKey("webhooks.id", ondelete="CASCADE"))
    event: Mapped[str] = mapped_column(String(32))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16), server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    # When a pending delivery is due; a claimed one is not due again for a while.
    next_attempt_at: Mapped[datetime | None] = _created_at()
    response_status: Mapped[int | None] = mapped_column(Integer)
    # Why the last attempt failed, in our words (never the receiver's reply).
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))



class EvaluationRunRow(Base):
    """A `ragolex eval` run's parameters and metrics, for the admin dashboard."""

    __tablename__ = "evaluation_runs"
    __table_args__ = (
        Index("ix_evaluation_runs_tenant_id_created_at", "tenant_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"))
    dataset: Mapped[str] = mapped_column(String(255))
    dataset_version: Mapped[str | None] = mapped_column(String(64))
    cases: Mapped[int] = mapped_column(Integer)
    parameters: Mapped[dict[str, Any]] = mapped_column(JSONB)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONB)
    answer_metrics: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    version: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = _created_at()


class DeckRow(Base):
    """Flashcards to learn by spaced repetition, from a project's documents."""

    __tablename__ = "decks"

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = _created_at()


class CardRow(Base):
    """A flashcard and when it is next due."""

    __tablename__ = "cards"
    __table_args__ = (Index("ix_cards_deck_id_due_at", "deck_id", "due_at"),)

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    deck_id: Mapped[str] = mapped_column(ForeignKey("decks.id", ondelete="CASCADE"))
    # The order cards were added in.
    position: Mapped[int] = mapped_column(Integer)
    front: Mapped[str] = mapped_column(Text)
    back: Mapped[str] = mapped_column(Text)
    # Where the card comes from; kept when the file is deleted, as a reference.
    file_key: Mapped[str | None] = mapped_column(String(255))
    chunk_index: Mapped[int | None] = mapped_column(Integer)
    page: Mapped[int | None] = mapped_column(Integer)
    section: Mapped[str | None] = mapped_column(Text)
    interval_days: Mapped[float] = mapped_column(Float, server_default=text("0"))
    ease: Mapped[float] = mapped_column(Float, server_default=text("2.5"))
    repetitions: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    lapses: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()
