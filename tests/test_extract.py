import json
import re

import httpx
import pytest
from fastapi.testclient import TestClient

from app.extract.review_urls import review_urls
from app.extract.wiro_extract import PageInput, extract_pages, scrub
from app.fetch.base import FetchError, FetchResult
from app.fetch.chain import FetchChain
from app.search.base import GroundedAnswer, SearchBase
from app.wiro.client import WiroClient
from tests.test_fetch import PRODUCT_HTML  # JSON-LD fiyatı 2499.90 TRY

PLAIN_HTML = "<html><body>" + "Ürün açıklaması " * 300 + " Fiyat: 2.650,00 TL Sepete ekle</body></html>"


def wiro_returning(payload, calls=None, fail_schema=False):
    def handler(req):
        body = json.loads(req.content)
        if calls is not None:
            calls.append(body)
        if fail_schema and "response_format" in body:
            return httpx.Response(200, json={"result": False, "errors": [{"code": 0, "message": "response_format not supported"}]})
        text = json.dumps(payload)
        return httpx.Response(200, json={"result": True, "tasklist": [{
            "id": "1", "status": "task_postprocess_end", "pexit": "0", "debugoutput": text, "totalcost": "0.01",
            "outputs": [{"contenttype": "raw", "content": {"segments": [{"type": "answer", "text": text}]}}]}]})
    return WiroClient("K", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), retry_wait=0)


def page_ids(prompt):
    """Prompt'taki (page_id, url) çiftleri: gerçek model de genel page_id'yi kullanır."""
    ids = [int(x) for x in re.findall(r"=== SAYFA page_id=(\d+) ===", prompt)]
    urls = [l.split("URL: ")[1] for l in prompt.splitlines() if l.startswith("URL: ")]
    return list(zip(ids, urls))


def page(i, **kw):
    base = {"page_id": i, "is_product_page": True, "same_product": "yes", "product_name": "Stanley", "price": None,
            "old_price": None, "currency": None, "in_stock": True, "seller": None, "shipping": None,
            "rating": None, "review_count": None, "reviews": [], "questions": []}
    return {**base, **kw}


async def test_single_call_for_all_pages_with_schema_and_merge():
    calls = []
    payload = {"pages": [
        page(0, price=2499.9, reviews=[{"text": "Sıcak tutuyor, mail: ali@x.com", "rating": 5, "date": "2026-11-01"}]),
        page(1, price=2650.0, seller="TermosDünyası",
             questions=[{"question": "Kapak sızdırır mı?", "answer": "Hayır, 0532 111 22 33'ü arayın"}]),
    ]}
    w = wiro_returning(payload, calls)
    data, err = await extract_pages(w, [PageInput("https://a.com/p", PRODUCT_HTML, "scrapedo", "origin"),
                                        PageInput("https://b.com/p", PLAIN_HTML, "scrapedo", "offer")],
                                    {"name": "Stanley Classic"})
    assert err is None and len(calls) == 1
    assert calls[0]["response_format"]["type"] == "json_schema"
    assert "page_id=1" in calls[0]["prompt"] and "2.650,00 TL" in calls[0]["prompt"]
    a, b = data
    assert a.price == 2499.9 and a.price_source == "jsonld" and a.currency == "TRY"
    assert b.price == 2650.0 and b.price_source == "wiro" and b.currency == "TRY" and b.seller == "TermosDünyası"
    assert "[e-posta]" in a.reviews[0]["text"] and "ali@x.com" not in a.reviews[0]["text"]
    assert "[telefon]" in b.questions[0]["answer"]


async def test_jsonld_wins_price_conflict():
    w = wiro_returning({"pages": [page(0, price=1999.0)]})
    data, _ = await extract_pages(w, [PageInput("u", PRODUCT_HTML)], {})
    assert data[0].price == 2499.9 and data[0].price_conflict == {"jsonld": 2499.9, "wiro": 1999.0}


async def test_retries_without_schema_if_rejected():
    calls = []
    w = wiro_returning([page(0, price=2650.0)], calls, fail_schema=True)
    data, err = await extract_pages(w, [PageInput("u", PLAIN_HTML)], {})
    assert err is None and len(calls) == 2 and "response_format" not in calls[1]
    assert data[0].price == 2650.0


