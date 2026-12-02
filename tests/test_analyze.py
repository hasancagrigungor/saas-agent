import json

import httpx
from fastapi.testclient import TestClient

from app.analyze.sales_kit import analyze, build_prompt, build_sources, postprocess
from app.fetch.chain import FetchChain
from app.wiro.client import WiroClient
from tests.test_extract import FakeFetcher, FakeSearch, PLAIN_HTML, PRODUCT_HTML, page, page_ids

REVIEWS = [
    {"text": "Kahveyi 12 saat sıcak tutuyor, çok memnunum", "rating": 5, "source_url": "https://t.com/yorumlar"},
    {"text": "Kapağı sızdırıyor, çantamı ıslattı", "rating": 2, "source_url": "https://t.com/yorumlar"},
    {"text": "Kargo çok geç geldi", "rating": 3, "source_url": "https://n11.com/p"},
]
QUESTIONS = [{"question": "Bulaşık makinesinde yıkanır mı?", "answer": "Evet yıkanabilir.", "source_url": "https://t.com/saticiya-sor"}]
VOICE = [{"url": "https://www.sikayetvar.com/stanley/kapak", "kind": "complaint", "topic": "Kapak sızdırma şikâyeti"}]
POSITION = {"low": 2400.0, "high": 2900.0, "this": 2499.9, "sites": 3, "pct": 20}


def model_output(**over):
    out = {
        "summary": "Isı korumasıyla öne çıkıyor, kapak sızdırması en büyük endişe.",
        "market_insight": {"insight": "3 satıcı var.", "price_advice": "Fiyatı koru."},
        "praises": [{"title": "Isı koruma", "detail": "Uzun süre sıcak tutuyor", "mentions": 1,
                     "quote": "12 saat sıcak tutuyor", "source_ids": ["R1"]}],
        "complaints": [
            {"title": "Kapak sızdırması", "detail": "...", "mentions": 2, "quote": "Kapağı sızdırıyor",
             "source_ids": ["R2", "V1", "R99"], "copy_fix": "Kapağın tam kapandığında sızdırmaz olduğunu belirt"},
            {"title": "Kargo", "detail": "...", "mentions": 1, "quote": "kurye kutuyu fırlattı",  # uydurma alıntı
             "source_ids": ["R3"], "copy_fix": "Kargo süresini net yaz"},
        ],
        "pre_purchase_questions": [{"question": "Bulaşık makinesinde yıkanır mı?", "answer": "Evet.",
                                    "answer_basis": "seller_answer", "source_ids": ["Q1"]}],
        "copy": {"title": "Stanley Classic Termos 1 L – " + "Gün Boyu Sıcak " * 10, "short_description": "x" * 350,
                 "bullets": ["a", "b", "c", "d", "e", "f"],
                 "faq": {"question": "Bulaşık makinesinde yıkanır mı?", "answer": "Evet.", "source_ids": ["Q1"]},
                 "keywords": ["termos"]},
        "media": {"scene": "Kamp sabahı", "image_prompt": "Keep the product identical...",
                  "video_prompt": "Slow dolly-in...", "voiceover": "Sabahın ilk kahvesi akşama kadar sıcak."},
    }
    out.update(over)
    return out


def wiro_with(payload, calls=None):
    def handler(req):
        body = json.loads(req.content)
        if calls is not None:
            calls.append(body)
        text = json.dumps(payload)
        return httpx.Response(200, json={"result": True, "tasklist": [{
            "id": "9", "status": "task_postprocess_end", "pexit": "0", "debugoutput": text, "totalcost": "0.03"}]})
    return WiroClient("K", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), retry_wait=0)


def test_prompt_has_ids_market_and_position():
    src = build_sources(REVIEWS, QUESTIONS, VOICE)
    assert list(src) == ["R1", "R2", "R3", "Q1", "V1"]
    p = build_prompt({"name": "Stanley"}, [{"site": "t.com", "price": 2499.9, "currency": "TRY", "in_stock": True,
                                            "origin": True}], POSITION, src)
    assert "[R2] 2★ Kapağı sızdırıyor" in p and "[Q1] SORU:" in p and "[V1] (complaint)" in p
    assert "(bu sayfa)" in p and "en uygun fiyatlılar arasında" in p


