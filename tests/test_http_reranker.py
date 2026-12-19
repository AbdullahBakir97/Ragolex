import json

import httpx2
import pytest

from ragolex.core.config import get_settings
from ragolex.core.errors import RerankFailed
from ragolex.rerankers.factory import create_reranker
from ragolex.rerankers.http_reranker import HTTPReranker

pytestmark = pytest.mark.anyio


def reranker(handler, api_key=""):
    requests = []

    def server(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return handler(request)

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(server))
    return HTTPReranker(base_url="http://rerank.test/v1/", model="bge-reranker", api_key=api_key,
                        http_client=client), requests


async def test_scores_documents_in_their_order():
    scored, requests = reranker(lambda request: httpx2.Response(200, json={"results": [
        {"index": 1, "relevance_score": 0.9}, {"index": 0, "relevance_score": 0.2}]}),
        api_key="secret")

    assert await scored.rerank("q?", ["first", "second"]) == [0.2, 0.9]
    [request] = requests
    assert str(request.url) == "http://rerank.test/v1/rerank"
    assert request.headers["Authorization"] == "Bearer secret"
    assert json.loads(request.content) == {"model": "bge-reranker", "query": "q?",
                                           "documents": ["first", "second"], "top_n": 2}


async def test_reads_a_bare_list_of_scores_and_sends_no_key_without_one():
    scored, requests = reranker(lambda request: httpx2.Response(
        200, json=[{"index": 0, "score": 1}, {"index": 1, "score": 0.5}]))

    assert await scored.rerank("q?", ["a", "b"]) == [1.0, 0.5]
    assert "Authorization" not in requests[0].headers


async def test_nothing_to_rerank_makes_no_request():
    scored, requests = reranker(lambda request: httpx2.Response(500))

    assert await scored.rerank("q?", []) == []
    assert requests == []


@pytest.mark.parametrize("response", [
    httpx2.Response(500, json={"error": "down"}),
    httpx2.Response(200, text="OK"),
    httpx2.Response(200, json={"data": []}),
    httpx2.Response(200, json={"results": [{"index": 0, "relevance_score": 0.5}]}),
    httpx2.Response(200, json={"results": [{"index": 7, "relevance_score": 0.5},
                                           {"index": 1, "relevance_score": 0.1}]}),
    httpx2.Response(200, json={"results": [{"index": 0, "relevance_score": "high"},
                                           {"index": 1, "relevance_score": 0.1}]}),
], ids=["error", "not-json", "other-shape", "missing-score", "bad-index", "bad-score"])
async def test_unusable_replies_fail(response):
    scored, _ = reranker(lambda request: response)

    with pytest.raises(RerankFailed):
        await scored.rerank("q?", ["a", "b"])


def test_reranking_is_off_without_a_server(monkeypatch):
    assert create_reranker(get_settings()) is None

    monkeypatch.setenv("RERANK_BASE_URL", "http://rerank.test/v1")
    monkeypatch.setenv("RERANK_MODEL", "bge-reranker")
    get_settings.cache_clear()
    assert create_reranker(get_settings()).model == "bge-reranker"


class TeiLikeServer:
    """A local server answering like text-embeddings-inference's POST /rerank.

    It follows TEI's OpenAPI schema (docs/openapi.json, v1.9.3): ``query`` and
    ``texts`` are required, and the reply is a bare list of {index, score},
    best first. Scores are the share of the query's words in each text.
    """

    def __init__(self):
        import http.server
        import threading

        received = self.received = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                received.append((self.path, body))
                if self.path != "/rerank" or not {"query", "texts"} <= body.keys():
                    self.send_response(422)
                    self.end_headers()
                    return
                words = set(body["query"].lower().split())
                scores = [len(words & set(text.lower().split())) / len(words)
                          for text in body["texts"]]
                ranks = sorted(({"index": i, "score": s} for i, s in enumerate(scores)),
                               key=lambda rank: -rank["score"])
                payload = json.dumps(ranks).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def tei():
    server = TeiLikeServer()
    yield server
    server.close()


async def test_a_text_embeddings_inference_server_is_spoken_to_in_its_own_shape(tei):
    reranker = HTTPReranker(base_url=tei.url, model="BAAI/bge-reranker-base", api="tei")
    try:
        scores = await reranker.rerank("where are vectors stored",
                                       ["cats sleep", "vectors are stored in postgres"])
    finally:
        await reranker.aclose()

    # TEI answers best first; the scores come back in the passages' order.
    assert scores == [0.0, 0.75]
    [(path, body)] = tei.received
    assert path == "/rerank"
    assert body == {"query": "where are vectors stored",
                    "texts": ["cats sleep", "vectors are stored in postgres"],
                    "truncate": True, "raw_scores": False}


async def test_the_common_shape_is_refused_by_a_tei_server(tei):
    reranker = HTTPReranker(base_url=tei.url, model="m")
    try:
        with pytest.raises(RerankFailed):
            await reranker.rerank("q", ["a"])
    finally:
        await reranker.aclose()


def test_rerank_api_is_common_unless_set(monkeypatch):
    monkeypatch.setenv("RERANK_BASE_URL", "http://reranker")
    get_settings.cache_clear()
    assert create_reranker(get_settings()).api == "common"

    monkeypatch.setenv("RERANK_API", "tei")
    get_settings.cache_clear()
    assert create_reranker(get_settings()).api == "tei"
