import json

import httpx
import pytest

from app.extract.structured import _to_float, extract_product
from app.fetch.apify_pool import AllTokensExhausted, ApifyError, ApifyPool
from app.fetch.base import FetchError, FetchResult
from app.fetch.chain import FetchChain
from app.fetch.scrapedo import ScrapeDoFetcher

PRODUCT_HTML = (
    "<html><head><script type='application/ld+json'>"
    + json.dumps({
        "@context": "https://schema.org", "@type": "Product", "name": "Stanley Classic Termos 1 L",
        "brand": {"@type": "Brand", "name": "Stanley"},
        "aggregateRating": {"ratingValue": "4.8", "reviewCount": "1520"},
        "offers": {"@type": "Offer", "price": "2.499,90", "priceCurrency": "TRY",
                   "availability": "https://schema.org/InStock"},
    })
    + "</script></head><body>" + ("x" * 4000) + "</body></html>"
)


def tok_of(req: httpx.Request) -> str:
    return req.headers["authorization"].split()[-1]


# ---------------- Apify havuzu ----------------
async def test_pool_switches_token_when_credits_exhausted():
    calls = []

    def handler(req):
        calls.append(tok_of(req))
        if tok_of(req) == "A":
            return httpx.Response(402, json={"error": {"type": "not-enough-usage-to-run-paid-actor"}})
        return httpx.Response(201, json=[{"ok": 1}])

    pool = ApifyPool(["A", "B"], client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert await pool.run_actor("apify/x", {}) == [{"ok": 1}]
    assert calls == ["A", "B"]
    assert pool.states[0].exhausted and pool.states[1].usable
    # İkinci çağrı bitmiş token'ı hiç denememeli
    calls.clear()
    await pool.run_actor("apify/x", {})
    assert calls == ["B"]


async def test_pool_detects_monthly_limit_on_403():
    def handler(req):
        if tok_of(req) == "A":
            return httpx.Response(403, json={"error": {"type": "platform-feature-disabled",
                                                       "message": "Monthly usage hard limit exceeded"}})
        return httpx.Response(201, json=[])

    pool = ApifyPool(["A", "B"], client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    await pool.run_actor("apify/x", {})
    assert pool.states[0].exhausted


async def test_pool_retries_429_then_moves_on():
    calls = []

    def handler(req):
        calls.append(tok_of(req))
        return httpx.Response(429) if tok_of(req) == "A" else httpx.Response(201, json=[1])

    pool = ApifyPool(["A", "B"], client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), backoff_base=0)
    assert await pool.run_actor("a/b", {}) == [1]
    assert calls == ["A", "A", "B"]
    assert pool.states[0].usable  # rate limit kredi bitmesi değildir


async def test_pool_does_not_burn_tokens_on_input_error():
    calls = []

    def handler(req):
        calls.append(tok_of(req))
        return httpx.Response(400, json={"error": {"type": "invalid-input", "message": "field url missing"}})

    pool = ApifyPool(["A", "B"], client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    with pytest.raises(ApifyError):
        await pool.run_actor("a/b", {})
    assert calls == ["A"]
    assert all(s.usable for s in pool.states)


async def test_pool_all_exhausted():
    def handler(req):
        return httpx.Response(402, json={})

    pool = ApifyPool(["A", "B"], client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    with pytest.raises(AllTokensExhausted):
        await pool.run_actor("a/b", {})


async def test_pool_orders_by_remaining_credit():
    limits = {"A": (5.0, 4.9), "B": (5.0, 1.0), "C": (5.0, 5.0)}  # (limit, used)

    def handler(req):
        if req.url.path.endswith("/limits"):
            lim, used = limits[tok_of(req)]
            return httpx.Response(200, json={"data": {"limits": {"maxMonthlyUsageUsd": lim},
                                                      "current": {"monthlyUsageUsd": used}}})
        return httpx.Response(201, json=[tok_of(req)])

    pool = ApifyPool(["A", "B", "C"], client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    await pool.refresh_limits()
    assert [s.token for s in pool.ordered()] == ["B", "A"]  # C 0 kredi -> exhausted
    assert pool.states[2].exhausted
    assert await pool.run_actor("a/b", {}) == ["B"]
    assert all("…" in h["token"] and len(h["token"]) <= 5 for h in pool.health())


# ---------------- Scrape.do ----------------
async def test_scrapedo_success_and_params():
    seen = {}

    def handler(req):
        seen.update(dict(req.url.params))
        return httpx.Response(200, text=PRODUCT_HTML)

    f = ScrapeDoFetcher("T", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    r = await f.fetch("https://www.trendyol.com/x-p-1")
    assert r.via == "scrapedo"
    assert seen["render"] == "true" and seen["super"] == "true" and seen["geoCode"] == "tr"


async def test_scrapedo_captcha_page_raises():
    def handler(req):
        return httpx.Response(200, text="<html><title>Just a moment...</title>" + "a" * 4000)

    f = ScrapeDoFetcher("T", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    with pytest.raises(FetchError) as e:
        await f.fetch("https://x.com")
    assert e.value.reason == "blocked_page"


# ---------------- Zincir ----------------
class Fake:
    def __init__(self, name, html=None, err=None):
        self.name, self.html, self.err = name, html, err

    async def fetch(self, url):
        if self.err:
            raise FetchError(self.name, self.err)
        return FetchResult(url, url, self.html, 200, self.name, 1)


async def test_chain_falls_back_until_valid_page():
    chain = FetchChain([
        Fake("scrapedo", err="timeout"),
        Fake("playwright", html="<html>" + "no price here " * 500 + "</html>"),
        Fake("apify", html=PRODUCT_HTML),
    ])
    res = await chain.fetch("https://x.com/p")
    assert res.ok and res.result.via == "apify"
    assert [(a.provider, a.ok, a.reason) for a in res.attempts] == [
        ("scrapedo", False, "timeout"),
        ("playwright", False, "no_price_found"),
        ("apify", True, ""),
    ]


async def test_chain_stops_at_first_success():
    chain = FetchChain([Fake("scrapedo", html=PRODUCT_HTML), Fake("playwright", err="x")])
    res = await chain.fetch("u")
    assert res.result.via == "scrapedo" and len(res.attempts) == 1


# ---------------- Çıkarım ----------------
def test_extract_jsonld_product():
    p = extract_product(PRODUCT_HTML)
    assert p["name"] == "Stanley Classic Termos 1 L"
    assert p["brand"] == "Stanley"
    assert p["price"] == 2499.90 and p["currency"] == "TRY"
    assert p["in_stock"] is True and p["rating"] == 4.8


@pytest.mark.parametrize("raw,val", [
    ("1.299,90", 1299.90), ("1,299.90", 1299.90), ("2499", 2499.0),
    ("₺ 349,99", 349.99), ("12.999 TL", 12999.0), (1999, 1999.0),
])
def test_price_parsing(raw, val):
    assert _to_float(raw) == val
