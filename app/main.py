from __future__ import annotations

import asyncio
import ipaddress
import logging
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from .config import get_settings
from .extract.review_urls import review_urls
from .extract.structured import extract_product, simplify_text
from .extract.wiro_extract import PageInput, extract_pages
from .fetch.chain import any_content
from .services import Services

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

templates = Jinja2Templates(directory="app/templates")


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.services = Services(get_settings())
    await app.state.services.startup()
    yield
    await app.state.services.shutdown()


app = FastAPI(title="Satış Kiti Ajanı", lifespan=lifespan)


# ---------- basit IP rate limit (salondaki herkes deneyebilir) ----------
_hits: dict[str, deque] = defaultdict(deque)


def rate_limit(request: Request) -> None:
    limit = get_settings().rate_limit_per_hour
    ip = request.headers.get("x-forwarded-for", "").split(",")[0].strip() or (
        request.client.host if request.client else "?"
    )
    now = time.time()
    q = _hits[ip]
    while q and now - q[0] > 3600:
        q.popleft()
    if len(q) >= limit:
        raise HTTPException(429, "Saatlik deneme limitine ulaştınız, biraz sonra tekrar deneyin.")
    q.append(now)


class FetchIn(BaseModel):
    url: str


def _check_url(url: str) -> str:
    url = url.strip()
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.netloc:
        raise HTTPException(400, "Geçerli bir http(s) ürün linki girin.")
    host = p.hostname or ""
    # SSRF koruması: iç ağ adreslerine istek atma
    try:
        ip = ipaddress.ip_address(host)
        internal = ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
    except ValueError:
        internal = host == "localhost" or host.endswith((".local", ".internal", ".localhost"))
    if internal:
        raise HTTPException(400, "Bu adres desteklenmiyor.")
    return url


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    return templates.TemplateResponse(request, "index.html")


@app.post("/api/fetch")
async def api_fetch(body: FetchIn, request: Request):
    """Tek bir sayfayı zincirle çeker. Şimdilik test ve demo log'u için."""
    rate_limit(request)
    url = _check_url(body.url)
    svc: Services = request.app.state.services
    res = await svc.fetch_chain.fetch(url)
    out = res.summary()
    if res.ok:
        r = res.result
        out["final_url"] = r.final_url
        out["elapsed_ms"] = r.elapsed_ms
        out["product"] = r.meta.get("product") or extract_product(r.html)
        out["text_preview"] = simplify_text(r.html, 1500)
        out["html_len"] = len(r.html)
    return out


class DiscoverIn(BaseModel):
    url: str
    fetch_offers: bool = True
    max_offers: int = 5


@app.post("/api/discover")
async def api_discover(body: DiscoverIn, request: Request):
    """Ürün linki -> Wiro web arama ile diğer satıcılar + müşteri sesi kaynakları
    -> satıcı ve yorum sayfaları fetch zinciriyle (Scrape.do önce) canlı çekilir
    -> tek Wiro çağrısıyla fiyat/stok/yorum/soru çıkarımı -> pazar kartı."""
    rate_limit(request)
    url = _check_url(body.url)
    svc: Services = request.app.state.services
    if not svc.search.enabled:
        raise HTTPException(503, "WIRO_API_KEY (ya da yedek GEMINI_API_KEY) tanımlı değil.")

    origin = await svc.fetch_chain.fetch(url)
    if not origin.ok:
        return {"ok": False, "stage": "origin", "origin": origin.summary()}
    product = origin.result.meta.get("product") or extract_product(origin.result.html)

    # Wiro eşzamanlılık limiti yüzünden sırayla (paralel çağrı 96 hatası verir)
    try:
        offers = await svc.search.find_offers(product, exclude_url=url, limit=body.max_offers)
    except Exception as e:
        offers = e
    try:
        voice = await svc.search.find_voice_sources(product)
    except Exception as e:
        voice = e
    errors = {}
    if isinstance(offers, Exception):
        errors["offers"], offers = str(offers), []
    if isinstance(voice, Exception):
        errors["voice"], voice = str(voice), []

    # 1) Diğer satıcı sayfaları + ürünün yorum sayfaları canlı çekilir (Scrape.do önce)
    sem = asyncio.Semaphore(4)

    async def grab(target: str, role: str, meta: dict | None = None):
        async with sem:
            res = await svc.fetch_chain.fetch(target, validator=any_content if role == "reviews" else None)
        return target, role, meta or {}, res

    jobs = [grab(u, "reviews") for u in review_urls(url)]
    if body.fetch_offers:
        jobs += [grab(o["url"], "offer", o) for o in offers[: body.max_offers]]
    fetched = await asyncio.gather(*jobs)

    pages = [PageInput(url, origin.result.html, origin.result.via, "origin")]
    page_meta = [{}]
    fetch_log = [{"url": url, "role": "origin", "attempts": origin.summary()["attempts"]}]
    for target, role, meta, res in fetched:
        fetch_log.append({"url": target, "role": role, "attempts": res.summary()["attempts"]})
        if res.ok:
            pages.append(PageInput(target, res.result.html, res.result.via, role))
            page_meta.append(meta)

    # 2) Tek Wiro çağrısında tüm sayfalardan fiyat/stok/yorum/soru çıkarımı
    data, extract_err = await extract_pages(svc.wiro, pages, product, model=svc.settings.wiro_model)
    if extract_err:
        errors["extract"] = extract_err

    # 3) Pazar kartı: ürün sayfaları (aynı ürün olmayanlar ayrı listelenir)
    market, rejected, reviews, questions = [], [], [], []
    for d, meta in zip(data, page_meta):
        for r in d.reviews:
            reviews.append({**r, "source_url": d.url})
        for q in d.questions:
            questions.append({**q, "source_url": d.url})
        if d.role == "reviews":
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


@app.get("/admin/health")
async def health(request: Request, refresh: bool = False):
    svc: Services = request.app.state.services
    if refresh:
        await svc.apify.refresh_limits()
    s = svc.settings
    return {
        "fetch_chain": s.fetch_chain_list,
        "scrapedo": bool(s.scrapedo_token),
        "wiro": bool(s.wiro_api_key),
        "wiro_auth": "signature" if (s.wiro_auth_mode == "signature" or (s.wiro_auth_mode == "auto" and s.wiro_api_secret)) else "key",
        "wiro_spent_usd": round(svc.wiro.total_cost, 4),
        "fal": bool(s.fal_key),
        "gemini": bool(s.gemini_api_key),
        "apify_tokens": svc.apify.health(),
    }
