"""Satış Kiti akışı: link -> keşif -> canlı çekim -> çıkarım -> analiz ve metin.

Her adım `emit(stage, detail)` ile ilerleme bildirir (demo ekranındaki canlı log).
Wiro aramaları paralel (WiroClient kendi eşzamanlılık sınırını uygular), sayfa çekimleri paralel.

Kaynaklar:
- origin: verilen ürün linki
- reviews: pazaryerinin yorum/soru sayfaları (linkten türetilir)
- market_search: Akakçe arama sayfası (aynı ürünün satıcı fiyatları, deterministik)
- offer: Wiro web aramasının bulduğu diğer satıcı ürün sayfaları
- voice: Şikayetvar marka sayfası + Ekşi Sözlük (deterministik) + Wiro'nun bulduğu şikâyet sayfaları
- competitor: Wiro/OpenAI'nin bulduğu rakip ürünlerin Akakçe arama sayfaları
"""
from __future__ import annotations

import asyncio
import time
from typing import Awaitable, Callable
from urllib.parse import quote_plus, urlparse

from .analyze.sales_kit import analyze
from .extract.review_urls import review_urls
from .extract.structured import extract_product, simplify_text
from .platform_calc import compute as platform_compute
from .platform_calc import platform_of, sales_signals
from .search_rank import SEARCH_URL as MP_SEARCH_URL
from .extract.wiro_extract import PageInput, extract_pages
from .fetch.chain import any_content
from .media.generate import generate_media
from .search.competitors import find_competitors
from .search.sources import akakce_product_links, akakce_search, eksi_topic_links, search_query, voice_pages

Emit = Callable[[str, dict], Awaitable[None] | None]


async def _emit(emit: Emit | None, stage: str, **detail) -> None:
    if emit is None:
        return
    r = emit(stage, {"t": round(time.time(), 2), **detail})
    if asyncio.iscoroutine(r):
        await r


async def _safe(coro, errors: dict, key: str, default):
    try:
        return await coro
    except Exception as e:
        errors[key] = str(e)
        return default


