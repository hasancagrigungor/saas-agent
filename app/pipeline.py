"""Satış Kiti akışı: link -> keşif -> canlı çekim -> çıkarım -> analiz ve metin.

Her adım `emit(stage, detail)` ile ilerleme bildirir (demo ekranındaki canlı log).
Wiro çağrıları sırayla yapılır (eşzamanlılık limiti); sayfa çekimleri paraleldir.
"""
from __future__ import annotations

import asyncio
import time
from typing import Awaitable, Callable
from urllib.parse import urlparse

from .analyze.sales_kit import analyze
from .extract.review_urls import review_urls
from .extract.structured import extract_product
from .extract.wiro_extract import PageInput, extract_pages
from .fetch.chain import any_content

Emit = Callable[[str, dict], Awaitable[None] | None]


async def _emit(emit: Emit | None, stage: str, **detail) -> None:
    if emit is None:
        return
    r = emit(stage, {"t": round(time.time(), 2), **detail})
    if asyncio.iscoroutine(r):
        await r


async def discover(svc, url: str, fetch_offers: bool = True, max_offers: int = 5,
                   max_voice_pages: int = 3, emit: Emit | None = None) -> dict:
    await _emit(emit, "origin_fetch", url=url)
    origin = await svc.fetch_chain.fetch(url)
    await _emit(emit, "origin_done", ok=origin.ok, attempts=origin.summary()["attempts"])
    if not origin.ok:
        return {"ok": False, "stage": "origin", "origin": origin.summary()}
    product = origin.result.meta.get("product") or extract_product(origin.result.html)

    # Wiro eşzamanlılık limiti yüzünden sırayla (paralel çağrı 96 hatası verir)
    errors: dict = {}
    offers, voice = [], []
    await _emit(emit, "search_offers", product=product.get("name"))
    try:
        offers = await svc.search.find_offers(product, exclude_url=url, limit=max_offers)
    except Exception as e:
        errors["offers"] = str(e)
    await _emit(emit, "search_voice", offers_found=len(offers))
    try:
        voice = await svc.search.find_voice_sources(product)
    except Exception as e:
        errors["voice"] = str(e)
    await _emit(emit, "search_done", voice_found=len(voice))

    # 1) Satıcı, yorum ve müşteri sesi sayfaları canlı çekilir (Scrape.do önce)
    sem = asyncio.Semaphore(4)

    async def grab(target: str, role: str, meta: dict | None = None):
        async with sem:
            res = await svc.fetch_chain.fetch(target, validator=None if role == "offer" else any_content)
        await _emit(emit, "page_fetched", url=target, role=role, ok=res.ok,
                    via=res.result.via if res.ok else None)
        return target, role, meta or {}, res

    jobs = [grab(u, "reviews") for u in review_urls(url)]
    if fetch_offers:
        jobs += [grab(o["url"], "offer", o) for o in offers[:max_offers]]
    jobs += [grab(v["url"], "voice", v) for v in voice[:max_voice_pages]
             if not v["url"].startswith("https://www.youtube.com")]
    fetched = await asyncio.gather(*jobs)

    pages = [PageInput(url, origin.result.html, origin.result.via, "origin")]
    page_meta: list[dict] = [{}]
    fetch_log = [{"url": url, "role": "origin", "attempts": origin.summary()["attempts"]}]
    for target, role, meta, res in fetched:
        fetch_log.append({"url": target, "role": role, "attempts": res.summary()["attempts"]})
        if res.ok:
            pages.append(PageInput(target, res.result.html, res.result.via, role))
            page_meta.append(meta)

    # 2) Tek Wiro çağrısında tüm sayfalardan fiyat/stok/yorum/soru çıkarımı
    await _emit(emit, "extract", pages=len(pages))
    data, extract_err = await extract_pages(svc.wiro, pages, product, model=svc.settings.wiro_model)
    if extract_err:
        errors["extract"] = extract_err

    # 3) Pazar kartı: ürün sayfaları (aynı ürün olmayanlar ayrı listelenir)
    market, rejected, reviews, questions = [], [], [], []
    for d, meta in zip(data, page_meta):
        for r in d.reviews:
            reviews.append({**r, "source_url": d.url, "source_role": d.role})
        for q in d.questions:
            questions.append({**q, "source_url": d.url})
        if d.role in ("reviews", "voice"):
            continue
        row = {
            "site": urlparse(d.url).hostname, "url": d.url, "origin": d.role == "origin", "via": d.via,
            "name": d.product_name, "price": d.price, "old_price": d.old_price, "currency": d.currency,
            "in_stock": d.in_stock, "seller": d.seller, "shipping": d.shipping, "rating": d.rating,
            "review_count": d.review_count, "price_source": d.price_source, "price_conflict": d.price_conflict,
            "extracted_by": d.extracted_by, "match": meta.get("match"), "found_by": meta.get("found_by"),
            "same_product": d.same_product,
        }
        if d.role != "origin" and (not d.is_product_page or d.same_product == "no"):
            rejected.append(row)
        else:
            market.append(row)

    origin_row = market[0] if market and market[0]["origin"] else None
    this_price = origin_row["price"] if origin_row else product.get("price")
    prices = [m["price"] for m in market if m.get("price")]
    position = None
    if prices and this_price:
        lo, hi = min(prices), max(prices)
        position = {"low": lo, "high": hi, "this": this_price, "sites": len(prices),
                    "pct": round((this_price - lo) / (hi - lo) * 100) if hi > lo else 50}
    await _emit(emit, "market_ready", sites=len(market), reviews=len(reviews), questions=len(questions))

    return {
        "ok": True,
        "product": product,
        "market": market,
        "rejected_offers": rejected,
        "price_position": position,
        "reviews": reviews,
        "questions": questions,
        "voice_sources": voice,
        "errors": errors,
        "fetch_log": fetch_log,
        "wiro_spent_usd": round(svc.wiro.total_cost, 4),
    }


async def build_kit(svc, url: str, emit: Emit | None = None, **kw) -> dict:
    """Keşif + analiz ve metin: Satış Kiti'nin tüm metin içeriği."""
    d = await discover(svc, url, emit=emit, **kw)
    if not d.get("ok"):
        return d
    await _emit(emit, "analyze", reviews=len(d["reviews"]), questions=len(d["questions"]))
    insights, err = await analyze(
        svc.wiro, d["product"], d["market"], d["price_position"], d["reviews"], d["questions"],
        d["voice_sources"], model=svc.settings.wiro_analysis_model,
    )
    if err:
        d["errors"]["analyze"] = err
    d["insights"] = insights
    d["wiro_spent_usd"] = round(svc.wiro.total_cost, 4)
    await _emit(emit, "kit_ready", ok=insights is not None)
    return d
