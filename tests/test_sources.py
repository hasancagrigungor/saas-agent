import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.analyze.sales_kit import build_sources, postprocess
from app.fetch.base import FetchError
from app.fetch.chain import FetchChain
from app.fetch.scrapedo import ScrapeDoFetcher
from app.search.competitors import find_competitors
from app.search.sources import akakce_search, eksi_search, search_query, sikayetvar_brand, slug, voice_pages
from app.wiro.client import WiroClient
from tests.test_extract import FakeFetcher, FakeSearch, PLAIN_HTML, PRODUCT_HTML, page, page_ids


def test_slug_and_query():
    assert slug("Arzum Okka") == "arzum-okka" and slug("Şeker Çiçeği") == "seker-cicegi"
    q = search_query({"name": "Stanley Classic 1 Litre Vakumlu Çelik Termos Orijinal", "brand": "Stanley"})
    assert q == "Stanley Classic 1 Litre Vakumlu Çelik"
    assert search_query({"name": "Classic Termos", "brand": "Stanley"}).startswith("Stanley Classic")
    assert akakce_search("stanley termos") == "https://www.akakce.com/arama/?q=stanley+termos"
    assert sikayetvar_brand("La Roche-Posay") == "https://www.sikayetvar.com/la-roche-posay"
    assert eksi_search("jbl flip 6") == "https://eksisozluk.com/?q=jbl+flip+6"


def test_voice_pages_always_include_sikayetvar_and_eksi():
    v = voice_pages({"name": "JBL Flip 6 Bluetooth Hoparlör", "brand": "JBL"})
    assert [x["site"] for x in v] == ["sikayetvar.com", "eksisozluk.com"]
    assert v[0]["url"] == "https://www.sikayetvar.com/jbl"


