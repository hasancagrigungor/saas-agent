from __future__ import annotations

import ipaddress
import logging
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from .config import get_settings
from . import keystore, pipeline
from .jobs import JobStore
from .extract.structured import extract_product, simplify_text
from .services import Services

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

templates = Jinja2Templates(directory="app/templates")


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.services = Services(get_settings())
    app.state.jobs = JobStore()
    await app.state.services.startup()
    yield
    await app.state.jobs.shutdown()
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
    max_offers: int = Field(5, ge=0, le=8)


def _ready(svc: Services) -> None:
    if not svc.search.enabled:
        raise HTTPException(503, "WIRO_API_KEY (ya da yedek GEMINI_API_KEY) tanımlı değil.")


@app.post("/api/discover")
async def api_discover(body: DiscoverIn, request: Request):
    """Pazar kartı + ham müşteri sesi (analiz yok)."""
    rate_limit(request)
    url = _check_url(body.url)
    svc: Services = request.app.state.services
    _ready(svc)
    return await pipeline.discover(svc, url, fetch_offers=body.fetch_offers, max_offers=body.max_offers)


@app.post("/api/kit")
async def api_kit(body: DiscoverIn, request: Request):
    """Satış Kiti metin içeriği: pazar kartı + müşteri sesi analizi + ürün sayfası metni + medya prompt'ları."""
    rate_limit(request)
    url = _check_url(body.url)
    svc: Services = request.app.state.services
    _ready(svc)
    return await pipeline.build_kit(svc, url, fetch_offers=body.fetch_offers, max_offers=body.max_offers)


class JobIn(BaseModel):
    url: str


async def _run_kit(svc, url, emit, on_text_ready):
    return await pipeline.build_kit(svc, url, emit=emit, with_media=True, on_text_ready=on_text_ready)


@app.post("/api/jobs")
async def create_job(body: JobIn, request: Request):
    """Satış Kiti işini başlatır (metin + görsel + video). Sonuç /kit/{id} ve /api/jobs/{id}."""
    rate_limit(request)
    url = _check_url(body.url)
    svc: Services = request.app.state.services
    _ready(svc)
    job = request.app.state.jobs.start(svc, url, _run_kit)
    return {"id": job.id, "status_url": f"/api/jobs/{job.id}", "kit_url": f"/kit/{job.id}"}


@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str, request: Request, since: int = 0):
    job = request.app.state.jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Kit bulunamadı.")
    return job.public(since)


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
        "fal_models": [s.fal_image_model, s.fal_video_model],
        "gemini": bool(s.gemini_api_key),
        "apify_tokens": svc.apify.health(),
        "keystore": keystore.masked(),
    }
