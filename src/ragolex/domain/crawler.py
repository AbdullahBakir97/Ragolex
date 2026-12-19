from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class CrawlOptions:
    """What a source keeps, besides its kind's own rules (repositories only, for now).

    ``include`` names the files to keep by glob pattern (domain.globs), of
    every readable type; empty keeps the kind's usual documents.
    ``exclude`` leaves files out before they are fetched, whatever else
    says. ``max_file_bytes`` leaves out larger files; None keeps the
    crawler's own limit.
    """

    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    max_file_bytes: int | None = None


@dataclass(frozen=True)
class CrawledPage:
    """A page fetched from a website: where it was found, and its content."""

    url: str
    content_type: str
    body: bytes
    # What the file is, for its metadata (domain.file_metadata), e.g. its path.
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class UnreachablePage:
    """A page that could not be fetched this time (an error, not a 404): keep what it had."""

    url: str


class Crawler(Protocol):
    """Fetches a source's pages: a website's, a feed's entries, a repository's documents,
    Notion pages, a Google Drive folder's files."""

    # Whether a page missing from a complete crawl is gone, and its file
    # deleted: true for websites and repositories, false for feeds, which
    # list only their latest entries.
    removes_missing: bool

    def crawl(self, start_url: str, max_pages: int, access_token: str | None = None,
              options: CrawlOptions | None = None) -> AsyncIterator[CrawledPage | UnreachablePage]:
        """The source's pages, up to ``max_pages``.

        ``access_token`` reads a source through its connection (Notion,
        Google Drive); other kinds have none.

        Pages that are gone (404, 410), refused by robots.txt or outside the
        source are not yielded. Raises CrawlFailed when the source cannot be
        read at all.
        """
        ...

    def left_out(self, url: str, start_url: str, options: CrawlOptions) -> bool:
        """Whether ``options`` now leave out a page stored from ``url``.

        A page an exclude pattern covers is deleted at the next sync, even
        one that fails, so widening an exclusion never leaves files behind.
        Kinds without patterns answer False.
        """
        ...

    async def aclose(self) -> None: ...
