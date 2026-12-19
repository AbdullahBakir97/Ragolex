"""Ids such as U544, O-128, C-61 and L-10 in hybrid search, and FTS_CONFIG."""

import asyncio

import pytest
from alembic import command
from sqlalchemy import make_url
from sqlalchemy import text as sql_text
from sqlalchemy.ext.asyncio import AsyncSession

from ragolex.core.config import Settings, get_settings
from ragolex.domain.search import HybridSettings, exact_terms
from ragolex.persistence.database import (
    TextConfigUnknown,
    create_engine,
    match_text_config,
    stored_text_config,
)
from ragolex.persistence.repositories import SqlChunkRepository

from .conftest import TEST_DATABASE_URL, _ensure_database, alembic_config
from .fakes import FakeEmbedder

PARAGRAPHS = ["Card O-128 is the fire golem of the north.",
              "Card C-128 is the ice golem of the south.",
              "The o key opens the vault at -128 degrees.",
              "Decision U544 chose pgvector; U5440 is another one."]


def test_exact_terms_are_ids_mixing_letters_and_digits():
    query = "What did U544 say about O-128, c-61 and (L-10)? Also v2 in 2026, the x-ray, U544."

    assert exact_terms(query) == ["U544", "O-128", "c-61", "L-10", "v2"]
    assert exact_terms("no ids here, only 2026") == []
    assert len(exact_terms(" ".join(f"A{n}" for n in range(30)))) == 10


def test_full_text_search_splits_hyphenated_ids_but_not_plain_ones(query):
    [(words,)] = query("SELECT to_tsvector('english', 'U544 O-128 C-61 L-10')::text")

    # U544 stays one word; O-128 becomes "o" and "-128", so on its own it is not exact.
    assert "'u544':1" in words
    assert "'o':2" in words and "'-128':3" in words and "'o-128'" not in words


def search(db, question, hybrid):
    async def run():
        engine = create_engine(db)
        try:
            async with engine.connect() as connection:
                project_id = await connection.scalar(
                    sql_text("SELECT id FROM projects WHERE name = 'ids'"))
            async with engine.connect() as connection:
                async with AsyncSession(bind=connection) as session:
                    hits = await SqlChunkRepository(session).search(
                        project_id, FakeEmbedder().vector(question), top_k=4, min_score=None,
                        query=question, hybrid=hybrid)
                    return [hit.chunk.text for hit in hits]
        finally:
            await engine.dispose()
    return asyncio.run(run())


@pytest.fixture
def indexed(client, embedder, db):
    response = client.post("/api/v1/data/upload/ids", files={
        "file": ("cards.txt", "\n\n".join(PARAGRAPHS).encode(), "text/plain")})
    file_id = response.json()["file_id"]
    client.post("/api/v1/data/process/ids", json={"file_id": file_id, "chunk_size": 60,
                                                  "overlap_size": 0})
    client.post("/api/v1/index/ids")
    return db


def test_the_exact_list_puts_the_chunk_naming_the_id_first(indexed):
    words_only = HybridSettings(vector_weight=0)
    with_exact = HybridSettings(vector_weight=0, exact_weight=1)

    loose = search(indexed, "O-128", words_only)
    exact = search(indexed, "O-128", with_exact)

    # Matching its words, O-128 also finds C-128 and a lone "o" with "-128".
    assert {PARAGRAPHS[1], PARAGRAPHS[2]} <= set(loose)
    assert exact[0] == PARAGRAPHS[0]


def test_plain_ids_already_match_as_words(indexed):
    hits = search(indexed, "U544", HybridSettings(vector_weight=0))

    assert hits[0] == PARAGRAPHS[3]


def test_weights_change_the_fusion(indexed):
    # With the text list off, the order is the vector list's alone.
    vector_only = search(indexed, "fire golem", HybridSettings(text_weight=0))
    default = search(indexed, "fire golem", HybridSettings())

    assert vector_only[0] == default[0] == PARAGRAPHS[0]


def test_the_search_endpoint_uses_the_exact_weight_setting(client, indexed, monkeypatch):
    monkeypatch.setenv("SEARCH_EXACT_WEIGHT", "2")
    monkeypatch.setenv("SEARCH_VECTOR_WEIGHT", "0")
    get_settings.cache_clear()

    hits = client.post("/api/v1/search/ids", json={"query": "O-128", "top_k": 1}).json()

    assert hits["results"][0]["text"] == PARAGRAPHS[0]


def test_search_settings_default_to_todays_ranking():
    settings = Settings()

    assert settings.hybrid == HybridSettings(text_config="english", vector_weight=1.0,
                                             text_weight=1.0, exact_weight=0.0)


@pytest.mark.parametrize("value", ["English", "simple;drop", "", "x" * 64])
def test_fts_config_must_be_a_configuration_name(monkeypatch, value):
    monkeypatch.setenv("FTS_CONFIG", value)

    with pytest.raises(ValueError):
        Settings()


# Changing the column is a schema change, so these tests use a database of their own.
_url = make_url(TEST_DATABASE_URL)
FTS_DATABASE_URL = _url.set(database=f"{_url.database}_fts").render_as_string(
    hide_password=False)


async def _run(sql):
    engine = create_engine(FTS_DATABASE_URL)
    try:
        async with engine.begin() as connection:
            result = await connection.execute(sql_text(sql))
            return result.all() if result.returns_rows else None
    finally:
        await engine.dispose()


async def _match(config):
    engine = create_engine(FTS_DATABASE_URL)
    try:
        return await match_text_config(engine, config), await stored_text_config(engine)
    finally:
        await engine.dispose()


@pytest.fixture
def fts_db():
    asyncio.run(_ensure_database(FTS_DATABASE_URL))
    command.upgrade(alembic_config(FTS_DATABASE_URL), "head")
    asyncio.run(_run("INSERT INTO tenants (name) VALUES ('default') ON CONFLICT DO NOTHING"))
    asyncio.run(_run("INSERT INTO projects (tenant_id, name, storage_name) SELECT id, 'p', 'p' "
                     "FROM tenants ON CONFLICT DO NOTHING"))
    asyncio.run(_run("INSERT INTO files (project_id, key, original_name, content_type, "
                     "size_bytes) SELECT id, 'k', 'k', 'text/plain', 1 FROM projects"))
    asyncio.run(_run("INSERT INTO chunks (file_id, project_id, chunk_index, text) "
                     "SELECT id, project_id, 0, 'Decisions were made' FROM files"))
    yield
    asyncio.run(_match("english"))
    asyncio.run(_run("TRUNCATE tenants, projects, files, chunks RESTART IDENTITY CASCADE"))


def test_changing_fts_config_rebuilds_the_column_losslessly(fts_db):
    assert asyncio.run(_match("english")) == (None, "english")

    assert asyncio.run(_match("simple")) == ("english", "simple")
    assert asyncio.run(_run("SELECT search_vector::text FROM chunks")) == [
        ("'decisions':1 'made':3 'were':2",)]
    [(index,)] = asyncio.run(_run(
        "SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_chunks_search_vector'"))
    assert "gin" in index
    assert asyncio.run(_match("simple")) == (None, "simple")


def test_an_unknown_fts_config_is_refused(fts_db):
    with pytest.raises(TextConfigUnknown, match="klingon"):
        asyncio.run(_match("klingon"))
    assert asyncio.run(_match("english")) == (None, "english")
