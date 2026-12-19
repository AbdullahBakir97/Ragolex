"""Safe by default: ports on this computer only, read-only keys that cannot write,
and API keys that never reach the logs."""

import logging
import re
from pathlib import Path

import pytest

from ragolex.core.config import get_settings

from .test_auth import bearer, make_key

ROOT = Path(__file__).resolve().parents[1]
LOCAL_ONLY = ("${PUBLISH_ADDRESS:-127.0.0.1}:", "${DB_PUBLISH_ADDRESS:-127.0.0.1}:",
              "127.0.0.1:")


def published_ports(compose: str) -> list[str]:
    """Every entry under a service's ports: list."""
    found, in_ports = [], False
    for line in compose.splitlines():
        stripped = line.strip()
        if stripped == "ports:":
            in_ports = True
        elif in_ports and stripped.startswith("- "):
            found.append(stripped[2:].strip('"'))
        elif in_ports and stripped and not stripped.startswith("#"):
            in_ports = False
    return found


def test_compose_publishes_every_port_on_this_computer_only():
    ports = published_ports((ROOT / "compose.yaml").read_text())

    assert len(ports) == 5  # db, app, jaeger, reranker, web
    assert all(port.startswith(LOCAL_ONLY) for port in ports), ports


# Requests that change nothing, though they are POSTs, which a read key may send.
READS = {"/api/v1/search/{project_id}", "/api/v1/projects/{project_id}/find",
         "/api/v1/mcp", "/api/v1/auth/logout"}


@pytest.fixture
def auth_on(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    get_settings.cache_clear()


def test_a_read_only_key_cannot_change_anything(client, db, auth_on):
    reader = make_key(db, "acme", ["read"])
    checked = []
    for template, operations in client.get("/openapi.json").json()["paths"].items():
        if template in READS:
            continue
        for method in sorted(m.upper() for m in operations if m in ("post", "put", "patch",
                                                                   "delete")):
            path = re.sub(r"\{[^}]+\}", "x", template)
            # Routes anyone may call (sign-up, sign-in, widgets, bots' webhooks)
            # answer without a key; they act for nobody's tenant, so skip them.
            if client.request(method, path).status_code not in (401, 403):
                continue
            response = client.request(method, path, headers=bearer(reader))
            assert response.status_code == 403, (method, template, response.status_code)
            assert response.json()["signal"] == "api_key_scope_missing", (method, template)
            checked.append(f"{method} {template}")

    assert len(checked) > 40
    assert "POST /api/v1/data/upload/{project_id}" in checked
    assert "DELETE /api/v1/projects/{project_id}" in checked
    assert "PUT /api/v1/projects/{project_id}/files/{file_id}/metadata" in checked


def test_api_keys_never_reach_the_logs(client, db, auth_on, monkeypatch, caplog):
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    admin = make_key(db, "acme", ["read", "write", "ask", "admin"])
    caplog.set_level(logging.DEBUG)

    created = client.post("/api/v1/keys", headers=bearer(admin),
                          json={"name": "lane", "scopes": ["read"]}).json()["key"]
    client.get("/api/v1/projects", headers={"X-API-Key": created})
    client.get("/api/v1/projects", headers=bearer(created + "x"))  # an unknown key
    client.get(f"/api/v1/projects?api_key={admin}", headers=bearer(admin))
    client.post("/api/v1/mcp", headers=bearer(created),
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})

    # What the server logs; the test client's own request log is not the server's.
    logged = "\n".join(f"{record.getMessage()} {record.__dict__}" for record in caplog.records
                       if not record.name.startswith(("httpx", "httpcore")))
    assert logged, "nothing was logged"
    for key in (admin, created):
        assert key not in logged
        assert key.split("_", 1)[1][:24] not in logged