def test_postprocess_maps_ids_to_urls_and_drops_unknown_ids():
    kit = postprocess(model_output(), build_sources(REVIEWS, QUESTIONS, VOICE), POSITION)
    c0 = kit["complaints"][0]
    assert c0["source_ids"] == ["R2", "V1"]  # R99 yok
    assert c0["source_urls"] == ["https://t.com/yorumlar", "https://www.sikayetvar.com/stanley/kapak"]
    assert c0["quote_verified"] is True and c0["supported"]


def test_fabricated_quote_is_replaced_with_source_text():
    kit = postprocess(model_output(), build_sources(REVIEWS, QUESTIONS, VOICE), POSITION)
    c1 = kit["complaints"][1]
    assert c1["quote_verified"] is False and c1["quote"] == "Kargo çok geç geldi"


def test_copy_limits_and_faq_sources():
    kit = postprocess(model_output(), build_sources(REVIEWS, QUESTIONS, VOICE), POSITION)
    assert len(kit["copy"]["title"]) <= 100 and not kit["copy"]["title"].endswith(" ")
    assert len(kit["copy"]["bullets"]) == 5
    assert kit["copy"]["faq"]["source_urls"] == ["https://t.com/saticiya-sor"]
    assert kit["market_insight"]["position"].startswith("Bu ürün 3 satıcı arasında")
    assert kit["source_count"] == {"reviews": 3, "questions": 1, "web": 1}


def test_unsupported_insight_flagged():
    out = model_output(praises=[{"title": "Şık", "detail": "", "mentions": 0, "quote": "", "source_ids": []}])
    kit = postprocess(out, build_sources(REVIEWS, QUESTIONS, VOICE), POSITION)
    assert kit["praises"][0]["supported"] is False


async def test_analyze_calls_wiro_with_schema():
    calls = []
    kit, err = await analyze(wiro_with(model_output(), calls), {"name": "Stanley"}, [], POSITION,
                             REVIEWS, QUESTIONS, VOICE, model="google/gemini-4-hydrogen")
    assert err is None and kit["model"] == "google/gemini-4-hydrogen" and kit["cost_usd"] == 0.03
    assert calls[0]["response_format"]["name"] == "sales_kit" and calls[0]["thinkingLevel"] == "low"
    assert "ASLA" not in calls[0]["prompt"] and "KAYNAKLAR" in calls[0]["prompt"]


async def test_analyze_without_key():
    kit, err = await analyze(WiroClient(""), {}, [], None, [], [], [])
    assert kit is None and err == "no_wiro_key"


def test_kit_endpoint_end_to_end():
    origin = "https://www.trendyol.com/stanley/termos-p-1"
    pages = {origin: PRODUCT_HTML, "https://www.n11.com/urun/stanley-1": PLAIN_HTML}
    calls = []

    def handler(req):
        body = json.loads(req.content)
        calls.append(body)
        if "komisyon" in body.get("systemInstructions", ""):
            text = json.dumps({"rates": [{"platform": "Trendyol", "category_matched": "Termos", "rate_pct": 21,
                                          "fixed_fee_try": None, "source_url": "https://x.com", "note": ""}]})
        elif body.get("response_format", {}).get("name") == "competitors":
            text = json.dumps({"category": "Termos", "use_case": "Sıcak içecek", "competitors": []})
        elif body.get("response_format", {}).get("name") == "pages":
            text = json.dumps({"pages": [page(i, price=2499.9 if i == 0 else 2650.0,
                                              reviews=[{"text": "Kahveyi 12 saat sıcak tutuyor", "rating": 5, "date": None}] if i == 0 else [])
                                         for i, _ in page_ids(body["prompt"])]})
        else:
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
        r = c.post("/api/kit", json={"url": origin})
    d = r.json()
    assert r.status_code == 200 and d["ok"], d
    # rakipler + çıkarım + analiz (arama FakeSearch'te): 3 Wiro çağrısı
    assert sorted(c["response_format"]["name"] for c in calls if "response_format" in c) == ["competitors", "pages", "sales_kit"]
    assert any("komisyon" in c.get("systemInstructions", "") for c in calls)  # platform/komisyon araması
    assert "platform" in d and [r["platform"] for r in d["platform"]["rows"]] == ["Trendyol", "Hepsiburada", "Amazon", "n11"]
    assert d["insights"]["praises"][0]["source_urls"] == [origin]
    assert d["insights"]["copy"]["title"]
    assert d["wiro_spent_usd"] == 0.04  # rakipler + çıkarım + komisyon + analiz
