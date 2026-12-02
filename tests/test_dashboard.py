import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.jobs import Job
from tests.test_analyze import model_output

RESULT = {
    "ok": True, "product": {"name": "Stanley Classic Termos 1 L", "brand": "Stanley", "price": 2649.0},
    "category": "Termos", "use_case": "Sıcak içecek taşıma",
    "market": [
        {"site": "hepsiburada.com", "url": "https://hb.com/p", "origin": True, "via": "scrapedo", "price": 2649.0,
         "in_stock": True, "seller": "ENKA", "price_source": "jsonld"},
        {"site": "akakce.com", "url": "https://ak.com/p", "origin": False, "via": "scrapedo", "price": 2399.0,
         "in_stock": None, "seller": "X · Trendyol", "price_source": "akakce_offer", "outlier": False},
    ],
    "price_position": {"low": 2399.0, "high": 2649.0, "this": 2649.0, "sites": 2, "pct": 100},
    "competitors": [{"name": "Thermos King", "price": 1899.0, "why_compared": "Benzer", "advantage": "Büyük",
                     "disadvantage": "Ağır", "url": "https://ak.com/c", "match": "yes"}],
    "fetch_log": [{"url": "https://hb.com/p", "role": "origin", "attempts": [{"provider": "scrapedo", "ok": True}]},
                  {"url": "https://x.com/y", "role": "voice", "attempts": [{"provider": "scrapedo", "ok": False}]}],
    "voice_sources": [{"site": "sikayetvar.com", "url": "https://sikayetvar.com/stanley"}],
    "insights": {**model_output(), "market_insight": {"insight": "İ", "price_advice": "Fiyatı koru", "position": "Bu ürün 2 satıcı arasında"},
                 "source_count": {"reviews": 3, "questions": 1, "web": 1}},
    "media": {"source_image": "https://img/p.jpg", "image": {"url": "https://fal/scene.jpg"},
              "video": {"url": "https://fal/clip.mp4", "cover_image": "https://fal/scene.jpg", "duration_s": 5},
              "brief": {"scene": "Kamp", "voiceover": "Sıcak kalır."}, "errors": {}},
    "wiro_spent_usd": 0.22,
}
# insights.praises source_urls alanı postprocess'ten gelir; şablon boş listeyle de çalışmalı
for x in RESULT["insights"]["praises"] + RESULT["insights"]["complaints"]:
    x["source_urls"] = ["https://hb.com/p"]


def client_with_job(status="done", result=RESULT):
    from app.main import app
    c = TestClient(app)
    c.__enter__()
    store = app.state.jobs
    job = Job(id="kit1", url="https://hb.com/p", status=status, result=result)
    store.jobs[job.id] = job
    return c, app


def test_index_and_kit_page_render_all_sections():
    c, _ = client_with_job()
    try:
        home = c.get("/").text
        assert "Kiti oluştur" in home and "Uygulamaya gir" in home and "/static/logo-horizontal.png" in home and "/static/favicon.png" in home
        assert c.get("/static/logo-square.png").status_code == 200
        html = c.get("/kit/kit1").text
        title = RESULT["insights"]["copy"]["title"]
        assert title in html  # dict.copy metodu yerine "copy" alanı okunmalı
        for needle in ("Pazar kartı", "2.649 TL", "2.399 TL", "Thermos King", "Müşteri sesi", "Isı koruma",
                       "Ürün sayfası metni", "https://fal/clip.mp4", "Kaynak izi", "sikayetvar.com", "/kit/kit1/pdf"):
            assert needle in html, needle
        assert 'id="progress" hidden' in html  # iş bitti: ilerleme paneli gizli
        assert "✦ Sohbet" in html and 'data-pane="rakipler"' in html
        assert "Kapak sızdırması" in c.get("/kit/kit1/sections").text
    finally:
        c.__exit__(None, None, None)


def test_kit_running_shows_progress_and_disabled_pdf():
    c, _ = client_with_job(status="running", result=None)
    try:
        html = c.get("/kit/kit1").text
        assert "Ajan çalışıyor" in html and 'aria-disabled="true"' in html
        assert c.get("/kit/kit1/sections").text == ""
        assert c.get("/kit/kit1/pdf").status_code == 409
        assert c.get("/kit/yok").status_code == 404
    finally:
        c.__exit__(None, None, None)


def test_print_template_renders():
    from app.main import templates
    html = templates.get_template("print.html").render(k=RESULT, media=RESULT["media"], link="http://x/kit/kit1",
                                                       created="02.12.2026", logo_data="data:image/png;base64,AA")
    assert "Satış Kiti" in html and 'src="data:image/png;base64,AA"' in html and "https://fal/clip.mp4" in html and "printonly" in html


def test_app_page_and_panes():
    c, _ = client_with_job()
    try:
        assert "Hangi ürünü satışa hazırlayalım?" in c.get("/app").text
        panes = c.get("/kit/kit1/panes").text
        assert 'data-pane="ozet"' in panes and "Kapak sızdırması" in panes and "2.649 TL" in panes
    finally:
        c.__exit__(None, None, None)


def test_chat_uses_kit_data_and_persists():
    import httpx
    from app.wiro.client import WiroClient
    seen = {}

    def handler(req):
        body = json.loads(req.content)
        seen["prompt"] = body["prompt"]
        return httpx.Response(200, json={"result": True, "tasklist": [{"id": "1", "status": "task_postprocess_end",
                                                                       "pexit": "0", "debugoutput": "Fiyatı 2.499 TL'ye çek."}]})

    c, app = client_with_job()
    try:
        app.state.services.wiro = WiroClient("K", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        r = c.post("/api/kits/kit1/chat", json={"message": "Fiyatımı nasıl konumlamalıyım?"})
        assert r.status_code == 200 and r.json()["answer"].startswith("Fiyatı")
        assert "KİT VERİSİ" in seen["prompt"] and "Thermos King" in seen["prompt"] and "Fiyatımı nasıl" in seen["prompt"]
        msgs = c.get("/api/kits/kit1/chat").json()["messages"]
        assert [m["role"] for m in msgs][-2:] == ["user", "assistant"]
        # ikinci soru önceki konuşmayı da taşır
        c.post("/api/kits/kit1/chat", json={"message": "Peki kampanya metni?"})
        assert "Fiyatı 2.499" in seen["prompt"]
    finally:
        c.__exit__(None, None, None)


def test_chat_waits_for_kit():
    c, _ = client_with_job(status="running", result=None)
    try:
        assert c.post("/api/kits/kit1/chat", json={"message": "x"}).status_code == 409
        assert c.post("/api/kits/kit1/chat", json={"message": ""}).status_code == 422
    finally:
        c.__exit__(None, None, None)


def test_catalog_pdf_template_renders_all_pages():
    from app.main import kit_stages, templates
    from app.pipeline import refresh_market_view
    k = refresh_market_view(RESULT)
    html = templates.get_template("catalog.html").render(k=k, media=RESULT["media"], link="http://x/kit/kit1",
                                                         logo_data="data:image/png;base64,AA", created="02.12.2026",
                                                         stages=kit_stages(RESULT), people=None)
    assert html.count('<section class="page') == 6
    for needle in ("Piyasada nerede duruyor?", "Neden alıyorlar", "Gerçek fotoğraftan", "Bu kit nasıl hazırlandı", "2.399 TL"):
        assert needle in html, needle
