"""`ragolex reembed`: embedding chunks again after the model or its prefixes change."""

import pytest

from ragolex import cli

from .fakes import FakeEmbedder
from .test_retrieval_api import upload_and_process


class ClosableEmbedder(FakeEmbedder):
    async def aclose(self) -> None:
        pass


@pytest.fixture
def cli_embedder(monkeypatch):
    """The embedder the command uses; tests set its prefixes."""
    fake = ClosableEmbedder(document_prefix="search_document: ")
    monkeypatch.setattr(cli, "create_embedder", lambda settings: fake)
    return fake


def test_reembeds_stale_chunks_with_progress_and_then_has_nothing_to_do(
        client, embedder, cli_embedder, query, capsys):
    upload_and_process(client)
    client.post("/api/v1/index/demo")  # embedded without a prefix
    assert query("SELECT count(*) FROM chunks WHERE embedded_with = "
                 "'fake-embedder|1536|'") == [(5,)]

    assert cli.main(["reembed"]) == cli.PASSED
    first = capsys.readouterr().out
    assert cli.main(["reembed", "--project", "demo"]) == cli.PASSED
    second = capsys.readouterr().out

    assert "default/demo: 5 of 5 chunks" in first
    assert "default/demo: 5 chunks embedded again." in first
    assert all(text.startswith("search_document: ") for batch in cli_embedder.calls
               for text in batch)
    assert query("SELECT count(*) FROM chunks WHERE embedded_with = "
                 "'fake-embedder|1536|search_document: '") == [(5,)]
    assert "default/demo: up to date." in second
    assert "Done: 0 chunks" in second


def test_reembed_continues_after_an_interruption(client, embedder, monkeypatch, query, capsys):
    upload_and_process(client)
    client.post("/api/v1/index/demo")
    failing = ClosableEmbedder(document_prefix="p: ", fail_on_call=2)
    monkeypatch.setattr(cli, "create_embedder", lambda settings: failing)
    monkeypatch.setenv("EMBEDDING_BATCH_SIZE", "2")
    cli.get_settings.cache_clear()

    with pytest.raises(Exception, match="fake failure"):
        cli.main(["reembed"])
    assert query("SELECT count(*) FROM chunks WHERE embedded_with = "
                 "'fake-embedder|1536|p: '") == [(2,)]

    retry = ClosableEmbedder(document_prefix="p: ")
    monkeypatch.setattr(cli, "create_embedder", lambda settings: retry)
    assert cli.main(["reembed"]) == cli.PASSED

    assert sum(len(batch) for batch in retry.calls) == 3
    assert query("SELECT count(*) FROM chunks WHERE embedded_with = "
                 "'fake-embedder|1536|p: '") == [(5,)]


def test_reembed_names_an_unknown_project_or_tenant(client, cli_embedder, capsys):
    assert cli.main(["reembed", "--project", "nope"]) == cli.FAILED
    assert "None of the projects named exist." in capsys.readouterr().err
    assert cli.main(["reembed", "--tenant", "nobody"]) == cli.FAILED
    assert "There is no tenant 'nobody'." in capsys.readouterr().err


def test_reembed_needs_an_embedding_model(db, monkeypatch, capsys):
    monkeypatch.setattr(cli, "create_embedder", lambda settings: None)

    assert cli.main(["reembed"]) == cli.FAILED
    assert "No embedding model is configured" in capsys.readouterr().err
