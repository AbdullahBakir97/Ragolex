"""Choosing how files are cut into chunks: per project, and per file."""

LOG = ("# Decisions\n\n| Id | Decision |\n|---|---|\n"
       + "\n".join(f"| U{n} | Decision {n} |" for n in range(1, 6)) + "\n")


def upload(client, name="log.md", text=LOG, project="demo", **form):
    response = client.post(f"/api/v1/data/upload/{project}", data=form,
                           files={"file": (name, text.encode(), "text/markdown")})
    assert response.status_code == 200, response.text
    return response.json()["file_id"]


def process(client, file_id, project="demo", **options):
    response = client.post(f"/api/v1/data/process/{project}", json={"file_id": file_id, **options})
    assert response.status_code == 200, response.text
    return response.json()["chunks_count"]


def chunks(client, file_id, project="demo"):
    return client.get(f"/api/v1/projects/{project}/files/{file_id}/chunks").json()["items"]


def test_projects_cut_by_size_until_set_to_structure(client):
    file_id = upload(client)
    assert client.get("/api/v1/projects/demo/settings").json() == {"chunking": "size"}
    assert process(client, file_id) == 1

    response = client.patch("/api/v1/projects/demo/settings", json={"chunking": "structure"})

    assert response.status_code == 200
    assert response.json() == {"chunking": "structure"}
    assert client.get("/api/v1/projects/demo").json()["chunking"] == "structure"
    assert process(client, file_id) == 5
    first = chunks(client, file_id)[0]
    assert first["text"] == "| Id | Decision |\n|---|---|\n| U1 | Decision 1 |"
    assert first["metadata"]["row_key"] == "U1"
    assert first["metadata"]["context"] == "Decisions"


def test_settings_can_be_set_before_the_first_upload(client):
    assert client.get("/api/v1/projects/fresh/settings").status_code == 404

    client.patch("/api/v1/projects/fresh/settings", json={"chunking": "structure"})

    assert process(client, upload(client, project="fresh"), project="fresh") == 5


def test_sending_no_setting_changes_nothing(client):
    client.patch("/api/v1/projects/demo/settings", json={"chunking": "structure"})

    assert client.patch("/api/v1/projects/demo/settings", json={}).json() == {
        "chunking": "structure"}


def test_an_unknown_mode_is_refused(client):
    response = client.patch("/api/v1/projects/demo/settings", json={"chunking": "pages"})

    assert response.status_code == 422


def test_a_file_uploaded_with_a_mode_keeps_it(client):
    file_id = upload(client, chunking="structure")

    [listed] = client.get("/api/v1/projects/demo/files").json()["items"]

    assert listed["chunking"] == "structure"
    assert process(client, file_id) == 5


def test_processing_with_a_mode_sets_the_files_own(client):
    client.patch("/api/v1/projects/demo/settings", json={"chunking": "structure"})
    file_id = upload(client)

    assert process(client, file_id, chunking="size") == 1
    assert process(client, file_id) == 1  # the file keeps its own mode
    assert client.get("/api/v1/projects/demo/files").json()["items"][0]["chunking"] == "size"