async def test_wiro_balance_error_falls_back_to_structured():
    def handler(req):
        return httpx.Response(200, json={"result": False, "errors": [{"code": 97, "message": "Insufficient balance"}]})
    w = WiroClient("K", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    data, err = await extract_pages(w, [PageInput("u", PRODUCT_HTML)], {})
    assert err.startswith("wiro:") and data[0].extracted_by == "structured" and data[0].price == 2499.9


async def test_missing_page_in_output_uses_structured():
    w = wiro_returning({"pages": []})
    data, _ = await extract_pages(w, [PageInput("u", PRODUCT_HTML)], {})
    assert data[0].extracted_by == "structured"


def test_scrub():
    assert scrub("Ara: +90 532 111 22 33 ya da a.b@c.com.tr") == "Ara: [telefon] ya da [e-posta]"


@pytest.mark.parametrize("url,expected", [
    ("https://www.trendyol.com/tefal/c38506-tava-28-cm-p-102321755?boutiqueId=1",
     ["https://www.trendyol.com/tefal/c38506-tava-28-cm-p-102321755/yorumlar",
      "https://www.trendyol.com/tefal/c38506-tava-28-cm-p-102321755/saticiya-sor"]),
    ("https://www.hepsiburada.com/stanley-classic-termos-1-l-yesil-pm-HBC00006Q7YW3",
     ["https://www.hepsiburada.com/stanley-classic-termos-1-l-yesil-pm-HBC00006Q7YW3-yorumlari"]),
    ("https://www.amazon.com.tr/Logitech-Performans/dp/B07W5JKHFZ",
     ["https://www.amazon.com.tr/product-reviews/B07W5JKHFZ/"]),
    ("https://www.kitapyurdu.com/kitap/atomik-aliskanliklar/540793.html", []),
])
def test_review_urls(url, expected):
    assert review_urls(url) == expected


# ---------------- uçtan uca /api/discover (ağsız) ----------------
class FakeFetcher:
    name = "scrapedo"

    def __init__(self, pages):
        self.pages = pages

    async def fetch(self, url):
        if url not in self.pages:
            raise FetchError(self.name, "http_404", 404)
        return FetchResult(url, url, self.pages[url], 200, self.name, 5)


class FakeSearch(SearchBase):
    name = "wiro"
    enabled = True

    async def search(self, prompt):
        if "ÜRÜN SAYFASI" in prompt:
            return GroundedAnswer(json.dumps([
                {"url": "https://www.n11.com/urun/stanley-1", "match": "exact"},
                {"url": "https://www.n11.com/urun/stanley-yanlis", "match": "likely"},
            ]), provider="wiro")
        return GroundedAnswer('[{"url": "https://www.sikayetvar.com/stanley/kapak", "kind": "complaint", "topic": "Kapak"}]',
                              provider="wiro")


def test_discover_endpoint_end_to_end():
    origin = "https://www.trendyol.com/stanley/termos-p-1"
    pages = {
        origin: PRODUCT_HTML,
        origin + "/yorumlar": "<html><body>" + "Çok iyi termos. " * 300 + "</body></html>",
        "https://www.n11.com/urun/stanley-1": PLAIN_HTML,
        "https://www.n11.com/urun/stanley-yanlis": PLAIN_HTML.replace("2.650,00", "999,00"),
    }

    def wiro_handler(req):
        body = json.loads(req.content)
        if body.get("response_format", {}).get("name") == "competitors":
            text = json.dumps({"category": "Termos", "use_case": "x", "competitors": []})
            return httpx.Response(200, json={"result": True, "tasklist": [{"id": "1", "status": "task_postprocess_end",
                                                                           "pexit": "0", "debugoutput": text, "totalcost": "0"}]})
        prompt = body["prompt"]
        # sayfa sırası fetch tamamlanma sırasına göre değil, iş sırasına göre: origin, yorumlar, n11-1, n11-yanlis
        ids = {u: i for i, u in page_ids(prompt)}
        out = []
        for u, i in ids.items():
            if u.endswith("/yorumlar"):
                out.append(page(i, is_product_page=False, reviews=[{"text": "Kapak zor açılıyor", "rating": 3, "date": None}]))
            elif "yanlis" in u:
                out.append(page(i, same_product="no", price=999.0))
            elif "n11" in u:
                out.append(page(i, price=2650.0))
            else:
                out.append(page(i, price=2499.9, questions=[{"question": "Bulaşık makinesine girer mi?", "answer": "Evet"}]))
        text = json.dumps({"pages": out})
        return httpx.Response(200, json={"result": True, "tasklist": [{"id": "1", "status": "task_postprocess_end",
                                                                       "pexit": "0", "debugoutput": text, "totalcost": "0.02"}]})

    from app.main import app, _hits
    _hits.clear()
    with TestClient(app) as c:
        svc = app.state.services
        svc.fetch_chain = FetchChain([FakeFetcher(pages)])
        svc.search = FakeSearch()
        svc.wiro = WiroClient("K", client=httpx.AsyncClient(transport=httpx.MockTransport(wiro_handler)))
        r = c.post("/api/discover", json={"url": origin})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ok"] and not d["errors"].get("extract")
    assert [m["site"] for m in d["market"]] == ["trendyol.com", "n11.com"]
    assert d["rejected_offers"][0]["url"].endswith("stanley-yanlis")
    assert d["price_position"] == {"low": 2499.9, "high": 2650.0, "this": 2499.9, "sites": 2, "pct": 0}
    assert d["reviews"][0] == {"text": "Kapak zor açılıyor", "rating": 3, "date": None,
                              "source_url": origin + "/yorumlar", "source_role": "reviews"}
    assert d["questions"][0]["source_url"] == origin
    assert d["voice_sources"][0]["site"] == "sikayetvar.com"
    assert d["wiro_spent_usd"] == 0.02
    roles = [f["role"] for f in d["fetch_log"]]
    # saticiya-sor, Akakçe, Şikayetvar, Ekşi sahte fetcher'da 404 oldu ama loglandı
    assert roles.count("reviews") == 2 and roles.count("offer") == 2
    assert roles.count("voice") == 3 and roles.count("market_search") == 1
