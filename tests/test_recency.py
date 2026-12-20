"""Superseded and finished records: left out or ranked lower, and dated in answers."""

import json

import pytest

from ragolex.core.config import Settings, get_settings
from ragolex.domain.models import Chunk, ScoredChunk, SearchFilters
from ragolex.prompts.answer import ANSWER_PROMPT
from ragolex.services.indexing_service import IndexingService
from ragolex.services.search_service import SearchService, _demote

from .fakes import FakeEmbedder, FakeUnitOfWork
from .test_mcp import call, models  # noqa: F401  (a fixture)

TEXTS = [("Vectors live in Qdrant.", {"status": "superseded", "date": "2025-01-10"}),
         ("Vectors live in pgvector.", {"status": "active", "date": "2026-11-02"}),
         ("Vectors were moved, task done.", {"status": "done"}),
         ("Vectors are indexed with HNSW.", {})]


@pytest.fixture
async def uow():
    uow = FakeUnitOfWork()
    project = await uow.projects.get_or_create("p1")
    record = await uow.files.add(project_id=project.id, key="log.md", original_name="log.md",
                                 content_type="text/markdown", size_bytes=0)
    await uow.chunks.replace_for_file(record, [Chunk(i, text, meta)
                                               for i, (text, meta) in enumerate(TEXTS)])
    await IndexingService(uow, FakeEmbedder(), batch_size=10).index("p1")
    return uow


def texts(hits):
    return [hit.chunk.text for hit in hits]


@pytest.mark.anyio
async def test_excluded_statuses_are_left_out_by_default_or_on_request(uow):
    by_default = SearchService(uow, FakeEmbedder(), exclude_statuses=["superseded", "done"])
    plain = SearchService(uow, FakeEmbedder())

    assert len(await plain.search("p1", "vectors", top_k=4)) == 4
    assert texts(await by_default.search("p1", "vectors", top_k=4)) == [
        "Vectors live in pgvector.", "Vectors are indexed with HNSW."]
    asked = await plain.search("p1", "vectors", top_k=4,
                               filters=SearchFilters(exclude_statuses=("done",)))
    assert "Vectors were moved, task done." not in texts(asked)
    # An empty list asked for overrides the server's default.
    everything = await by_default.search("p1", "vectors", top_k=4,
                                         filters=SearchFilters(exclude_statuses=()))
    assert len(everything) == 4


@pytest.mark.anyio
async def test_demoted_statuses_rank_lower(uow):
    service = SearchService(uow, FakeEmbedder(), demote_statuses=["superseded"],
                            demote_factor=0.01)

    hits = await service.search("p1", "Vectors live in Qdrant", top_k=4)

    assert texts(hits)[-1] == "Vectors live in Qdrant."
    assert texts(await SearchService(uow, FakeEmbedder()).search(
        "p1", "Vectors live in Qdrant", top_k=1)) == ["Vectors live in Qdrant."]


def test_demoting_multiplies_the_rank_score():
    hits = [ScoredChunk(file_key="f", chunk=Chunk(i, f"t{i}", meta), score=1.0)
            for i, meta in enumerate([{"status": "superseded"}, {}, {}])]

    # Half of rank 1's score (1/61) is below rank 2's (1/62) and rank 3's (1/63).
    assert [h.chunk.index for h in _demote(hits, ["superseded"], 0.5)] == [1, 2, 0]
    # A slight demotion keeps a far better match ahead.
    assert [h.chunk.index for h in _demote(hits, ["superseded"], 0.99)] == [0, 1, 2]


def test_status_settings_are_comma_separated(monkeypatch):
    assert (Settings().SEARCH_EXCLUDE_STATUSES, Settings().SEARCH_DEMOTE_STATUSES) == ([], [])
    monkeypatch.setenv("SEARCH_EXCLUDE_STATUSES", "superseded, done")
    monkeypatch.setenv("SEARCH_DEMOTE_STATUSES", "draft")

    settings = Settings()

    assert settings.SEARCH_EXCLUDE_STATUSES == ["superseded", "done"]
    assert settings.SEARCH_DEMOTE_STATUSES == ["draft"]
    assert settings.SEARCH_DEMOTE_FACTOR == 0.5


