"""Exact lookups without embeddings: a file's text, and files or passages by id or word."""

import json

from ragolex.persistence.repositories import whole_word_pattern

from .test_mcp import call, models  # noqa: F401  (a fixture)

LOG = ("# Decisions\n\n| Id | Decision | Status |\n|---|---|---|\n"
       "| U544 | Use pgvector | active |\n"
       "| U5440 | Not the same id | active |\n"
       "| U545 | Mention (U544) again | superseded |\n")
CARD = "Card O-128 is the fire golem. Card O-1280 is its shadow."


def upload(client, name, text, metadata=None, chunking=None, content_type="text/markdown"):
    data = {}
    if metadata is not None:
        data["metadata"] = json.dumps(metadata)
    if chunking:
        data["chunking"] = chunking
    response = client.post("/api/v1/data/upload/game", data=data,
                           files={"file": (name, text.encode(), content_type)})
    assert response.status_code == 200, response.text
    file_id = response.json()["file_id"]
    assert client.post("/api/v1/data/process/game", json={"file_id": file_id}).status_code == 200
    return file_id


def test_a_files_text_is_read_in_parts(client):
    file_id = upload(client, "log.md", LOG)

    first = client.get(f"/api/v1/projects/game/files/{file_id}/text", params={"limit": 40})
    rest = client.get(f"/api/v1/projects/game/files/{file_id}/text",
                      params={"offset": first.json()["next_offset"], "limit": 10_000})

    assert first.status_code == 200
    assert first.json() == {"file_id": file_id, "text": LOG[:40], "offset": 0,
                            "total_characters": len(LOG), "next_offset": 40}
    assert rest.json()["text"] == LOG[40:]
    assert rest.json()["next_offset"] is None
    missing = client.get("/api/v1/projects/game/files/nope_x.md/text")
    assert missing.status_code == 404


def test_a_pdf_is_read_as_its_text(client, make_pdf):
    response = client.post("/api/v1/data/upload/game", files={
        "file": ("rules.pdf", make_pdf(["Rule one.", "Rule two."]), "application/pdf")})
    file_id = response.json()["file_id"]

    text = client.get(f"/api/v1/projects/game/files/{file_id}/text").json()["text"]

    assert "Rule one." in text and "Rule two." in text


def test_rows_are_found_by_their_key_and_ids_as_whole_words(client):
    log = upload(client, "log.md", LOG, chunking="structure")
    card = upload(client, "o128.txt", CARD, metadata={"id": "O-128", "kind": "card"},
                  content_type="text/plain")

    by_key = client.post("/api/v1/projects/game/find",
                         json={"metadata": {"row_key": "U544"}}).json()["chunks"]
    by_word = client.post("/api/v1/projects/game/find", json={"text": "u544"}).json()["chunks"]
    by_hyphen = client.post("/api/v1/projects/game/find", json={"text": "O-128"}).json()["chunks"]
    files = client.post("/api/v1/projects/game/find",
                        json={"metadata": {"kind": "card"}, "target": "files"}).json()["files"]

    assert [(c["file_id"], c["metadata"]["row_key"]) for c in by_key] == [(log, "U544")]
    assert [c["metadata"]["row_key"] for c in by_word] == ["U544", "U545"]
    assert [c["file_id"] for c in by_hyphen] == [card]
    assert [f["file_id"] for f in files] == [card]


def test_find_needs_something_to_find(client):
    for body in ({}, {"target": "files", "text": "x", "metadata": {"a": 1}}):
        assert client.post("/api/v1/projects/game/find", json=body).status_code == 422


def test_files_are_listed_by_their_metadata(client):
    upload(client, "a.txt", "A", metadata={"kind": "card"}, content_type="text/plain")
    upload(client, "b.txt", "B", metadata={"kind": "rule"}, content_type="text/plain")

    listed = client.get("/api/v1/projects/game/files",
                        params={"metadata": '{"kind": "rule"}'}).json()
    bad = client.get("/api/v1/projects/game/files", params={"metadata": "[1]"})

    assert [f["original_name"] for f in listed["items"]] == ["b.txt"]
    assert listed["total"] == 1
    assert bad.status_code == 422 and bad.json()["signal"] == "metadata_invalid"


def test_the_mcp_lookup_tools_need_no_embedding_model(client):
    log = upload(client, "log.md", LOG, metadata={"kind": "decisions"}, chunking="structure")
    upload(client, "o128.txt", CARD, metadata={"id": "O-128"}, content_type="text/plain")

    listed = call(client, "list_files", project="game", metadata={"kind": "decisions"})
    read = call(client, "get_file", project="game", file_id=log, max_chars=1000)
    row = call(client, "find", project="game", metadata={"row_key": "U544"})
    word = call(client, "find", project="game", text="O-128")
    files = call(client, "find", project="game", metadata={"id": "O-128"}, target="files")
    nothing = call(client, "find", project="game")
    wrong = call(client, "find", project="game", text="x", target="everything")

    text = listed["result"]["content"][0]["text"]
    assert log in text and 'metadata: {"kind": "decisions"}' in text and "o128" not in text
    assert read["result"]["content"][0]["text"].startswith(
        f"File {log} (log.md), characters 0-{len(LOG)} of {len(LOG)}")
    assert "| U544 | Use pgvector | active |" in read["result"]["content"][0]["text"]
    assert row["result"]["content"][0]["text"].startswith(
        f"[1] (file {log}, chunk 0, row key U544, section Decisions)")
    assert "Card O-128 is the fire golem." in word["result"]["content"][0]["text"]
    assert "o128.txt" in files["result"]["content"][0]["text"]
    assert nothing["error"]["message"] == "find needs metadata, text, or both"
    assert wrong["error"]["message"] == "target must be one of chunks, files"


def test_get_file_says_where_to_read_on(client):
    file_id = upload(client, "long.txt", "word " * 1000, content_type="text/plain")

    first = call(client, "get_file", project="game", file_id=file_id, max_chars=1000)

    assert first["result"]["content"][0]["text"].endswith(
        "[More: call get_file again with offset=1000.]")


def test_the_whole_word_pattern_escapes_everything_but_letters_and_digits():
    assert whole_word_pattern("O-128") == r"(^|[^[:alnum:]_])O\-128($|[^[:alnum:]_])"
    assert whole_word_pattern("a.b*") == r"(^|[^[:alnum:]_])a\.b\*($|[^[:alnum:]_])"
