"""File metadata through the API, MCP and the command line: in at upload, out as filters."""

import json

import pytest

from ragolex import cli

from .test_mcp import call, models  # noqa: F401  (a fixture)

DECISION = "Use pgvector for the vectors, decided after the benchmark."
FACT = "The build server has eight cores and vectors are stored on disk."


def upload(client, text, name, metadata=None, project="demo"):
    data = {"metadata": json.dumps(metadata)} if metadata is not None else {}
    response = client.post(f"/api/v1/data/upload/{project}", data=data,
                           files={"file": (name, text.encode(), "text/plain")})
    return response


def add(client, text, name, metadata):
    response = upload(client, text, name, metadata)
    assert response.status_code == 200, response.text
    file_id = response.json()["file_id"]
    assert client.post("/api/v1/data/process/demo", json={"file_id": file_id}).status_code == 200
    assert client.post("/api/v1/index/demo").status_code == 200
    return file_id


def chunks(client, file_id):
    return client.get(f"/api/v1/projects/demo/files/{file_id}/chunks").json()["items"]


def test_metadata_given_at_upload_is_on_the_file_and_its_chunks(client, embedder):
    file_id = add(client, DECISION, "u544.txt", {"id": "U544", "kind": "decision"})

    [listed] = client.get("/api/v1/projects/demo/files").json()["items"]

    assert listed["metadata"] == {"id": "U544", "kind": "decision"}
    assert chunks(client, file_id)[0]["metadata"] == {"id": "U544", "kind": "decision",
                                                      "source": file_id}


@pytest.mark.parametrize("metadata", ['{"section": "x"}', "[1]", '{"a": {"b": 1}}', "nope"])
def test_unacceptable_metadata_is_refused_and_nothing_is_stored(client, metadata):
    response = client.post("/api/v1/data/upload/demo", data={"metadata": metadata},
                           files={"file": ("a.txt", b"Some text.", "text/plain")})

    assert response.status_code == 422
    assert response.json()["signal"] == "metadata_invalid"
    assert client.get("/api/v1/projects/demo").status_code == 404


def test_uploading_known_content_with_metadata_replaces_it(client, embedder):
    file_id = add(client, DECISION, "u544.txt", {"id": "U544", "status": "active"})

    again = upload(client, DECISION, "copy.txt", {"id": "U544", "status": "superseded"})

    assert again.json() == {"signal": "file_already_uploaded", "file_id": file_id}
    assert chunks(client, file_id)[0]["metadata"]["status"] == "superseded"


def test_replacing_metadata_updates_the_chunks_at_once(client, embedder):
    file_id = add(client, DECISION, "u544.txt", {"id": "U544", "status": "active"})

    response = client.put(f"/api/v1/projects/demo/files/{file_id}/metadata",
                          json={"metadata": {"status": "superseded", "lane": "core"}})

    assert response.status_code == 200
    assert response.json()["metadata"] == {"status": "superseded", "lane": "core"}
    assert chunks(client, file_id)[0]["metadata"] == {
        "status": "superseded", "lane": "core", "source": file_id}
    assert client.put(f"/api/v1/projects/demo/files/{file_id}/metadata",
                      json={"metadata": {"page": 1}}).status_code == 422
    assert client.put("/api/v1/projects/demo/files/nope_a.txt/metadata",
                      json={"metadata": {}}).status_code == 404


def test_mcp_search_and_ask_filter_by_metadata_files_and_per_file(client, embedder, llm,
                                                                  models):  # noqa: F811
    decision = add(client, DECISION, "u544.txt", {"id": "U544", "kind": "decision"})
    fact = add(client, FACT, "facts.txt", {"kind": "fact"})

    by_kind = call(client, "search_knowledge", project="demo", query="vectors",
                   metadata={"kind": "fact"})["result"]["content"][0]["text"]
    by_file = call(client, "search_knowledge", project="demo", query="vectors",
                   file_ids=[decision])["result"]["content"][0]["text"]
    one_each = call(client, "search_knowledge", project="demo", query="vectors",
                    max_per_file=1)["result"]["content"][0]["text"]
    asked = call(client, "ask", project="demo", question="Why use pgvector for the vectors?",
                 metadata={"id": "U544"})
    bad = call(client, "search_knowledge", project="demo", query="x", metadata={"a": [1]})

    assert f"file {fact}" in by_kind and f"file {decision}" not in by_kind
    assert f"file {decision}" in by_file and f"file {fact}" not in by_file
    assert one_each.count(f"file {decision}") == 1 and one_each.count(f"file {fact}") == 1
    assert asked["result"]["isError"] is False
    prompt = models.calls[-1][-1].content
    assert DECISION in prompt and FACT not in prompt
    assert bad["error"]["message"].startswith("metadata must be an object")


def test_the_command_line_uploads_with_metadata_and_queues_jobs(client, tmp_path, capsys):
    notes = tmp_path / "u544.md"
    notes.write_text("# U544\n\nUse pgvector.")

    code = cli.main(["upload", "demo", str(notes), "--tags", "Decisions",
                     "--metadata", '{"id": "U544"}', "--chunking", "structure"])
    again = cli.main(["upload", "demo", str(notes)])

    out = capsys.readouterr().out
    assert (code, again) == (cli.PASSED, cli.PASSED)
    assert "uploaded as" in out and "queued" in out and "already in demo" in out
    [listed] = client.get("/api/v1/projects/demo/files").json()["items"]
    assert (listed["metadata"], listed["tags"], listed["chunking"]) == (
        {"id": "U544"}, ["decisions"], "structure")
    assert client.get("/api/v1/projects/demo/jobs").json()["total"] == 1


def test_the_command_line_refuses_bad_metadata_and_reports_refused_files(client, tmp_path,
                                                                         capsys):
    program = tmp_path / "tool.exe"
    program.write_bytes(b"MZ\x00\x00binary")

    assert cli.main(["upload", "demo", str(tmp_path / "a.md"), "--metadata", "[1]"]) == cli.FAILED
    assert "--metadata: metadata must be a JSON object" in capsys.readouterr().err
    assert cli.main(["upload", "demo", str(program), str(tmp_path / "missing.md")]) == cli.FAILED
    err = capsys.readouterr().err
    assert "tool.exe: not uploaded (file_type_not_supported)" in err
    assert "missing.md: not uploaded" in err
