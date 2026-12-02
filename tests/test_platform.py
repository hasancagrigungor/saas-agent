import json
from datetime import datetime, timedelta

import httpx

from app import platform_calc as pc
from app.wiro.client import WiroClient


def test_equal_margin_price_matches_hand_calculation():
    rows = pc.build_table("Hepsiburada", 2649, [{"platform": "Hepsiburada", "rate_pct": 20},
                                                 {"platform": "Trendyol", "rate_pct": 30}], 2399, 2800, [100, 500])
    by = {r["platform"]: r for r in rows}
    # 2649 * 0.8 = 2119.2 net -> Trendyol: 2119.2 / 0.7 = 3027.43
    assert by["Trendyol"]["price"] == 3027.43 and by["Trendyol"]["warn"] == "piyasanın üstünde"
    assert by["Hepsiburada"]["price"] == 2649.0 and by["Hepsiburada"]["is_base"]
    assert by["Trendyol"]["revenue"] == [302743, 1513715]
    assert by["Amazon"]["price"] is None  # oran bulunamadı -> tahmin yok


def test_own_site_has_no_base_commission():
    rows = pc.build_table(None, 1000, [{"platform": "Trendyol", "rate_pct": 20, "fixed_fee_try": 10}], None, None, None)
    assert {r["platform"]: r for r in rows}["Trendyol"]["price"] == 1262.5  # (1000 + 10) / 0.8


def test_sales_signals_parsing():
    s = pc.sales_signals("Son 3 günde 500+ kişi satın aldı · 12 bin favori · 230 kişinin sepetinde")
    assert s["recent_buyers"]["count"] == 500 and s["recent_buyers"]["days"] == 3
    assert s["favorites"] == 12000 and s["in_carts"] == 230


def test_estimate_from_buyer_signal():
    e = pc.estimate_sales(1000, [], {"recent_buyers": {"count": 300, "days": 3, "text": "son 3 günde 300 kişi aldı"}})
    assert e["basis"] == "sayfadaki satın alma sinyali" and e["monthly_units"] == [2100, 3600]


def test_estimate_from_recent_review_dates():
    now = datetime.now()
    reviews = [{"date": (now - timedelta(days=d)).strftime("%d.%m.%Y"), "source_role": "reviews"} for d in (2, 5, 9, 40, 70, 100)]
    e = pc.estimate_sales(600, reviews, {})
    # 6 örnekten 3'ü son 30 günde, 600 yoruma ölçek: 3 * 100 = 300 yorum/ay -> %5..%1 => 6000..30000
    assert e["basis"] == "son 30 gün yorum hızı" and e["monthly_units"] == [6000, 30000]


def test_estimate_without_any_signal():
    assert pc.estimate_sales(None, [], {})["monthly_units"] is None


def test_parse_turkish_dates():
    assert pc._parse_date("20 Kasım 2026") == datetime(2026, 11, 20)
    assert pc._parse_date("2026-11-20T10:00") == datetime(2026, 11, 20)
    assert pc._parse_date("dün") is None


