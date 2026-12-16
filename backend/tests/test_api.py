from __future__ import annotations

from unittest.mock import patch

from fastapi.testclient import TestClient

from app.api.main import app

client = TestClient(app)


def test_health() -> None:
    assert client.get("/api/health").json()["status"] == "ok"


def test_create_scan_validates_url() -> None:
    r = client.post("/api/scans", json={"repo_url": "https://evil.example.com/a/b"})
    assert r.status_code == 422
    r = client.post("/api/scans", json={"repo_url": "https://github.com/a/b", "target_paths": ["../etc"]})
    assert r.status_code == 422


def test_create_list_get_cancel_scan() -> None:
    with patch("app.api.main.enqueue") as enq:
        r = client.post("/api/scans", json={"repo_url": "https://github.com/pallets/click/", "max_functions": 999})
    assert r.status_code == 422  # max_functions bounded
    with patch("app.api.main.enqueue") as enq:
        r = client.post("/api/scans", json={"repo_url": "https://github.com/pallets/click/", "max_functions": 100})
    assert r.status_code == 201, r.text
    scan = r.json()
    enq.assert_called_once_with("scan_job", scan["id"])
    assert scan["repo"]["url"] == "https://github.com/pallets/click"
    assert scan["max_functions"] == 30  # public scans are capped
    assert any(s["id"] == scan["id"] for s in client.get("/api/scans").json())
    detail = client.get(f"/api/scans/{scan['id']}").json()
    assert detail["status"] == "queued"
    events = client.get(f"/api/scans/{scan['id']}/events").json()
    assert events[0]["message"] == "Scan queued"
    assert client.post(f"/api/scans/{scan['id']}/cancel").json()["status"] == "cancelled"
    assert client.get("/api/scans/nope").status_code == 404


def test_admin_gate() -> None:
    assert client.post("/api/eval/runs", json={"name": "x", "repos": ["https://github.com/a/b"]}).status_code == 401
    assert client.post("/api/findings/x/approve", headers={"x-admin-token": "wrong"}).status_code == 401


def test_stream_ends_for_terminal_scan() -> None:
    with patch("app.api.main.enqueue"):
        sid = client.post("/api/scans", json={"repo_url": "https://github.com/a/b"}).json()["id"]
    client.post(f"/api/scans/{sid}/cancel")
    with client.stream("GET", f"/api/scans/{sid}/stream") as r:
        body = "".join(r.iter_text())
    assert "progress" in body and '"status": "cancelled"' in body
