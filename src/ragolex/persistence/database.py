import re
from typing import Any

import anyio
from opentelemetry import metrics, trace
from opentelemetry.context import Context
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from ragolex.core.config import MAX_INDEXED_DIMENSIONS


def create_engine(url: str) -> AsyncEngine:
    # pool_pre_ping replaces connections the database has closed (e.g. after
    # a restart) instead of failing the next request.
    return create_async_engine(url, pool_pre_ping=True)


class _InTraceTracer(trace.Tracer):
    """Starts spans only inside a trace.

    A query outside any request or job, such as a worker polling for work,
    would otherwise be a trace of its own, every second.
    """

    def __init__(self, tracer: trace.Tracer):
        self._tracer = tracer

    def start_span(self, name: str, context: Context | None = None,
                   *args: Any, **kwargs: Any) -> trace.Span:
        if not trace.get_current_span(context).get_span_context().is_valid:
            return trace.INVALID_SPAN
        return self._tracer.start_span(name, context, *args, **kwargs)

    def start_as_current_span(self, name: str, context: Context | None = None,
                              *args: Any, **kwargs: Any) -> Any:
        return self._tracer.start_as_current_span(name, context, *args, **kwargs)


def trace_engine(engine: AsyncEngine) -> None:
    """Put each query of the engine in a span of the current trace (needs the tracing extra)."""
    from opentelemetry.instrumentation.sqlalchemy.engine import EngineTracer

    usage = metrics.get_meter(__name__).create_up_down_counter(
        "db.client.connections.usage", unit="connections")
    EngineTracer(_InTraceTracer(trace.get_tracer(__name__)), engine.sync_engine, usage)


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    # expire_on_commit=False keeps loaded objects usable after commit, which
    # async code needs because it cannot lazily reload attributes.
    return async_sessionmaker(engine, expire_on_commit=False)


async def is_database_available(engine: AsyncEngine, timeout_seconds: float = 3.0) -> bool:
    """Whether the database answers a trivial query within the timeout."""
    try:
        with anyio.fail_after(timeout_seconds):
            async with engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
    except Exception:
        return False
    return True


async def stored_embedding_dimensions(engine: AsyncEngine,
                                      timeout_seconds: float = 3.0) -> int | None:
    """Length of chunks.embedding in the database.

    None when it cannot be told: the database is unreachable or not
    migrated yet.
    """
    # For a vector column, the type modifier is its number of dimensions.
    query = text("SELECT atttypmod FROM pg_attribute "
                 "WHERE attrelid = to_regclass('chunks') AND attname = 'embedding' "
                 "AND NOT attisdropped")
    try:
        with anyio.fail_after(timeout_seconds):
            async with engine.connect() as connection:
                return await connection.scalar(query)
    except Exception:
        return None


async def count_embeddings(engine: AsyncEngine) -> int:
    """Chunks that have an embedding."""
    async with engine.connect() as connection:
        return await connection.scalar(
            text("SELECT count(*) FROM chunks WHERE embedding IS NOT NULL"))


async def resize_embeddings(engine: AsyncEngine, dimensions: int) -> int:
    """Make chunks.embedding hold vectors of ``dimensions``; returns how many were cleared.

    Vectors of another length come from another model and cannot be compared
    with new ones, so all are cleared. The chunks stay; indexing embeds them
    again. Runs in one transaction, index included.
    """
    if not 0 < dimensions <= MAX_INDEXED_DIMENSIONS:
        raise ValueError(f"dimensions must be 1-{MAX_INDEXED_DIMENSIONS}, not {dimensions}")
    async with engine.begin() as connection:
        cleared = await connection.scalar(
            text("SELECT count(*) FROM chunks WHERE embedding IS NOT NULL"))
        await connection.execute(text("DROP INDEX IF EXISTS ix_chunks_embedding"))
        # The length is a validated int; DDL cannot take it as a parameter.
        await connection.execute(text(
            f"ALTER TABLE chunks ALTER COLUMN embedding TYPE vector({dimensions}) USING NULL"))
        await connection.execute(text(
            "CREATE INDEX ix_chunks_embedding ON chunks "
            "USING hnsw (embedding vector_cosine_ops)"))
    return cleared