def flag_outliers(market: list[dict], fallback_price: float | None = None) -> list[dict]:
    """Uç fiyatlar (set/paket ilanı, hatalı okuma) aralığı bozmasın.

    Referans: ürün sayfasının kendi fiyatı; yoksa gerçek medyan. Referansın 0.5x-2x dışı uç değerdir.
    Ürün sayfasının kendisi asla uç değer sayılmaz.
    """
    origin = next((m["price"] for m in market if m.get("origin") and m.get("price")), None)
    ref = origin or fallback_price
    if not ref:
        ps = sorted(m["price"] for m in market if m.get("price"))
        if len(ps) >= 3:
            n = len(ps)
            ref = ps[n // 2] if n % 2 else (ps[n // 2 - 1] + ps[n // 2]) / 2
    for m in market:
        m["outlier"] = bool(ref and m.get("price") and not m.get("origin")
                            and not (0.5 * ref <= m["price"] <= 2 * ref))
    return market


def summarize_market(market: list[dict], this_price: float | None) -> dict | None:
    """Pazar özeti: teklif/site sayısı, en ucuz, medyan, bu sayfanın en ucuza farkı, kaynak türleri."""
    priced = sorted((m for m in market if m.get("price") and not m.get("outlier")), key=lambda m: m["price"])
    if not priced:
        return None
    cheapest, n = priced[0], len(priced)
    median = priced[n // 2]["price"] if n % 2 else (priced[n // 2 - 1]["price"] + priced[n // 2]["price"]) / 2
    return {
        "offers": n, "sites": len({m["site"] for m in priced}),
        "cheapest": {k: cheapest.get(k) for k in ("site", "seller", "price", "url")},
        "median": round(median, 2),
        "this_vs_cheapest_pct": round((this_price - cheapest["price"]) / cheapest["price"] * 100, 1) if this_price else None,
        "by_kind": {k: sum(1 for m in priced if m.get("source_kind") == k) for k in ("origin", "marketplace", "comparison", "store")},
    }


def refresh_market_view(k: dict) -> dict:
    """Eski kitler için: uç değerleri, fiyat aralığını ve özeti güncel kurallarla yeniden hesapla (kopya döner)."""
    k = dict(k)
    market = flag_outliers([dict(m) for m in k.get("market") or []], (k.get("product") or {}).get("price"))
    origin = next((m for m in market if m.get("origin")), None)
    this_price = (origin or {}).get("price") or (k.get("product") or {}).get("price")
    prices = [m["price"] for m in market if m.get("price") and not m.get("outlier")]
    if prices and this_price:
        lo, hi = min(prices), max(prices)
        k["price_position"] = {"low": lo, "high": hi, "this": this_price, "sites": len(prices),
                               "pct": round((this_price - lo) / (hi - lo) * 100) if hi > lo else 50}
    k["market"] = market
    k["market_summary"] = k.get("market_summary") or summarize_market(market, this_price)
    return k


def offers_match_price(offers: list[dict], ref_price: float | None) -> bool:
    """Akakçe ürün sayfasının tekliflerinin medyanı ürünün fiyatına yakın mı (0.6x-1.6x)?
    Değilse sayfa yanlış varyanttır (ör. aynı adlı pahalı özel seri)."""
    prices = sorted(o["price"] for o in offers if o.get("price"))
    if not prices or not ref_price:
        return True
    med = prices[len(prices) // 2]
    return 0.6 <= med / ref_price <= 1.6


def dedupe_market(market: list[dict]) -> list[dict]:
    """Aynı site + satıcı + fiyat bir kez; bu sayfa en üstte, kalanlar fiyata göre."""
    seen, out = set(), []
    for m in market:
        key = (m.get("site"), (m.get("seller") or "").strip().lower(), m.get("price"))
        if key in seen and not m.get("origin"):
            continue
        seen.add(key)
        out.append(m)
    return sorted(out, key=lambda m: (not m.get("origin"), m.get("price") is None, m.get("price") or 0))


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").removeprefix("www.")


async def discover(svc, url: str, fetch_offers: bool = True, max_offers: int = 4,
                   max_voice_pages: int = 4, with_competitors: bool = True, emit: Emit | None = None,
                   on_product: Callable[[dict, str], None] | None = None) -> dict:
    await _emit(emit, "origin_fetch", url=url)
    origin = await svc.fetch_chain.fetch(url)
    await _emit(emit, "origin_done", ok=origin.ok, via=origin.result.via if origin.ok else None)
    if not origin.ok:
        return {"ok": False, "stage": "origin", "origin": origin.summary()}
    product = origin.result.meta.get("product") or extract_product(origin.result.html)
    signals = sales_signals(simplify_text(origin.result.html, 60000))  # "son 3 günde 500+ kişi aldı" vb.
    if on_product:
        on_product(product, url)  # medya (fal) burada başlar, analizi beklemez
    query = search_query(product)

    # 1) Wiro aramaları paralel: diğer satıcılar, müşteri sesi, rakipler
    errors: dict = {}
    await _emit(emit, "search", product=product.get("name"), query=query)
    offers, voice_found, comp = await asyncio.gather(
        _safe(svc.search.find_offers(product, exclude_url=url, limit=max_offers), errors, "offers", []),
        _safe(svc.search.find_voice_sources(product), errors, "voice", []),
        _safe(find_competitors(svc.wiro, product, product.get("price"), model=svc.settings.wiro_competitor_model),
              errors, "competitors", (None, "error")) if with_competitors else asyncio.sleep(0, (None, None)),
    )
    comp_data, comp_err = comp
    if comp_err and with_competitors:
        errors["competitors"] = comp_err
    competitors = (comp_data or {}).get("competitors", [])
    await _emit(emit, "search_done", offers=len(offers), voice=len(voice_found), competitors=len(competitors))

    # Müşteri sesi: önce deterministik sayfalar (Şikayetvar, Ekşi), sonra Wiro'nun bulduğu
    voice, seen = [], set()
    for v in voice_pages(product) + voice_found:
        if v["url"] not in seen and not v["url"].startswith("https://www.youtube.com"):
            seen.add(v["url"])
            voice.append(v)

    # 2) Sayfalar canlı çekilir (Scrape.do önce)
    sem = asyncio.Semaphore(6)

    async def grab(target: str, role: str, meta: dict | None = None):
        async with sem:
            res = await svc.fetch_chain.fetch(target, validator=None if role == "offer" else any_content)
        await _emit(emit, "page_fetched", url=target, role=role, ok=res.ok,
                    via=res.result.via if res.ok else None)
        return target, role, meta or {}, res

    async def akakce_chain():
        """Akakçe arama -> en benzer ürün sayfası (tüm satıcıların fiyatları orada)."""
        target = product.get("name") or query
        first = await grab(akakce_search(query), "market_search", {"target": target})
        out = [first]
        res = first[3]
        if res.ok:
            for link in akakce_product_links(res.result.html, query, product.get("brand"), limit=2,
                                             ref_price=product.get("price")):
                out.append(await grab(link, "market_offers", {"target": target}))
        return out

    jobs = [grab(u, "reviews") for u in review_urls(url)]
    if query:
        jobs.append(akakce_chain())
        # pazaryeri aramaları: aynı ürünü satan ilanların satıcı ve fiyatları
        for pl in ("Trendyol", "Hepsiburada", "Amazon"):
            jobs.append(grab(MP_SEARCH_URL[pl].format(q=quote_plus(query)), "mp_search",
                             {"target": product.get("name") or query, "platform": pl}))
    if fetch_offers:
        known_hosts = {_host(url), "akakce.com"}
        for o in offers:
            if _host(o["url"]) in known_hosts and o.get("match") != "exact":
                continue
            jobs.append(grab(o["url"], "offer", o))
    async def eksi_chain(v: dict):
        """Ekşi arama sayfası -> en çok entry'li ilgili 2 başlığın en beğenilen entry'leri."""
        first = await grab(v["url"], "voice", v)
        out = [first]
        if first[3].ok:
            for link in eksi_topic_links(first[3].result.html, query or product.get("name") or "", limit=2):
                out.append(await grab(link, "voice", {**v, "url": link, "kind": "forum"}))
        return out

    for v in voice[:max_voice_pages]:
        jobs.append(eksi_chain(v) if v.get("site") == "eksisozluk.com" else grab(v["url"], "voice", v))
    jobs += [grab(c["search_url"], "competitor", {**c, "target": c["name"]}) for c in competitors]
    fetched = []
    for r in await asyncio.gather(*jobs):
        fetched.extend(r if isinstance(r, list) else [r])

    pages = [PageInput(url, origin.result.html, origin.result.via, "origin")]
    page_meta: list[dict] = [{}]
    fetch_log = [{"url": url, "role": "origin", "attempts": origin.summary()["attempts"]}]
    for target, role, meta, res in fetched:
        fetch_log.append({"url": target, "role": role, "attempts": res.summary()["attempts"]})
        if res.ok:
            pages.append(PageInput(target, res.result.html, res.result.via, role, target=meta.get("target", "")))
            page_meta.append(meta)

    # 3) Tek Wiro çağrısında tüm sayfalardan çıkarım
    await _emit(emit, "extract", pages=len(pages))
    data, extract_err = await extract_pages(svc.wiro, pages, product, model=svc.settings.wiro_model)
    if extract_err:
        errors["extract"] = extract_err

    # 4) Pazar kartı, rakipler, müşteri sesi
    market, rejected, reviews, questions, comp_rows = [], [], [], [], []
    seen_rows = set()
    for d, meta in zip(data, page_meta):
        for r in d.reviews:
            reviews.append({**r, "source_url": d.url, "source_role": d.role})
        for q in d.questions:
            questions.append({**q, "source_url": d.url})
        if d.role in ("reviews", "voice"):
            continue
        if d.role == "market_offers":
            # Akakçe ürün sayfası: her satıcı teklifi ayrı satır (en ucuz 15)
            offers_ = sorted((l for l in d.listings if l.get("price")), key=lambda l: l["price"])[:15]
            ref = product.get("price")
            if offers_ and ref:
                med = offers_[len(offers_) // 2]["price"]
                if not offers_match_price(offers_, ref):
                    # yanlış varyant (ör. aynı adlı pahalı özel seri): tekliflerini pazar kartına katma
                    rejected.append({"site": "akakce.com", "url": d.url, "name": d.product_name, "price": med,
                                     "same_product": "no", "source_kind": "comparison",
                                     "reason": f"Akakçe sayfasının medyan fiyatı ({med:.0f} TL) bu ürünün fiyatından çok farklı"})
                    continue
            if offers_ and d.same_product != "no":
                for l in offers_:
                    market.append({
                        "site": "akakce.com", "url": l.get("url") or d.url, "origin": False, "via": d.via,
                        "name": d.product_name, "price": l["price"], "currency": "TRY", "in_stock": None,
                        "seller": l.get("seller") or l.get("title"), "price_source": "akakce_offer",
                        "source_kind": "comparison", "extracted_by": d.extracted_by,
                        "same_product": d.same_product, "found_by": "direct", "source_page": d.url,
                    })
            continue
        if d.role == "mp_search":
            # pazaryeri araması: aynı ürünün ilanları (en fazla 6 / platform)
            hits = [l for l in d.listings if l.get("matches_target") == "yes" and l.get("price")][:6]
            for l in hits:
                market.append({
                    "site": _host(d.url), "url": l.get("url") or d.url, "origin": False, "via": d.via,
                    "name": l.get("title"), "price": l["price"], "currency": "TRY", "in_stock": None,
                    "seller": l.get("seller"), "price_source": f"{meta.get('platform')} araması",
                    "source_kind": "marketplace", "extracted_by": d.extracted_by, "same_product": "yes",
                    "found_by": "direct", "source_page": d.url,
                })
            continue
        if d.role == "market_search":
            if any(p.role == "market_offers" for p in pages):
                continue  # ürün sayfası geldiyse arama kartı tekrar sayılmasın
            for l in d.listings:
                if l.get("matches_target") == "yes" and l.get("price"):
                    market.append({
                        "site": "akakce.com", "url": l.get("url") or d.url, "origin": False, "via": d.via,
                        "name": l.get("title"), "price": l["price"], "currency": "TRY", "in_stock": None,
                        "seller": f"{int(l['seller_count'])} satıcı" if l.get("seller_count") else None,
                        "seller_count": l.get("seller_count"), "price_source": "akakce_listing", "source_kind": "comparison",
                        "extracted_by": d.extracted_by, "same_product": "yes", "found_by": "direct",
                        "source_page": d.url,
                    })
                    break
            continue
        if d.role == "competitor":
            hits = [l for l in d.listings if l.get("matches_target") in ("yes", "unsure") and l.get("price")]
            best = min(hits, key=lambda l: l["price"]) if hits else None
            comp_rows.append({
                **{k: meta.get(k) for k in ("name", "brand", "why_compared", "advantage", "disadvantage")},
                "price": best["price"] if best else None, "seller_count": best.get("seller_count") if best else None,
                "listing_title": best.get("title") if best else None,
                "url": (best.get("url") if best else None) or d.url, "source_page": d.url,
                "match": best.get("matches_target") if best else None,
            })
            continue
        row = {
            "site": _host(d.url), "url": d.url, "origin": d.role == "origin", "via": d.via,
            "name": d.product_name, "price": d.price, "old_price": d.old_price, "currency": d.currency,
            "in_stock": d.in_stock, "seller": d.seller, "shipping": d.shipping, "rating": d.rating,
            "review_count": d.review_count, "price_source": d.price_source, "price_conflict": d.price_conflict,
            "extracted_by": d.extracted_by, "match": meta.get("match"), "found_by": meta.get("found_by"),
            "same_product": d.same_product,
            "source_kind": "origin" if d.role == "origin" else ("marketplace" if platform_of(d.url) else "store"),
        }
        if d.role != "origin" and (not d.is_product_page or d.same_product == "no"):
            rejected.append(row)
            continue
        key = (row["site"], (row["seller"] or "").lower(), row["price"])
        if key in seen_rows:  # aynı satıcının aynı fiyatlı ikinci ilanı
            continue
        seen_rows.add(key)
        market.append(row)
    # Rakipler gelmeyen sayfalar için de listede kalsın (fiyatsız)
    got = {c["name"] for c in comp_rows}
    for c in competitors:
        if c["name"] not in got:
            comp_rows.append({k: c.get(k) for k in ("name", "brand", "why_compared", "advantage", "disadvantage")}
                             | {"price": None, "url": c["search_url"], "source_page": c["search_url"], "match": None})

    origin_row = next((m for m in market if m["origin"]), None)
    this_price = origin_row["price"] if origin_row else product.get("price")
    market = flag_outliers(dedupe_market(market), product.get("price"))
    prices = [m["price"] for m in market if m.get("price") and not m["outlier"]]
    position = None
    if prices and this_price:
        lo, hi = min(prices), max(prices)
        position = {"low": lo, "high": hi, "this": this_price, "sites": len(prices),
                    "pct": round((this_price - lo) / (hi - lo) * 100) if hi > lo else 50}
    market_summary = summarize_market(market, this_price)
    await _emit(emit, "market_ready", sites=len(market), competitors=len(comp_rows),
                reviews=len(reviews), questions=len(questions))

    return {
        "ok": True,
        "product": product,
        "query": query,
        "url": url,
        "sales_signals": signals,
        "market": market,
        "rejected_offers": rejected,
        "price_position": position,
        "market_summary": market_summary,
        "competitors": comp_rows,
        "category": (comp_data or {}).get("category"),
        "use_case": (comp_data or {}).get("use_case"),
        "reviews": reviews,
        "questions": questions,
        "voice_sources": voice,
        "errors": errors,
        "fetch_log": fetch_log,
        "wiro_spent_usd": round(svc.wiro.total_cost, 4),
    }


async def _platform_safe(svc, d: dict) -> dict:
    try:
        return await platform_compute(svc.wiro, d, model=svc.settings.wiro_model)
    except Exception as e:  # komisyon/ciro hesabı kiti düşürmesin
        return {"error": f"{type(e).__name__}: {e}", "rows": [], "sales": {}}


async def build_kit(svc, url: str, emit: Emit | None = None, with_media: bool = False,
                    on_text_ready: Callable[[dict], Awaitable[None] | None] | None = None, **kw) -> dict:
    """Keşif + analiz ve metin (+ istenirse fal görsel/video, paralel başlar)."""
    media_task: asyncio.Task | None = None

    def start_media(product: dict, page_url: str):
        nonlocal media_task
        if with_media:
            media_task = asyncio.create_task(generate_media(svc.fal, svc.wiro, product, page_url, svc.settings, emit))

    d = await discover(svc, url, emit=emit, on_product=start_media, **kw)
    if not d.get("ok"):
        if media_task:
            media_task.cancel()
        return d
    await _emit(emit, "analyze", reviews=len(d["reviews"]), questions=len(d["questions"]))
    # Analiz ve platform/komisyon hesabı paralel (ikisi de Wiro; eşzamanlılık sınırı içinde)
    (insights, err), platform = await asyncio.gather(
        analyze(svc.wiro, d["product"], d["market"], d["price_position"], d["reviews"], d["questions"],
                d["voice_sources"], model=svc.settings.wiro_analysis_model, competitors=d["competitors"]),
        _platform_safe(svc, d),
    )
    d["platform"] = platform
    if err:
        d["errors"]["analyze"] = err
    d["insights"] = insights
    d["wiro_spent_usd"] = round(svc.wiro.total_cost, 4)
    await _emit(emit, "kit_ready", ok=insights is not None)
    if on_text_ready:
        r = on_text_ready(d)
        if asyncio.iscoroutine(r):
            await r
    if media_task:
        await _emit(emit, "media_wait")
        try:
            d["media"] = await media_task
        except Exception as e:  # medya hatası metin kitini düşürmesin
            d["media"] = {"errors": {"media": f"{type(e).__name__}: {e}"}}
        d["wiro_spent_usd"] = round(svc.wiro.total_cost, 4)
    return d
