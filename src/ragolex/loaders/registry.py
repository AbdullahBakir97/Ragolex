from collections.abc import Mapping
from pathlib import PurePath

from ragolex.core.errors import UnsupportedFileType
from ragolex.domain.file_types import CODE_LANGUAGES, DATA_TYPES
from ragolex.domain.ocr import OcrEngine

from .base import DocumentLoader
from .code_loader import CodeLoader
from .docx_loader import DocxLoader
from .html_loader import HtmlLoader
from .markdown_loader import MarkdownLoader
from .pdf_loader import PdfLoader
from .text_loader import TextLoader


class LoaderRegistry:
    """Chooses a document loader by file extension (case-insensitive).

    Supporting a new file type means registering a loader here; nothing
    that uses the registry has to change.
    """

    def __init__(self, loaders: Mapping[str, DocumentLoader]):
        self._loaders = {extension.lower(): loader for extension, loader in loaders.items()}

    @property
    def extensions(self) -> frozenset[str]:
        return frozenset(self._loaders)

    def get(self, file_name: str) -> DocumentLoader:
        extension = PurePath(file_name).suffix.lower()
        try:
            return self._loaders[extension]
        except KeyError:
            raise UnsupportedFileType() from None


def default_loader_registry(ocr: OcrEngine | None = None) -> LoaderRegistry:
    """Every supported file type; with ``ocr``, scanned PDF pages are read too."""
    markdown, html, text = MarkdownLoader(), HtmlLoader(), TextLoader()
    code = {language: CodeLoader(language) for language in set(CODE_LANGUAGES.values())}
    return LoaderRegistry({
        **{extension: code[language] for extension, language in CODE_LANGUAGES.items()},
        ".txt": text,
        ".md": markdown,
        ".markdown": markdown,
        ".html": html,
        ".htm": html,
        ".pdf": PdfLoader(ocr),
        ".docx": DocxLoader(),
        # Data and scripts are read as plain text.
        **{extension: text for extension in DATA_TYPES},
    })