_TEXT_CONFIG_QUERY = text(
    "SELECT pg_get_expr(d.adbin, d.adrelid) FROM pg_attrdef d "
    "JOIN pg_attribute a ON a.attrelid = d.adrelid AND a.attnum = d.adnum "
    "WHERE d.adrelid = to_regclass('chunks') AND a.attname = 'search_vector'")


def _config_of(expression: str | None) -> str | None:
    """The configuration in a generated column's expression, to_tsvector('english'::...)."""
    match = re.search(r"to_tsvector\('([^']+)'", expression or "")
    return match.group(1) if match else None


async def stored_text_config(engine: AsyncEngine) -> str | None:
    """The text search configuration chunks.search_vector is computed with.

    None when it cannot be told: the database is unreachable or not migrated.
    """
    try:
        async with engine.connect() as connection:
            return _config_of(await connection.scalar(_TEXT_CONFIG_QUERY))
    except Exception:
        return None


class TextConfigUnknown(RuntimeError):
    """FTS_CONFIG names a text search configuration PostgreSQL does not have."""


async def match_text_config(engine: AsyncEngine, wanted: str) -> str | None:
    """Make chunks.search_vector use the text search configuration ``wanted``.

    The column is derived from each chunk's text, so changing it loses
    nothing: it is rebuilt, with its index, in one transaction. Returns the
    configuration it had, or None when nothing changed (including when the
    database cannot be asked). TextConfigUnknown when PostgreSQL has no such
    configuration.
    """
    stored = await stored_text_config(engine)
    if stored is None or stored == wanted:
        return None
    async with engine.begin() as connection:
        if not await connection.scalar(text("SELECT 1 FROM pg_ts_config WHERE cfgname = :name"),
                                       {"name": wanted}):
            raise TextConfigUnknown(
                f"FTS_CONFIG is {wanted!r}, which PostgreSQL does not have; "
                "`SELECT cfgname FROM pg_ts_config` lists those it has (simple, english, "
                "german...)")
        # Another app starting at the same time waits here, then finds it done.
        await connection.execute(text("LOCK TABLE chunks IN ACCESS EXCLUSIVE MODE"))
        if _config_of(await connection.scalar(_TEXT_CONFIG_QUERY)) == wanted:
            return None
        await connection.execute(text("DROP INDEX IF EXISTS ix_chunks_search_vector"))
        await connection.execute(text("ALTER TABLE chunks DROP COLUMN search_vector"))
        # The name was found in pg_ts_config above; DDL cannot take it as a parameter.
        await connection.execute(text(
            f"ALTER TABLE chunks ADD COLUMN search_vector tsvector GENERATED ALWAYS AS "
            f"(to_tsvector('{wanted}', text)) STORED"))
        await connection.execute(text(
            "CREATE INDEX ix_chunks_search_vector ON chunks USING gin (search_vector)"))
    return stored


class EmbeddingDimensionsMismatch(RuntimeError):
    """Stored vectors have another length than the one configured."""


async def match_embedding_dimensions(engine: AsyncEngine, wanted: int) -> int | None:
    """Make chunks.embedding fit vectors of ``wanted`` dimensions.

    With no vectors stored yet, a column of another length is resized, since
    nothing is lost, and its old length is returned. With vectors stored,
    EmbeddingDimensionsMismatch names the command that resizes it. Returns
    None when nothing changed, including when the database cannot be asked.
    """
    stored = await stored_embedding_dimensions(engine)
    if stored is None or stored == wanted:
        return None
    embedded = await count_embeddings(engine)
    if embedded:
        raise EmbeddingDimensionsMismatch(
            f"EMBEDDING_DIMENSIONS is {wanted}, but the database stores {embedded} vectors of "
            f"{stored} dimensions. Set it back to {stored}, or switch to {wanted} with "
            f"`ragolex resize-embeddings` (with Docker: `docker compose run --rm app "
            f"ragolex resize-embeddings`), which clears the stored vectors so the projects "
            f"can be indexed again with the new model.")
    await resize_embeddings(engine, wanted)
    return stored