async def test_trendyol_geo_redirect_is_a_failure():
    def handler(req):
        return httpx.Response(200, text="<html>" + "x" * 5000 + "</html>",
                              headers={"scrape.do-resolved-url": "https://www.trendyol.com/en/select-country?cb=x"})

    f = ScrapeDoFetcher("T", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    with pytest.raises(FetchError, match="geo_redirect"):
        await f.fetch("https://www.trendyol.com/x-p-1")


async def test_openai_models_get_reasoning_param_names():
    seen = {}

    def handler(req):
        seen.update(json.loads(req.content))
        return httpx.Response(200, json={"result": True, "tasklist": [{"id": "1", "status": "task_postprocess_end",
                                                                       "pexit": "0", "debugoutput": "{}"}]})

    w = WiroClient("K", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    await w.llm("openai/gpt-5-5", "p", thinking="low", max_output_tokens=100, web_search=True)
    assert seen["reasoning"] == "low" and seen["max_output_tokens"] == 100 and "thinkingLevel" not in seen


async def test_find_competitors_builds_akakce_urls():
    out = {"category": "Termos", "use_case": "Sıcak içecek", "competitors": [
        {"name": "Thermos King 1.2 L", "brand": "Thermos", "why_compared": "Benzer fiyat", "advantage": "Daha büyük",
         "disadvantage": "Ağır", "search_query": "Thermos King 1.2"}]}

    def handler(req):
        body = json.loads(req.content)
        assert body["webSearch"] == "true" and body["response_format"]["name"] == "competitors"
        return httpx.Response(200, json={"result": True, "tasklist": [{"id": "1", "status": "task_postprocess_end",
                                                                       "pexit": "0", "debugoutput": json.dumps(out)}]})

    w = WiroClient("K", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    data, err = await find_competitors(w, {"name": "Stanley Classic"}, 2649.0)
    assert err is None and data["category"] == "Termos"
    assert data["competitors"][0]["search_url"] == "https://www.akakce.com/arama/?q=Thermos+King+1.2"


def test_seller_answer_without_question_source_is_downgraded():
    src = build_sources([{"text": "Güzel", "source_url": "u"}], [], [])
    raw = {"praises": [], "complaints": [], "copy": {}, "market_insight": {},
           "pre_purchase_questions": [{"question": "Orijinal mi?", "answer": "Evet", "answer_basis": "seller_answer",
                                       "source_ids": ["R1"]}]}
    q = postprocess(raw, src, None)["pre_purchase_questions"][0]
    assert q["answer_basis"] == "unknown" and q["basis_downgraded"]


def test_kit_with_akakce_market_and_competitors():
    origin = "https://www.hepsiburada.com/stanley-termos-pm-HBC1"
    ak = akakce_search("Stanley Classic Termos 1 L")
    comp_url = akakce_search("Thermos King 1.2")
    pages = {origin: PRODUCT_HTML, ak: PLAIN_HTML, comp_url: PLAIN_HTML,
             "https://www.n11.com/urun/stanley-1": PLAIN_HTML}
    calls = []

    def handler(req):
        body = json.loads(req.content)
        name = body.get("response_format", {}).get("name")
        calls.append(name)
        if name == "competitors":
            text = json.dumps({"category": "Termos", "use_case": "Sıcak içecek", "competitors": [
                {"name": "Thermos King 1.2", "brand": "Thermos", "why_compared": "Aynı fiyat bandı",
                 "advantage": "Büyük", "disadvantage": "Ağır", "search_query": "Thermos King 1.2"}]})
        elif name == "pages":
            out = []
            for i, u in page_ids(body["prompt"]):
                if u == ak:
                    out.append(page(i, is_product_page=False, listings=[
                        {"title": "Stanley Classic 1 L", "price": 2399.0, "seller_count": 14,
                         "url": "/termos/en-ucuz-stanley.html", "matches_target": "yes"}]))
                elif u == comp_url:
                    out.append(page(i, is_product_page=False, listings=[
                        {"title": "Thermos King 1.2 L", "price": 1899.0, "seller_count": 6, "url": None,
                         "matches_target": "yes"},
                        {"title": "Alakasız", "price": 10.0, "seller_count": 1, "url": None, "matches_target": "no"}]))
                elif "n11" in u:
                    out.append(page(i, price=2700.0, seller="TermosCu"))
                else:
                    out.append(page(i, price=2499.9))
            text = json.dumps({"pages": out})
        else:
            from tests.test_analyze import model_output
            text = json.dumps(model_output())
        return httpx.Response(200, json={"result": True, "tasklist": [{"id": "1", "status": "task_postprocess_end",
                                                                       "pexit": "0", "debugoutput": text, "totalcost": "0.01"}]})

    from app.main import _hits, app
    _hits.clear()
    with TestClient(app) as c:
        svc = app.state.services
        svc.fetch_chain = FetchChain([FakeFetcher(pages)])
        svc.search = FakeSearch()
        svc.wiro = WiroClient("K", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        # ürün adı JSON-LD'den "Stanley Classic Termos 1 L" -> Akakçe sorgusu bununla kurulur
        r = c.post("/api/kit", json={"url": origin})
    d = r.json()
    assert r.status_code == 200 and d["ok"], d
    ak_row = next(m for m in d["market"] if m["site"] == "akakce.com")
    assert ak_row["price"] == 2399.0 and ak_row["seller"] == "14 satıcı"
    assert ak_row["url"] == "https://www.akakce.com/termos/en-ucuz-stanley.html"
    assert d["price_position"]["low"] == 2399.0 and d["price_position"]["high"] == 2700.0
    comp = d["competitors"][0]
    assert comp["name"] == "Thermos King 1.2" and comp["price"] == 1899.0 and comp["why_compared"]
    assert d["category"] == "Termos"


def test_akakce_product_links_skip_popular_header_links():
    from app.search.sources import akakce_product_links
    html = ('<a href="/ps5-oyunlari/en-ucuz-grand-theft-auto-6-ps5-oyunu-fiyati,953349264.html">'
            '<a href="/cep-telefonu/en-ucuz-iphone-17-fiyati,370526300.html">'
            '<a href="/termos/en-ucuz-stanley-klasik-vakumlu-1-lt-celik-fiyati,522197171.html">'
            '<a href="/termos/en-ucuz-stanley-go-0-7-lt-fiyati,11.html">')
    links = akakce_product_links(html, "Stanley Classic 1 Litre Vakumlu Çelik", "Stanley")
    assert links[0] == "https://www.akakce.com/termos/en-ucuz-stanley-klasik-vakumlu-1-lt-celik-fiyati,522197171.html"
    assert all("iphone" not in l and "grand-theft" not in l for l in links)



def test_flag_outliers_uses_origin_price():
    from app.pipeline import flag_outliers
    m = flag_outliers([{"price": 2649.0, "origin": True}, {"price": 7670.65}, {"price": 2399.0}])
    assert [x["outlier"] for x in m] == [False, True, False]
    # ürün fiyatı yoksa ve 3'ten az fiyat varsa kimse işaretlenmez
    assert [x["outlier"] for x in flag_outliers([{"price": 100.0}, {"price": 900.0}])] == [False, False]
    m = flag_outliers([{"price": 100.0}, {"price": 110.0}, {"price": 120.0}, {"price": 1000.0}])
    assert [x["outlier"] for x in m] == [False, False, False, True]
