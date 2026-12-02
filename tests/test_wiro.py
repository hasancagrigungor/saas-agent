import hashlib
import hmac
import json

import httpx
import pytest

from app.search.base import FallbackSearch, GroundedAnswer, SearchBase, SearchError
from app.search.wiro_search import WiroSearch
from app.wiro.client import WiroClient, WiroError


def task(text="ok", pexit="0", status="task_postprocess_end", extra_outputs=None, cost="0.0012"):
    return {
        "id": "2221", "status": status, "pexit": pexit, "debugoutput": text, "totalcost": cost,
        "elapsedseconds": "3.5",
        "outputs": [{"contenttype": "raw", "content": {
            "raw": text, "segments": [{"type": "thinking", "text": "düşünüyorum"}, {"type": "answer", "text": text}],
        }}] + (extra_outputs or []),
    }


def ok(text="ok", **kw):
    return httpx.Response(200, json={"result": True, "errors": [], "total": "1", "tasklist": [task(text, **kw)]})


def client(handler, **kw):
    kw.setdefault("retry_wait", 0)
    return WiroClient("KEY", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), **kw)


async def test_run_sync_returns_answer_and_cost():
    seen = {}

    def handler(req):
        seen["path"] = req.url.path
        seen["body"] = json.loads(req.content)
        seen["headers"] = dict(req.headers)
        return ok("Merhaba")

    w = client(handler)
    res = await w.llm("google/gemini-3-8-flash", "selam", web_search=True,
                      schema={"type": "object"}, schema_name="x")
    assert seen["path"] == "/v1/Run/google/gemini-3-8-flash/sync"
    assert seen["body"]["webSearch"] == "true"
    assert seen["body"]["response_format"] == {"type": "json_schema", "name": "x", "schema": {"type": "object"}}
    assert seen["headers"]["x-api-key"] == "KEY" and "x-signature" not in seen["headers"]
    assert res.text == "Merhaba"  # thinking segmenti dahil değil
    assert res.cost_usd == 0.0012 and w.total_cost == 0.0012


async def test_websearch_not_sent_when_false():
    seen = {}

    def handler(req):
        seen.update(json.loads(req.content))
        return ok()

    await client(handler).llm("m/x", "p")
    assert "webSearch" not in seen


async def test_signature_auth_headers():
    seen = {}

    def handler(req):
        seen.update(req.headers)
        return ok()

    w = WiroClient("KEY", "SECRET", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    await w.run("m/x", {"prompt": "p"})
    nonce = seen["x-nonce"]
    expected = hmac.new(b"KEY", ("SECRET" + nonce).encode(), hashlib.sha256).hexdigest()
    assert seen["x-signature"] == expected


async def test_concurrency_limit_96_retries():
    calls = []

    def handler(req):
        calls.append(1)
        if len(calls) < 3:
            return httpx.Response(200, json={"result": False, "errors": [{"code": 96, "message": "Too many"}]})
        return ok("tamam")

    res = await client(handler).run("m/x", {"prompt": "p"})
    assert res.text == "tamam" and len(calls) == 3


async def test_insufficient_balance_raises_without_retry():
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(200, json={"result": False, "errors": [{"code": 97, "message": "Insufficient balance"}]})

    with pytest.raises(WiroError) as e:
        await client(handler).run("m/x", {})
    assert e.value.code == 97 and len(calls) == 1


async def test_model_failure_pexit():
    def handler(req):
        return httpx.Response(200, json={"result": True, "tasklist": [{**task(pexit="1"), "debugerror": "boom"}]})

    with pytest.raises(WiroError, match="model_failed:boom"):
        await client(handler).run("m/x", {})


async def test_sync_504_falls_back_to_task_detail():
    def handler(req):
        if req.url.path.endswith("/sync"):
            return httpx.Response(504, json={"result": False, "taskid": "2221", "socketaccesstoken": "t"})
        assert json.loads(req.content) == {"taskid": "2221"}
        return ok("geç geldi")

    res = await client(handler).run("m/x", {})
    assert res.text == "geç geldi"


async def test_401():
    with pytest.raises(WiroError, match="unauthorized"):
        await client(lambda r: httpx.Response(401, json={"result": False})).run("m/x", {})


async def test_no_key():
    with pytest.raises(WiroError, match="no_wiro_key"):
        await WiroClient("").run("m/x", {})


# ---------------- Wiro arama ----------------
async def test_wiro_search_find_offers_uses_websearch_and_collects_citations():
    text = json.dumps([{"site": "trendyol.com", "url": "https://www.trendyol.com/stanley/x-p-1", "match": "exact"}])
    citation = {"contenttype": "raw", "content": {"annotations": [
        {"type": "url_citation", "url": "https://www.n11.com/urun/stanley-termos-9", "title": "n11"}]}}
    seen = {}

    def handler(req):
        seen.update(json.loads(req.content))
        return ok(text, extra_outputs=[citation])

    s = WiroSearch(client(handler))
    offers = await s.find_offers({"name": "Stanley Classic Termos 1 L"}, "https://www.hepsiburada.com/x")
    assert seen["webSearch"] == "true"
    urls = [o["url"] for o in offers]
    assert urls[0] == "https://www.trendyol.com/stanley/x-p-1"
    assert "https://www.n11.com/urun/stanley-termos-9" in urls
    assert all(o["found_by"] == "wiro" for o in offers)


class Boom(SearchBase):
    name = "boom"
    enabled = True

    async def search(self, prompt):
        raise SearchError("down")


class Fine(SearchBase):
    name = "fine"
    enabled = True

    async def search(self, prompt):
        return GroundedAnswer('[{"url": "https://www.trendyol.com/a-p-1", "match": "exact"}]', provider="fine")


async def test_fallback_search_uses_next_provider():
    fs = FallbackSearch([Boom(), Fine()])
    offers = await fs.find_offers({"name": "x"})
    assert offers[0]["found_by"] == "fine"
    assert "boom" in fs.last_errors


async def test_fallback_search_all_fail():
    with pytest.raises(SearchError, match="all_search_providers_failed"):
        await FallbackSearch([Boom()]).search("q")
