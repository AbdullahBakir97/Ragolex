import logging
from collections.abc import Sequence
from dataclasses import replace
from typing import Literal

from ragolex.core.errors import FileNotFound, ProjectNotFound, RerankFailed
from ragolex.core.tracing import annotate, span
from ragolex.domain.embedder import Embedder
from ragolex.domain.models import ScoredChunk, SearchFilters
from ragolex.domain.repositories import UnitOfWork
from ragolex.domain.reranker import Reranker
from ragolex.domain.search import HybridSettings

logger = logging.getLogger(__name__)

SearchMode = Literal["hybrid", "vector"]

# Demoting: how many results are fetched per one wanted, and at most; and the
# rank fusion constant the demoted ones' rank scores are computed with.
DEMOTE_CANDIDATES_PER_RESULT = 3
MAX_DEMOTE_FETCHED = 100
DEMOTE_RANK_K = 60


class SearchService:
    """Finds the chunks of a project that best match a question.

    In hybrid mode, chunks that share the question's words count as well as
    chunks close to it in meaning; in vector mode only meaning counts. With
    a reranker, the best ``rerank_candidates`` results are reordered by it
    and the best ``top_k`` of them kept; if it fails, the search order stays.
    The query is embedded with the embedder's query prefix; full-text search
    and the reranker see it as written.
    """

    def __init__(self, uow: UnitOfWork, embedder: Embedder, mode: SearchMode = "hybrid",
                 reranker: Reranker | None = None, rerank_candidates: int = 20,
                 hybrid: HybridSettings | None = None,
                 exclude_statuses: Sequence[str] = (), demote_statuses: Sequence[str] = (),
                 demote_factor: float = 0.5):
        self.uow = uow
        self.hybrid = hybrid
        self.exclude_statuses = tuple(exclude_statuses)
        self.demote_statuses = tuple(demote_statuses)
        self.demote_factor = demote_factor
        self.embedder = embedder
        self.mode = mode
        self.reranker = reranker
        self.rerank_candidates = rerank_candidates

    async def search(self, project_name: str, query: str, top_k: int,
                     min_score: float | None = None,
                     filters: SearchFilters | None = None) -> list[ScoredChunk]:
        """The best matching indexed chunks, best first.

        Chunks that are not indexed yet are not searched. A project with no
        indexed chunks returns no results without calling the embedder.
        ``filters`` narrows the chunks searched; a file it names that the
        project does not have raises FileNotFound.
        """
        filters = self._with_status_defaults(filters)
        project = await self.uow.projects.get_by_name(project_name)
        if project is None:
            raise ProjectNotFound()
        for key in filters.file_keys if filters else ():
            if await self.uow.files.get_by_key(project.id, key) is None:
                raise FileNotFound(f"No file {key!r} in the project")
        if await self.uow.chunks.count_embedded_for_project(project.id) == 0:
            return []

        with span("search.embed_query", model=self.embedder.model):
            [vector] = await self.embedder.embed([self.embedder.query_prefix + query])
        fetched = max(top_k, self.rerank_candidates) if self.reranker else top_k
        demoted = filters.demote_statuses if filters else ()
        if demoted:
            # Results that move down leave room for others: fetch more to choose from.
            fetched = max(fetched, min(top_k * DEMOTE_CANDIDATES_PER_RESULT, MAX_DEMOTE_FETCHED))
        with span("search.query", mode=self.mode, top_k=fetched) as current:
            hits = await self.uow.chunks.search(
                project.id, vector, top_k=fetched, min_score=min_score,
                query=query if self.mode == "hybrid" else None, filters=filters,
                hybrid=self.hybrid)
            annotate(current, results=len(hits))
        if self.reranker is not None and len(hits) > 1:
            with span("search.rerank", model=self.reranker.model, candidates=len(hits)):
                hits = await self._rerank(self.reranker, query, hits)
        if demoted:
            hits = _demote(hits, demoted, self.demote_factor)
        return hits[:top_k]

    def _with_status_defaults(self, filters: SearchFilters | None) -> SearchFilters | None:
        """The filters with the server's status defaults where they say nothing."""
        exclude = filters.exclude_statuses if filters else None
        demote = filters.demote_statuses if filters else None
        if exclude is not None and demote is not None:
            return filters
        exclude = self.exclude_statuses if exclude is None else exclude
        demote = self.demote_statuses if demote is None else demote
        if filters is None:
            if not exclude and not demote:
                return None
            return SearchFilters(exclude_statuses=exclude, demote_statuses=demote)
        return replace(filters, exclude_statuses=exclude, demote_statuses=demote)

    @staticmethod
    async def _rerank(reranker: Reranker, query: str,
                      hits: list[ScoredChunk]) -> list[ScoredChunk]:
        try:
            scores = await reranker.rerank(query, [hit.chunk.text for hit in hits])
        except RerankFailed:
            logger.warning("Reranking with %s failed; the search order is kept.",
                           reranker.model, exc_info=True)
            return hits
        # A stable sort keeps the search order between equal scores.
        order = sorted(range(len(hits)), key=lambda index: -scores[index])
        return [hits[index] for index in order]


def _demote(hits: list[ScoredChunk], statuses: Sequence[str], factor: float) -> list[ScoredChunk]:
    """The hits reordered with those of a demoted status ranked lower.

    Each hit scores 1 / (60 + its rank), as in rank fusion, times ``factor``
    when its status is demoted: with 0.5, a superseded record first in the
    search falls behind the 60th of the others, while one far ahead of the
    rest can stay ahead. A stable sort keeps the search order among equals.
    Statuses match whatever their case: ``Superseded`` is ``superseded``.
    """
    demoted = {status.lower() for status in statuses}

    def score(index: int) -> float:
        status = hits[index].chunk.metadata.get("status")
        is_demoted = status is not None and str(status).lower() in demoted
        return (factor if is_demoted else 1.0) / (DEMOTE_RANK_K + index + 1)

    return [hits[index] for index in sorted(range(len(hits)), key=lambda index: -score(index))]