async def test_lookup_uses_web_search_then_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("KITS_DB_PATH", str(tmp_path / "k.db"))
    calls = []
    rates = {"rates": [{"platform": p, "category_matched": "Termos", "rate_pct": r, "fixed_fee_try": None,
                        "source_url": "https://satici.example/komisyon", "note": ""}
                       for p, r in (("Trendyol", 21), ("Hepsiburada", 19), ("Amazon", 15), ("n11", 99))]}

    def handler(req):
        calls.append(json.loads(req.content))
        return httpx.Response(200, json={"result": True, "tasklist": [{"id": "1", "status": "task_postprocess_end",
                                                                       "pexit": "0", "debugoutput": json.dumps(rates)}]})

    w = WiroClient("K", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    got, err = await pc.lookup_rates(w, "Termos", "Stanley")
    assert err is None and calls[0]["webSearch"] == "true"
    by = {r["platform"]: r for r in got}
    assert by["Trendyol"]["rate_pct"] == 21 and by["n11"]["rate_pct"] is None  # %99 geçersiz sayılır
    # n11 kaydedilmedi -> 3 oran önbellekte; 4 platform eksik olduğu için tekrar arar
    assert len(pc.cached_rates("termos")) == 3
    assert {r["platform"] for r in pc.all_rates()} == {"Trendyol", "Hepsiburada", "Amazon"}


async def test_compute_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setenv("KITS_DB_PATH", str(tmp_path / "k.db"))
    pc.save_rates("termos", [{"platform": p, "category_matched": "Termos", "rate_pct": r, "source_url": None}
                             for p, r in (("Trendyol", 20), ("Hepsiburada", 18), ("Amazon", 15), ("n11", 17))])
    kit = {"category": "Termos", "product": {"name": "Stanley", "price": 2649, "review_count": 1200},
           "market": [{"origin": True, "url": "https://www.hepsiburada.com/x-pm-1", "price": 2649, "review_count": 1200}],
           "price_position": {"low": 2399, "high": 2899, "this": 2649}, "reviews": [],
           "sales_signals": {}}
    out = await pc.compute(WiroClient(""), kit)
    assert out["base_platform"] == "Hepsiburada" and out["sales"]["monthly_units"] == [1000, 5000]
    tr = next(r for r in out["rows"] if r["platform"] == "Trendyol")
    assert abs(tr["price"] - 2649 * 0.82 / 0.8) < 0.02 and tr["revenue"][0] == round(1000 * tr["price"])


def test_normalize_platform_dict_format():
    data = {"platforms": {"trendyol": {"rate_pct": 16.0, "source_url": "https://a"}, "amazon_tr": {"rate_pct": 15},
                          "hepsiburada": {"rate_pct": 18}, "n11": {"rate_pct": 15}}, "category": "Termos"}
    got = {r["platform"]: r["rate_pct"] for r in pc.normalize_rates(data)}
    assert got == {"Trendyol": 16.0, "Amazon": 15, "Hepsiburada": 18, "n11": 15}



async def test_review_count_fallbacks(tmp_path, monkeypatch):
    monkeypatch.setenv("KITS_DB_PATH", str(tmp_path / "k.db"))
    w = WiroClient("")
    # 2) diğer satıcılar
    kit = {"product": {"name": "PS5 kol"}, "market": [{"origin": True, "url": "https://mediamarkt.com.tr/x"},
           {"site": "teknosa.com", "review_count": 120, "same_product": "yes"}, {"site": "akakce.com", "review_count": 80}]}
    n, src, conf, _ = await pc.resolve_review_count(w, kit, "m")
    assert n == 200 and src.startswith("diğer satıcılar") and conf == "düşük"
    # 3) arama taraması
    kit = {"product": {}, "market": [], "ranking": {"searches": [{"items": [
        {"review_count": 900, "is_reference": "yes"}, {"review_count": 30, "is_reference": "no"}]}]}}
    assert (await pc.resolve_review_count(w, kit, "m"))[:2] == (900, "pazaryeri aramasında aynı ürün")
    # 5) kategori medyanı
    kit = {"product": {}, "market": [], "ranking": {"searches": [{"items": [
        {"review_count": 10}, {"review_count": 50}, {"review_count": 400}]}]}}
    assert (await pc.resolve_review_count(w, kit, "m"))[:3] == (50, "kategori medyanı (arama sonuçları)", "çok düşük")


async def test_review_count_from_web_search(tmp_path, monkeypatch):
    monkeypatch.setenv("KITS_DB_PATH", str(tmp_path / "k.db"))
    ans = {"listings": [{"platform": "Trendyol", "review_count": 5400, "url": "https://trendyol.com/x"},
                        {"platform": "Hepsiburada", "review_count": 2100, "url": "https://hepsiburada.com/y"}]}

    def handler(req):
        return httpx.Response(200, json={"result": True, "tasklist": [{"id": "1", "status": "task_postprocess_end",
                                                                       "pexit": "0", "debugoutput": json.dumps(ans)}]})
    w = WiroClient("K", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    n, src, conf, links = await pc.resolve_review_count(w, {"product": {"name": "DualSense"}, "market": []}, "m")
    assert n == 7500 and "web araması" in src and len(links) == 2
