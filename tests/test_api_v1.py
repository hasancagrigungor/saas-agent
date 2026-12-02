import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import apikeys


@pytest.fixture
def client():
    from app.main import _hits, app
    _hits.clear()
    with TestClient(app) as c:
        yield c, app


def test_demo_without_key_returns_sample_and_costs_nothing(client, monkeypatch):
    c, app = client
    started = []
    monkeypatch.setattr(app.state.jobs, "start", lambda *a, **k: started.append(a))
    assert c.get("/v1").json()["mode"] == "demo"
    r = c.post("/v1/kits", json={"url": "https://www.trendyol.com/x-p-1"})
    assert r.status_code == 202
    body = r.json()
    assert body["mode"] == "demo" and body["id"] == "demo" and body["status"] == "done"
    assert body["result"]["product"]["name"] and "notice" in body
    assert not started  # pipeline hiç çağrılmadı
    assert c.get("/v1/demo").json()["result"]["insights"]["copy"]["title"]
    assert c.get("/kit/demo").status_code == 200
    assert c.get("/v1/kits").json() == {"mode": "demo", "kits": []}
    # demo modunda da link doğrulanır
    assert c.post("/v1/kits", json={"url": "http://127.0.0.1/x"}).status_code == 400


def test_invalid_key_is_rejected(client):
    c, _ = client
    assert c.get("/v1", headers={"Authorization": "Bearer sk_live_nope"}).status_code == 401
    assert c.get("/v1", headers={"X-API-Key": "foo"}).status_code == 401


def test_live_key_starts_real_job_and_lists_it(client, monkeypatch):
    c, app = client
    cl, key = apikeys.create("acme", rate_per_hour=2)
    assert apikeys.verify(key).id == cl.id
    svc = app.state.services
    monkeypatch.setattr(type(svc.search), "enabled", property(lambda self: True), raising=False)

    async def fake_build(svc, url, emit=None, with_media=False, on_text_ready=None):
        return {"ok": True, "product": {"name": "Termos"}, "insights": {"copy": {"title": "T"}}}

    monkeypatch.setattr("app.pipeline.build_kit", fake_build)
    h = {"Authorization": f"Bearer {key}"}
    assert c.get("/v1", headers=h).json()["client"]["name"] == "acme"
    r = c.post("/v1/kits", json={"url": "https://www.hepsiburada.com/p", "media": False}, headers=h)
    assert r.status_code == 202 and r.json()["mode"] == "live"
    kid = r.json()["id"]
    for _ in range(50):
        job = c.get(f"/v1/kits/{kid}").json()
        if job["status"] == "done":
            break
    assert job["status"] == "done" and job["result"]["product"]["name"] == "Termos"
    kits = c.get("/v1/kits", headers=h).json()["kits"]
    assert [k["id"] for k in kits] == [kid] and kits[0]["product"] == "Termos"
    c.post("/v1/kits", json={"url": "https://www.hepsiburada.com/p"}, headers=h)
    assert c.post("/v1/kits", json={"url": "https://www.hepsiburada.com/p"}, headers=h).status_code == 429
    assert apikeys.revoke(cl.id)
    assert c.get("/v1", headers=h).status_code == 401


def test_pdf_redirects_to_dashboard_pdf(client):
    c, _ = client
    r = c.get("/v1/kits/demo/pdf", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/kit/demo/pdf"


def _rpc(c, method, params=None, id_=1):
    r = c.post("/mcp", json={"jsonrpc": "2.0", "id": id_, "method": method, "params": params or {}},
               headers={"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18"})
    assert r.status_code == 200, r.text
    return r.json()


def test_remote_mcp_lists_tools_and_returns_demo_kit(client):
    c, _ = client
    init = _rpc(c, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                  "clientInfo": {"name": "t", "version": "1"}})
    assert init["result"]["serverInfo"]["name"] == "satis-kiti"
    tools = {t["name"] for t in _rpc(c, "tools/list")["result"]["tools"]}
    assert tools == {"create_sales_kit", "get_sales_kit", "sample_sales_kit", "list_sales_kits"}
    res = _rpc(c, "tools/call", {"name": "create_sales_kit", "arguments": {"url": "https://www.trendyol.com/x"}})
    data = json.loads(res["result"]["content"][0]["text"])
    assert data["mode"] == "demo" and "demo_notice" in data
    assert data["kit_url"].endswith("/kit/demo") and data["listing_copy"]["title"]
    assert data["complaints"] and data["product"]["name"]


def test_sdk_against_app_in_demo_mode(client):
    from product import Product, summarize
    c, app = client
    # TestClient bir httpx.Client; SDK'yı ona bağlamak için aynı transport'u kullan
    p = Product(api_key="", base_url="http://testserver", transport=c._transport)
    assert p.demo and p.info()["mode"] == "demo"
    job = p.kit("https://www.hepsiburada.com/p", poll=0)
    s = summarize(job, p.base_url)
    assert s["status"] == "done" and s["pdf_url"] == "http://testserver/kit/demo/pdf"
    assert p.sample()["id"] == "demo"
    with pytest.raises(Exception):
        p.get_kit("yok")


def test_remote_mcp_rejects_get_and_delete(client):
    c, _ = client
    for m in ("GET", "DELETE"):
        r = c.request(m, "/mcp", headers={"Accept": "text/event-stream"})
        assert r.status_code == 405 and r.headers["allow"] == "POST"


def test_public_docs_and_privacy_pages(client):
    c, _ = client
    for path, needle in (("/connect", "/mcp"), ("/privacy", "Service providers")):
        r = c.get(path)
        assert r.status_code == 200 and needle in r.text


def test_mcp_kit_is_text_only(client, monkeypatch):
    c, app = client
    seen = {}
    monkeypatch.setattr("app.api_v1.get_settings", lambda: type("S", (), {"demo_live": True})())
    monkeypatch.setattr("app.api_v1._ready", lambda svc: None)

    def start(svc, url, runner):
        seen["runner"] = runner
        from app.jobs import Job
        job = Job(id="t1", url=url, status="done", result={"ok": True, "product": {"name": "X"}})
        app.state.jobs.jobs[job.id] = job
        return job

    monkeypatch.setattr(app.state.jobs, "start", start)
    res = _rpc(c, "tools/call", {"name": "create_sales_kit", "arguments": {"url": "https://www.trendyol.com/x"}})
    data = json.loads(res["result"]["content"][0]["text"])
    assert data["mode"] == "demo_live" and "media" not in data
    import inspect
    assert "body.media" in inspect.getsource(seen["runner"])
