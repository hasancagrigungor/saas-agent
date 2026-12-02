"""Arama & Rekabet: pazaryeri aramasında ürünün sırası, toplam sonuç, rakip markalar, resmi satıcılar,
sponsorlu ürünler + dil modeliyle (Wiro web araması) ürün karşılaştırması.

- Arama sayfaları istek anında canlı çekilir (Scrape.do; Trendyol için Playwright, çünkü Scrape.do
  Trendyol'da TR dışı sürüme düşüyor). Sayfa kartları Wiro ile yapılandırılır.
- İki sorgu: genel kategori sorgusu (ör. "termos 1 litre") ve marka+model sorgusu.
- Karşılaştırma: Wiro web araması kullanıcı yorumları ve incelemelerden güçlü/zayıf yönleri kaynaklarıyla çıkarır.
"""
from __future__ import annotations

import asyncio
import re
import statistics
import time
from urllib.parse import quote_plus, urlparse

from .extract.structured import simplify_text
from .fetch.chain import any_content
from .platform_calc import platform_of
from .search.sources import search_query
from .wiro.client import WiroClient, WiroError

SEARCH_URL = {
    "Hepsiburada": "https://www.hepsiburada.com/ara?q={q}",
    "Trendyol": "https://www.trendyol.com/sr?q={q}",
    "Amazon": "https://www.amazon.com.tr/s?k={q}",
    "n11": "https://www.n11.com/arama?q={q}",
}
MAX_ITEMS = 30

ITEMS_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["total_results", "items"],
    "properties": {
        "total_results": {"type": ["integer", "null"]},
        "items": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["rank", "title", "brand", "seller", "price", "rating", "review_count", "official_seller",
                         "sponsored", "is_reference"],
            "properties": {
                "rank": {"type": "integer"}, "title": {"type": "string"}, "brand": {"type": ["string", "null"]},
                "seller": {"type": ["string", "null"]}, "price": {"type": ["number", "null"]},
                "rating": {"type": ["number", "null"]}, "review_count": {"type": ["number", "null"]},
                "official_seller": {"type": "string", "enum": ["yes", "no", "unknown"]},
                "sponsored": {"type": "boolean"},
                "is_reference": {"type": "string", "enum": ["yes", "no", "unsure"]},
            }}},
    },
}

ITEMS_SYSTEM = f"""Pazaryeri arama sonuç sayfası metnini yapılandırıyorsun. SADECE metinde görünen bilgiyi yaz.
- total_results: "X ürün", "X sonuç" gibi toplam sonuç sayısı yazıyorsa sayı, yoksa null.
- items: sayfadaki ürün kartları sırasıyla, en fazla {MAX_ITEMS}. rank 1'den başlar (sponsorlu kartlar dahil, görünüş sırası).
- brand: kart başlığındaki marka. seller: kartta satıcı adı yazıyorsa.
- official_seller: kartta "resmi satıcı", "yetkili satıcı", "resmi mağaza", "markanın kendisi" gibi ibare varsa yes;
  başka bir satıcı açıkça yazıyorsa no; bilinmiyorsa unknown.
- sponsored: "Reklam", "Sponsorlu", "Öne çıkan" etiketi varsa true.
- is_reference: kart, verilen REFERANS ÜRÜN ile aynı model ve varyant mı? (yes/no/unsure)
Kullanıcı yorumu, kişi adı yazma. Sadece JSON."""

COMPARE_SYSTEM = """Türkiye pazarında tüketici ürünlerini karşılaştıran bağımsız bir analistsin. Web'de ara:
kullanıcı yorumları, şikâyet siteleri, forumlar, uzman incelemeleri, karşılaştırma yazıları.
Referans ürünü verilen rakiplerle karşılaştır. Uydurma bilgi yazma; görmediğin şeyi yazma.
Sadece şu JSON'u döndür:
{"comparison": [{"product": "...", "strengths": ["..."], "weaknesses": ["..."], "price_hint": "...", "best_for": "..."}],
 "reference_position": "referans ürünün rakiplere göre konumu, 2-3 cümle",
 "buyer_doubts": ["alıcıların en sık tereddütleri"],
 "sources": ["https://..."]}
İlk eleman referans ürün olsun. Kişi adı yazma."""


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").removeprefix("www.")


def queries_for(kit: dict) -> list[tuple[str, str]]:
    p = kit.get("product") or {}
    cat = (kit.get("category") or "").strip()
    branded = search_query(p, 4)
    out = []
    if cat:
        # kategori + ürün adındaki ayırt edici ölçü (1 L, 50 ml, 28 cm…) varsa
        m = re.search(r"\b(\d+(?:[.,]\d+)?\s?(?:l|lt|litre|ml|cm|mm|gb|tb|kg|g|w))\b", (p.get("name") or "").lower())
        out.append(("genel", f"{cat} {m.group(1)}".strip() if m else cat))
    if branded:
        out.append(("marka", branded))
    return out


async def _fetch(svc, platform: str, url: str):
    if platform == "Trendyol":
        try:
            r = await svc.playwright.fetch(url)
            return r.html, "playwright"
        except Exception:
            pass
    res = await svc.fetch_chain.fetch(url, validator=any_content)
    return (res.result.html, res.result.via) if res.ok else (None, None)


