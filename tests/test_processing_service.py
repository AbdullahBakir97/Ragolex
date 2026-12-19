import pytest

from ragolex.core.errors import (
    FileNotFound,
    NoTextExtracted,
    ProcessingFailed,
    UnsupportedFileType,
)
from ragolex.domain.models import Document
from ragolex.loaders.registry import LoaderRegistry
from ragolex.services.processing_service import ProcessingService
from ragolex.storage.file_storage import FileStorage

from .fakes import FakeUnitOfWork

pytestmark = pytest.mark.anyio


class FakeLoader:
    def __init__(self, documents=None, error=None):
        self.documents, self.error, self.calls = documents or [], error, []

    def load(self, path, source):
        self.calls.append((path, source))
        if self.error:
            raise self.error
        return self.documents


@pytest.fixture
def storage(tmp_path):
    return FileStorage(root=tmp_path / "files")


@pytest.fixture
def uow():
    return FakeUnitOfWork()


async def uploaded(storage, uow, name="a.txt"):
    """Store and record a file the way UploadService does."""
    project = await uow.projects.get_or_create("p1")
    key, path = storage.reserve_file("p1", name)
    record = await uow.files.add(project_id=project.id, key=key, original_name=name,
                                 content_type="text/plain", size_bytes=0)
    return record, path


def make_service(storage, uow, loader):
    return ProcessingService(storage=storage, loaders=LoaderRegistry({".txt": loader}), uow=uow)


async def test_chunks_are_numbered_stored_and_committed(storage, uow):
    loader = FakeLoader([
        Document("alpha beta gamma delta", {"source": "s", "page": 1}),
        Document("epsilon zeta", {"source": "s", "page": 2}),
    ])
    record, path = await uploaded(storage, uow)

    count = await make_service(storage, uow, loader).process("p1", record.key, 12, 0)

    assert count == 3
    assert loader.calls == [(path, record.key)]
    stored = await uow.chunks.list_for_file(record.id, offset=0, limit=10)
    assert [(c.index, c.text, c.metadata) for c in stored] == [
        (0, "alpha beta", {"source": "s", "page": 1}),
        (1, "gamma delta", {"source": "s", "page": 1}),
        (2, "epsilon zeta", {"source": "s", "page": 2}),
    ]
    assert uow.commits == 1


@pytest.mark.parametrize(("project", "key"), [("p1", "nope.txt"), ("other", "a.txt")])
async def test_unknown_project_or_file_is_not_found(storage, uow, project, key):
    loader = FakeLoader()
    await uploaded(storage, uow)

    with pytest.raises(FileNotFound):
        await make_service(storage, uow, loader).process(project, key, 100, 0)
    assert loader.calls == []


async def test_unsupported_type(storage, uow):
    record, _ = await uploaded(storage, uow, name="a.md")

    with pytest.raises(UnsupportedFileType):
        await make_service(storage, uow, FakeLoader()).process("p1", record.key, 100, 0)


async def test_loader_errors_become_processing_failed_and_nothing_is_saved(storage, uow):
    record, _ = await uploaded(storage, uow)
    cause = RuntimeError("corrupt")

    with pytest.raises(ProcessingFailed) as raised:
        await make_service(storage, uow, FakeLoader(error=cause)).process("p1", record.key, 100, 0)

    assert raised.value.__cause__ is cause
    assert await uow.chunks.count_for_file(record.id) == 0


async def test_blank_documents_raise_no_text(storage, uow):
    record, _ = await uploaded(storage, uow)
    loader = FakeLoader([Document("   "), Document("\n\n")])

    with pytest.raises(NoTextExtracted):
        await make_service(storage, uow, loader).process("p1", record.key, 100, 0)


MARKDOWN = "# Log\n\n| Id | Decision |\n|---|---|\n| U1 | Use tables |\n| U2 | Keep rows whole |\n"


async def structured(storage, uow, project_mode=None, file_mode=None, name="log.md",
                     chunking=None):
    from ragolex.loaders.markdown_loader import MarkdownLoader
    from ragolex.loaders.text_loader import TextLoader

    record, path = await uploaded(storage, uow, name=name)
    path.write_text(MARKDOWN)
    if project_mode:
        await uow.projects.set_chunking(record.project_id, project_mode)
    if file_mode:
        await uow.files.set_chunking(record.project_id, record.key, file_mode)
    service = ProcessingService(storage=storage, uow=uow, loaders=LoaderRegistry(
        {".md": MarkdownLoader(), ".txt": TextLoader()}))
    await service.process("p1", record.key, 1000, 0, chunking=chunking)
    return [c.text for c in await uow.chunks.list_for_file(record.id, offset=0, limit=10)]


async def test_markdown_is_cut_by_size_unless_its_project_says_structure(storage, uow):
    assert len(await structured(storage, uow)) == 1


async def test_the_projects_structure_mode_keeps_table_rows_apart(storage, uow):
    texts = await structured(storage, uow, project_mode="structure")

    assert texts == ["| Id | Decision |\n|---|---|\n| U1 | Use tables |",
                     "| Id | Decision |\n|---|---|\n| U2 | Keep rows whole |"]


async def test_a_files_own_mode_overrides_its_projects(storage, uow):
    assert len(await structured(storage, uow, project_mode="structure", file_mode="size")) == 1
    assert len(await structured(storage, uow, file_mode="structure", name="b.md")) == 2


async def test_processing_with_a_mode_keeps_it_for_the_file(storage, uow):
    texts = await structured(storage, uow, chunking="structure")

    assert len(texts) == 2
    [record] = uow.files.records
    assert record.chunking == "structure"


async def test_other_file_types_are_cut_by_size_in_structure_mode(storage, uow):
    assert len(await structured(storage, uow, project_mode="structure", name="log.txt")) == 1


async def test_a_files_metadata_goes_onto_each_chunk_without_hiding_the_chunkers(storage, uow):
    loader = FakeLoader([Document("alpha", {"source": "s", "page": 1})])
    record, _ = await uploaded(storage, uow)
    await uow.files.set_metadata(record.project_id, record.key,
                                 {"kind": "decision", "status": "active"})

    await make_service(storage, uow, loader).process("p1", record.key, 100, 0)

    [chunk] = await uow.chunks.list_for_file(record.id, offset=0, limit=10)
    assert chunk.metadata == {"kind": "decision", "status": "active", "source": "s", "page": 1}
