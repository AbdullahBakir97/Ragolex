"""A separate model for answers, a budget for its sources, and citations that say where."""

import pytest

from ragolex.core.config import Settings
from ragolex.domain.models import Chunk, ScoredChunk
from ragolex.llm.factory import create_ask_llm
from ragolex.services.answer_service import within_budget

from .fakes import FakeLLM

LOG = ("# Decisions\n\n## 2026\n\n| Id | Decision | Date |\n|---|---|---|\n"
       "| U544 | Store vectors in pgvector | 2026-11-02 |\n"
       "| U545 | Rerank on the CPU | 2026-11-20 |\n")


def test_answers_use_the_llm_settings_unless_llm_ask_sets_its_own(monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "http://ollama:11434/v1")
    monkeypatch.setenv("LLM_MODEL", "llama3.1")
    assert create_ask_llm(Settings()) is None

    monkeypatch.setenv("LLM_ASK_MODEL", "qwen2.5:14b")
    monkeypatch.setenv("LLM_ASK_MAX_TOKENS", "600")
    ask = create_ask_llm(Settings())

    assert ask is not None and ask.model == "qwen2.5:14b"
    assert Settings().LLM_ASK_CONTEXT_TOKENS == 0


def test_llm_ask_settings_may_be_empty(monkeypatch):
    monkeypatch.setenv("LLM_ASK_BASE_URL", "")
    monkeypatch.setenv("LLM_ASK_MAX_TOKENS", "")

    settings = Settings()

    assert (settings.LLM_ASK_BASE_URL, settings.LLM_ASK_MAX_TOKENS) == (None, None)
    assert not settings.ask_llm_separate


def source(text):
    return ScoredChunk(file_key="f", chunk=Chunk(0, text), score=0.9)


@pytest.mark.parametrize(("tokens", "kept"), [(0, 3), (25, 1), (50, 2), (75, 3), (1, 1)])
def test_sources_are_kept_best_first_within_the_budget(tokens, kept):
    sources = [source("x" * 100) for _ in range(3)]  # 25 tokens each

    assert len(within_budget(sources, tokens)) == kept


def ask_log(client):
    client.patch("/api/v1/projects/demo/settings", json={"chunking": "structure"})
    response = client.post("/api/v1/data/upload/demo",
                           files={"file": ("decisions.md", LOG.encode(), "text/markdown")})
    file_id = response.json()["file_id"]
    client.post("/api/v1/data/process/demo", json={"file_id": file_id})
    client.post("/api/v1/index/demo")
    return file_id


def test_answers_come_from_the_ask_model_and_cite_the_exact_row(client, embedder, llm):
    file_id = ask_log(client)
    client.app.state.ask_llm = answering = FakeLLM("Vectors live in pgvector [1].")
    try:
        answer = client.post("/api/v1/ask/demo",
                             json={"question": "U544 store vectors pgvector decision"}).json()
    finally:
        client.app.state.ask_llm = None

    assert answer["answer"] == "Vectors live in pgvector [1]."
    assert answering.calls and not llm.calls
    [cited] = answer["citations"]
    assert cited["row_key"] == "U544"
    assert cited["section"] == "Decisions > 2026"
    assert cited["location"] == f"{file_id} > Decisions > 2026 > row U544"


def test_a_conversation_keeps_where_its_sources_are(client, embedder):
    file_id = ask_log(client)
    client.app.state.ask_llm = FakeLLM("Vectors live in pgvector [1].")
    try:
        conversation = client.post("/api/v1/projects/demo/conversations").json()["id"]
        client.post("/api/v1/ask/demo", json={"question": "U544 store vectors pgvector decision",
                                               "conversation_id": conversation})
    finally:
        client.app.state.ask_llm = None

    messages = client.get(f"/api/v1/projects/demo/conversations/{conversation}").json()[
        "messages"]
    [cited] = messages[-1]["citations"]
    assert (cited["row_key"], cited["location"]) == (
        "U544", f"{file_id} > Decisions > 2026 > row U544")


def test_the_mcp_ask_tool_names_rows(client, embedder):
    from .test_mcp import call

    ask_log(client)
    client.app.state.embedder = embedder
    client.app.state.ask_llm = FakeLLM("Vectors live in pgvector [1].")
    try:
        text = call(client, "ask", project="demo",
                    question="U544 store vectors pgvector decision")["result"]["content"][0]["text"]
    finally:
        client.app.state.ask_llm = None

    assert "section Decisions > 2026, row U544" in text