async def _extract(wiro: WiroClient, model: str, text: str, reference: str) -> tuple[dict | None, str | None]:
    try:
        res = await wiro.llm(model, f"REFERANS ÜRÜN: {reference}\n\nSAYFA METNİ:\n{text}", system=ITEMS_SYSTEM,
                             schema=ITEMS_SCHEMA, schema_name="search_items", thinking="low", timeout=120)
    except WiroError as e:
        return None, f"wiro:{e.reason}"
    d = res.json()
    return (d, None) if isinstance(d, dict) else (None, "wiro:unparseable_output")


def summarize(items: list[dict], our_brand: str | None) -> dict:
    """Sıra, marka dağılımı, resmi satıcılar, sponsorlu sayısı, fiyat istatistikleri."""
    items = sorted([i for i in items if isinstance(i, dict)], key=lambda i: i.get("rank") or 999)
    ref = next((i for i in items if i.get("is_reference") == "yes"), None) or \
        next((i for i in items if i.get("is_reference") == "unsure"), None)
    brands: dict[str, int] = {}
    for i in items:
        b = (i.get("brand") or "").strip()
        if b:
            brands[b] = brands.get(b, 0) + 1
    ob = (our_brand or "").strip().lower()
    brand_list = sorted(({"brand": b, "count": n, "ours": b.lower() == ob} for b, n in brands.items()),
                        key=lambda x: -x["count"])
    prices = [i["price"] for i in items if isinstance(i.get("price"), (int, float)) and i["price"] > 0]
    officials = [{"rank": i.get("rank"), "brand": i.get("brand"), "seller": i.get("seller")}
                 for i in items if i.get("official_seller") == "yes"]
    return {
        "our_rank": ref.get("rank") if ref else None, "our_match": ref.get("is_reference") if ref else None,
        "shown": len(items), "brands": brand_list,
        "competitor_brands": [b["brand"] for b in brand_list if not b["ours"]][:10],
        "official_sellers": officials, "sponsored": sum(1 for i in items if i.get("sponsored")),
        "price": {"min": min(prices), "median": statistics.median(prices), "max": max(prices)} if prices else None,
        "our_brand_share": round(brands.get(next((b for b in brands if b.lower() == ob), ""), 0) / len(items) * 100) if items and ob else None,
    }


async def compare(wiro: WiroClient, kit: dict, top_brands: list[str], model: str) -> tuple[dict | None, str | None]:
    p = kit.get("product") or {}
    rivals = [c.get("name") for c in kit.get("competitors") or [] if c.get("name")][:4]
    prompt = (f"Referans ürün: {p.get('name')} ({p.get('brand') or ''})\nKategori: {kit.get('category') or ''}\n"
              f"Rakip ürünler: {', '.join(rivals) or '-'}\nAramada öne çıkan rakip markalar: {', '.join(top_brands[:6]) or '-'}")
    try:
        res = await wiro.llm(model, prompt, system=COMPARE_SYSTEM, web_search=True, thinking="low", timeout=150)
    except WiroError as e:
        return None, f"wiro:{e.reason}"
    d = res.json()
    if not isinstance(d, dict) or not d.get("comparison"):
        return None, "wiro:unparseable_output"
    d["sources"] = [u for u in (d.get("sources") or []) if isinstance(u, str) and u.startswith("http")][:12]
    return d, None


async def build(svc, kit: dict, model: str) -> dict:
    origin_url = next((m.get("url") for m in kit.get("market") or [] if m.get("origin")), None) or kit.get("url") or ""
    platform = platform_of(origin_url) or "Hepsiburada"
    platforms = [platform] + (["Hepsiburada"] if platform != "Hepsiburada" else [])
    p = kit.get("product") or {}
    reference = f"{p.get('name')} (marka: {p.get('brand') or '?'})"
    jobs = [(pl, kind, q) for pl in platforms for kind, q in queries_for(kit)]

    async def one(pl, kind, q):
        url = SEARCH_URL[pl].format(q=quote_plus(q))
        html, via = await _fetch(svc, pl, url)
        if not html:
            return {"platform": pl, "kind": kind, "query": q, "url": url, "error": "sayfa alınamadı"}
        data, err = await _extract(svc.wiro, model, simplify_text(html, 30000), reference)
        if err:
            return {"platform": pl, "kind": kind, "query": q, "url": url, "via": via, "error": err}
        items = (data.get("items") or [])[:MAX_ITEMS]
        return {"platform": pl, "kind": kind, "query": q, "url": url, "via": via,
                "total_results": data.get("total_results"), "items": items, **summarize(items, p.get("brand"))}

    results = await asyncio.gather(*(one(*j) for j in jobs))
    top_brands = []
    for r in results:
        for b in r.get("competitor_brands") or []:
            if b not in top_brands:
                top_brands.append(b)
    comparison, cerr = await compare(svc.wiro, kit, top_brands, model)
    return {"platform": platform, "searches": results, "comparison": comparison,
            "errors": {"compare": cerr} if cerr else {}, "computed_at": time.time()}
