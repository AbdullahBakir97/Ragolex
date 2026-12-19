import pytest

from ragolex.core.errors import EmbeddingFailed, FileNotFound, ProjectNotFound
from ragolex.domain.models import Chunk
from ragolex.services.indexing_service import IndexingService

from .fakes import FakeEmbedder, FakeUnitOfWork

pytestmark = pytest.mark.anyio


@pytest.fixture
def uow():
    return FakeUnitOfWork()


async def add_chunks(uow, key, texts, project="p1"):
    project = await uow.projects.get_or_create(project)
    record = await uow.files.add(project_id=project.id, key=key, original_name=key,
                                 content_type="text/plain", size_bytes=0)
    await uow.chunks.replace_for_file(record, [Chunk(i, text) for i, text in enumerate(texts)])
    return record


async def test_embeds_all_chunks_in_batches_and_commits_each(uow):
    await add_chunks(uow, "a_1.txt", ["a", "b", "c"])
    await add_chunks(uow, "b_2.txt", ["d", "e"])
    embedder = FakeEmbedder()

    result = await IndexingService(uow, embedder, batch_size=2).index("p1")

    assert (result.embedded_count, result.chunks_count) == (5, 5)
    assert embedder.calls == [["a", "b"], ["c", "d"], ["e"]]
    assert uow.commits == 3
    assert await uow.chunks.count_embedded_for_project(1) == 5


async def test_indexing_again_embeds_only_new_chunks(uow):
    await add_chunks(uow, "a_1.txt", ["a", "b"])
    embedder = FakeEmbedder()
    service = IndexingService(uow, embedder, batch_size=10)
    await service.index("p1")
    await add_chunks(uow, "b_2.txt", ["new"])

    again = await service.index("p1")
    nothing_left = await service.index("p1")

    assert (again.embedded_count, again.chunks_count) == (1, 3)
    assert (nothing_left.embedded_count, nothing_left.chunks_count) == (0, 3)
    assert embedder.calls == [["a", "b"], ["new"]]


async def test_a_failure_keeps_finished_batches_and_a_retry_continues(uow):
    await add_chunks(uow, "a_1.txt", ["a", "b", "c"])
    service = IndexingService(uow, FakeEmbedder(fail_on_call=2), batch_size=1)

    with pytest.raises(EmbeddingFailed):
        await service.index("p1")
    assert await uow.chunks.count_embedded_for_project(1) == 1

    retry = await IndexingService(uow, FakeEmbedder(), batch_size=1).index("p1")
    assert retry.embedded_count == 2
    assert await uow.chunks.count_embedded_for_project(1) == 3


async def test_can_index_a_single_file(uow):
    await add_chunks(uow, "a_1.txt", ["a", "b"])
    await add_chunks(uow, "b_2.txt", ["c"])
    embedder = FakeEmbedder()

    result = await IndexingService(uow, embedder, batch_size=10).index("p1", file_key="b_2.txt")

    assert (result.embedded_count, result.chunks_count) == (1, 1)
    assert embedder.calls == [["c"]]


async def test_other_projects_are_left_alone(uow):
    await add_chunks(uow, "a_1.txt", ["mine"], project="p1")
    await add_chunks(uow, "b_2.txt", ["theirs"], project="p2")
    embedder = FakeEmbedder()

    await IndexingService(uow, embedder, batch_size=10).index("p1")

    assert embedder.calls == [["mine"]]


async def test_project_without_chunks_needs_no_embedding_calls(uow):
    await uow.projects.get_or_create("p1")
    embedder = FakeEmbedder()

    result = await IndexingService(uow, embedder, batch_size=10).index("p1")

    assert (result.embedded_count, result.chunks_count) == (0, 0)
    assert embedder.calls == []


async def test_unknown_project_or_file(uow):
    await add_chunks(uow, "a_1.txt", ["a"])
    service = IndexingService(uow, FakeEmbedder(), batch_size=10)

    with pytest.raises(ProjectNotFound):
        await service.index("missing")
    with pytest.raises(FileNotFound):
        await service.index("p1", file_key="missing.txt")


async def test_chunks_are_embedded_with_the_document_prefix_and_its_version(uow):
    await add_chunks(uow, "a_1.txt", ["alpha", "beta"])
    embedder = FakeEmbedder(document_prefix="search_document: ")

    await IndexingService(uow, embedder, batch_size=10).index("p1")

    assert embedder.calls == [["search_document: alpha", "search_document: beta"]]
    assert {row.embedded_with for row in uow.chunks.rows} == {
        f"fake-embedder|{embedder.dimensions}|search_document: "}


async def test_stale_embeddings_are_made_again_only_when_asked(uow):
    await add_chunks(uow, "a_1.txt", ["alpha", "beta"])
    await IndexingService(uow, FakeEmbedder(), batch_size=10).index("p1")
    prefixed = FakeEmbedder(document_prefix="search_document: ")
    service = IndexingService(uow, prefixed, batch_size=1)

    assert await service.count_stale("p1") == 2
    assert (await service.index("p1")).embedded_count == 0  # not stale_too: nothing missing
    again = await service.index("p1", stale_too=True)
    after = await service.index("p1", stale_too=True)

    assert (again.embedded_count, after.embedded_count) == (2, 0)
    assert prefixed.calls == [["search_document: alpha"], ["search_document: beta"]]
    assert await service.count_stale("p1") == 0


async def test_embeddings_without_a_recorded_version_are_stale(uow):
    await add_chunks(uow, "a_1.txt", ["alpha"])
    [row] = uow.chunks.rows
    row.embedding = [1.0] * 3  # embedded before versions were kept

    service = IndexingService(uow, FakeEmbedder(), batch_size=10)

    assert await service.count_stale("p1") == 1
    assert (await service.index("p1", stale_too=True)).embedded_count == 1


async def test_counting_stale_chunks_of_an_unknown_project(uow):
    with pytest.raises(ProjectNotFound):
        await IndexingService(uow, FakeEmbedder(), batch_size=1).count_stale("nope")


async def test_a_chunks_context_is_embedded_before_its_text_but_not_stored(uow):
    project = await uow.projects.get_or_create("p1")
    record = await uow.files.add(project_id=project.id, key="log.md", original_name="log.md",
                                 content_type="text/markdown", size_bytes=0)
    await uow.chunks.replace_for_file(record, [
        Chunk(0, "| U1 | row |", {"context": "Decisions > 2026"}), Chunk(1, "plain")])
    embedder = FakeEmbedder(document_prefix="search_document: ")

    await IndexingService(uow, embedder, batch_size=10).index("p1")

    assert embedder.calls == [["search_document: Decisions > 2026\n\n| U1 | row |",
                               "search_document: plain"]]
    assert [row.chunk.text for row in uow.chunks.rows] == ["| U1 | row |", "plain"]