def test_the_model_sees_each_sources_date_and_status():
    source = ScoredChunk(file_key="log.md", score=0.9, chunk=Chunk(
        0, "Vectors live in pgvector.", {"date": "2026-11-02", "status": "active", "page": 2}))

    [_, user] = ANSWER_PROMPT.messages("Where do vectors live?", [source])

    assert '<source id="1" file="log.md" page="2" date="2026-11-02" status="active">' in \
        user.content


def upload(client, text, metadata):
    response = client.post("/api/v1/data/upload/demo", data={"metadata": json.dumps(metadata)},
                           files={"file": (f"{metadata['id']}.txt", text.encode(), "text/plain")})
    file_id = response.json()["file_id"]
    client.post("/api/v1/data/process/demo", json={"file_id": file_id})
    client.post("/api/v1/index/demo")
    return file_id


def test_search_and_ask_leave_out_superseded_records_and_date_their_sources(
        client, embedder, llm, models):  # noqa: F811
    old = upload(client, "Vectors live in Qdrant.",
                 {"id": "U1", "status": "superseded", "date": "2025-01-10"})
    new = upload(client, "Vectors live in pgvector.",
                 {"id": "U2", "status": "active", "date": "2026-11-02"})

    found = client.post("/api/v1/search/demo", json={
        "query": "Where do vectors live?", "filters": {"exclude_status": ["superseded"]}}).json()
    demoted = client.post("/api/v1/search/demo", json={
        "query": "Vectors live in Qdrant", "filters": {"demote_status": ["superseded"]}}).json()
    asked = client.post("/api/v1/ask/demo", json={"question": "Where do vectors live?"}).json()
    via_mcp = call(client, "search_knowledge", project="demo", query="Where do vectors live?",
                   exclude_status=["superseded"])["result"]["content"][0]["text"]

    assert [r["file_id"] for r in found["results"]] == [new]
    assert [r["file_id"] for r in demoted["results"]][0] == new
    dates = {new: "2026-11-02", old: "2025-01-10"}
    assert asked["citations"]
    assert all(c["date"] == dates[c["file_id"]] for c in asked["citations"])
    assert "date 2026-11-02, status active" in via_mcp and old not in via_mcp


def test_the_server_default_leaves_superseded_records_out(client, embedder, monkeypatch):
    monkeypatch.setenv("SEARCH_EXCLUDE_STATUSES", "superseded")
    get_settings.cache_clear()
    upload(client, "Vectors live in Qdrant.", {"id": "U1", "status": "superseded"})
    new = upload(client, "Vectors live in pgvector.", {"id": "U2", "status": "active"})

    default = client.post("/api/v1/search/demo", json={"query": "vectors live"}).json()
    overridden = client.post("/api/v1/search/demo", json={
        "query": "vectors live", "filters": {"exclude_status": []}}).json()

    assert [r["file_id"] for r in default["results"]] == [new]
    assert len(overridden["results"]) == 2


def test_demoted_statuses_match_whatever_their_case():
    hits = [ScoredChunk(file_key="f", chunk=Chunk(i, f"t{i}", meta), score=1.0)
            for i, meta in enumerate([{"status": "Superseded"}, {}, {"status": True}])]

    assert [h.chunk.index for h in _demote(hits, ["superseded"], 0.5)] == [1, 2, 0]
    assert [h.chunk.index for h in _demote(hits, ["SUPERSEDED", "TRUE"], 0.5)] == [1, 0, 2]


@pytest.mark.parametrize("asked", ["superseded", "Superseded", "SUPERSEDED"])
def test_excluded_statuses_match_whatever_their_case(client, embedder, asked):
    old = upload(client, "Vectors live in Qdrant.", {"id": "U1", "status": "Superseded"})
    new = upload(client, "Vectors live in pgvector.", {"id": "U2", "status": "active"})

    found = client.post("/api/v1/search/demo", json={
        "query": "Where do vectors live?", "filters": {"exclude_status": [asked]}}).json()
    demoted = client.post("/api/v1/search/demo", json={
        "query": "Vectors live in Qdrant", "filters": {"demote_status": [asked]}}).json()

    assert [r["file_id"] for r in found["results"]] == [new]
    assert [r["file_id"] for r in demoted["results"]] == [new, old]
