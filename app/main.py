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
from .extract.structured import extract_product, simplify_text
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
    """Ürün sayfası -> Gemini web arama ile diğer satıcılar + müşteri sesi kaynakları
    -> diğer satıcı sayfaları fetch zinciriyle (Scrape.do önce) canlı çekilir."""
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

    market = [{
        "site": urlparse(url).hostname, "url": url, "via": origin.result.via, "origin": True,
        "price": product.get("price"), "currency": product.get("currency"),
        "in_stock": product.get("in_stock"), "rating": product.get("rating"),
    }]
    if body.fetch_offers and offers:
        sem = asyncio.Semaphore(4)

        async def grab(o: dict) -> dict:
            async with sem:
                res = await svc.fetch_chain.fetch(o["url"])
            row = {**o, "via": None, "price": None, "in_stock": None, "attempts": res.summary()["attempts"]}
            if res.ok:
                p = res.result.meta.get("product") or {}
                row.update(via=res.result.via, price=p.get("price"), currency=p.get("currency"),
                           in_stock=p.get("in_stock"), rating=p.get("rating"), name=p.get("name"))
            return row

        market += await asyncio.gather(*(grab(o) for o in offers[: body.max_offers]))

    prices = [m["price"] for m in market if m.get("price")]
    position = None
    if prices and product.get("price"):
        lo, hi = min(prices), max(prices)
        position = {"low": lo, "high": hi, "this": product["price"],
                    "pct": round((product["price"] - lo) / (hi - lo) * 100) if hi > lo else 50}

    return {
        "ok": True,
        "product": product,
        "market": market,
        "price_position": position,
        "voice_sources": voice,
        "errors": errors,
        "origin_attempts": origin.summary()["attempts"],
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
