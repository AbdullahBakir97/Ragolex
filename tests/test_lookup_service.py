import pytest

from ragolex.core.errors import FileNotFound, ProcessingFailed, ProjectNotFound
from ragolex.domain.models import Chunk
from ragolex.loaders.registry import LoaderRegistry
from ragolex.services.lookup_service import MAX_READ_CHARACTERS, LookupService
from ragolex.storage.file_storage import FileStorage

from .fakes import FakeUnitOfWork

pytestmark = pytest.mark.anyio


class BrokenLoader:
    def load(self, path, source):
        raise ValueError("unreadable")


@pytest.fixture
def storage(tmp_path):
    return FileStorage(root=tmp_path / "files")


@pytest.fixture
def uow():
    return FakeUnitOfWork()


async def stored(uow, storage, name, content_type, body=b"text"):
    project = await uow.projects.get_or_create("p1")
    key, path = storage.reserve_file("p1", name)
    path.write_bytes(body)
    return await uow.files.add(project_id=project.id, key=key, original_name=name,
                               content_type=content_type, size_bytes=len(body),
                               metadata={"id": "U1"})


def service(uow, storage):
    return LookupService(uow, storage, LoaderRegistry({".pdf": BrokenLoader()}))


async def test_reads_are_bounded_and_clamped(uow, storage):
    record = await stored(uow, storage, "a.txt", "text/plain", b"abcdef")

    part = await service(uow, storage).read_file("p1", record.key, offset=99, limit=10**9)

    assert (part.text, part.offset, part.total, part.next_offset) == ("", 6, 6, None)
    assert MAX_READ_CHARACTERS == 100_000


async def test_unreadable_and_missing_files(uow, storage):
    broken = await stored(uow, storage, "a.pdf", "application/pdf")
    gone = await stored(uow, storage, "b.txt", "text/plain")
    storage.get_file_path("p1", gone.key).unlink()

    with pytest.raises(ProcessingFailed):
        await service(uow, storage).read_file("p1", broken.key)
    with pytest.raises(FileNotFound):
        await service(uow, storage).read_file("p1", gone.key)
    with pytest.raises(FileNotFound):
        await service(uow, storage).read_file("p1", "nope_c.txt")
    with pytest.raises(ProjectNotFound):
        await service(uow, storage).read_file("p2", gone.key)


async def test_finding_needs_metadata_or_a_token(uow, storage):
    record = await stored(uow, storage, "a.txt", "text/plain")
    await uow.chunks.replace_for_file(record, [Chunk(0, "Decision U1 stands.", {"id": "U1"})])
    lookup = service(uow, storage)

    with pytest.raises(ValueError):
        await lookup.find_chunks("p1")
    assert [hit.chunk.index for hit in await lookup.find_chunks("p1", token="u1")] == [0]
    assert await lookup.find_chunks("p1", token="U") == []
    assert [f.key for f in await lookup.find_files("p1", metadata={"id": "U1"})] == [record.key]
