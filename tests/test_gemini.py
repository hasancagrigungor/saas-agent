import json

import httpx
import pytest

from app.search.gemini import GeminiError, GeminiSearch, parse_json_block

REDIRECT = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/abc"


def gemini_response(text, chunks):
    return {
        "candidates": [{
            "content": {"parts": [{"text": text}]},
            "groundingMetadata": {
                "webSearchQueries": ["stanley classic termos 1 l fiyat"],
                "groundingChunks": [{"web": {"uri": u, "title": t}} for u, t in chunks],
            },
        }]
    }


def make(handler):
    return GeminiSearch("K", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


async def test_search_sends_google_search_tool_and_resolves_redirects():
    seen = {}

    def handler(req):
        if req.url.host == "vertexaisearch.cloud.google.com":
            return httpx.Response(302, headers={"location": "https://www.trendyol.com/stanley/termos-p-9"})
        seen["body"] = json.loads(req.content)
        seen["key"] = req.headers["x-goog-api-key"]
        return httpx.Response(200, json=gemini_response("ok", [(REDIRECT, "trendyol.com")]))

    ans = await make(handler).search("q")
    assert seen["body"]["tools"] == [{"google_search": {}}]
    assert seen["key"] == "K"
    assert ans.sources[0].url == "https://www.trendyol.com/stanley/termos-p-9"
    assert ans.queries == ["stanley classic termos 1 l fiyat"]


async def test_find_offers_merges_json_and_grounding_and_excludes_origin():
    origin = "https://www.hepsiburada.com/stanley-classic-termos-1-l-yesil-pm-HBC00006Q7YW3"
    text = "```json\n" + json.dumps([
        {"site": "trendyol.com", "url": "https://www.trendyol.com/stanley/x-p-1", "match": "exact"},
        {"site": "hepsiburada.com", "url": origin, "match": "exact"},
        {"site": "n11.com", "url": "https://www.n11.com/urun/stanley-2", "match": "likely"},
    ]) + "\n```"

    def handler(req):
        if req.url.host == "vertexaisearch.cloud.google.com":
            return httpx.Response(302, headers={"location": "https://www.akakce.com/termos/en-ucuz-stanley.html"})
        return httpx.Response(200, json=gemini_response(text, [(REDIRECT, "akakce")]))

    offers = await make(handler).find_offers({"name": "Stanley Classic Termos 1 L", "brand": "Stanley"}, origin)
    urls = [o["url"] for o in offers]
    assert origin not in urls
    assert urls[0] == "https://www.trendyol.com/stanley/x-p-1"  # exact önce
    assert "https://www.akakce.com/termos/en-ucuz-stanley.html" in urls  # grounding'den eklendi


async def test_find_voice_sources():
    text = json.dumps([{"url": "https://www.sikayetvar.com/stanley/kapak-sizdiriyor", "kind": "complaint",
                        "topic": "Kapak sızdırıyor"}])

    def handler(req):
        return httpx.Response(200, json=gemini_response(text, []))

    v = await make(handler).find_voice_sources({"name": "Stanley Termos"})
    assert v[0]["site"] == "sikayetvar.com" and v[0]["kind"] == "complaint"


async def test_errors():
    with pytest.raises(GeminiError, match="no_gemini_key"):
        await GeminiSearch("").search("q")
    with pytest.raises(GeminiError, match="http_429"):
        await make(lambda r: httpx.Response(429, text="quota")).search("q")


@pytest.mark.parametrize("text,expected", [
    ('```json\n[{"a":1}]\n```', [{"a": 1}]),
    ('İşte sonuçlar: [{"a":1}] umarım yardımcı olur', [{"a": 1}]),
    ("bulamadım", None),
])
def test_parse_json_block(text, expected):
    assert parse_json_block(text) == expected
