"""Herkese açık REST API (v1). Belgeler: /docs · OpenAPI: /openapi.json

Kimlik doğrulama: `Authorization: Bearer sk_live_...` ya da `X-API-Key: sk_live_...`.
Anahtar yoksa DEMO modu: ücretli servis çağrılmaz, örnek bir kit döner
(DEMO_LIVE=true ise anahtarsız istekler IP limitiyle gerçek kit üretir).
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from . import apikeys
from .config import get_settings
from .jobs import Job
# main en sonda bu modülü içe aktarır; bu adlar o noktada tanımlıdır
from .main import _check_url, _hits, _ready, _run_kit, rate_limit

DEMO_ID = "demo"
SAMPLE = Path(__file__).parent / "demo" / "sample_kit.json"

router = APIRouter(prefix="/v1", tags=["Satış Kiti API v1"])


def demo_job() -> Job:
    result = json.loads(SAMPLE.read_text(encoding="utf-8"))
    job = Job(id=DEMO_ID, url=(result.get("market") or [{}])[0].get("url", ""), status="done", result=result)
    job.events = [{"stage": "demo", "note": "Örnek kit: gerçek bir çalıştırmanın kayıtlı sonucu."}]
    return job


def get_client(request: Request) -> apikeys.Client | None:
    auth = request.headers.get("authorization", "")
    key = auth[7:].strip() if auth.lower().startswith("bearer ") else request.headers.get("x-api-key", "").strip()
    if not key:
        return None
    client = apikeys.verify(key)
    if not client:
        raise HTTPException(401, "Geçersiz ya da iptal edilmiş API anahtarı.")
    return client


def _client_limit(client: apikeys.Client) -> None:
    q, now = _hits[f"client:{client.id}"], time.time()
    while q and now - q[0] > 3600:
        q.popleft()
    if len(q) >= client.rate_per_hour:
        raise HTTPException(429, f"Saatlik limit ({client.rate_per_hour} kit) doldu.")
    q.append(now)


def _mode(client) -> str:
    if client:
        return "live"
    return "demo_live" if get_settings().demo_live else "demo"


def _out(job: Job, mode: str, since: int = 0) -> dict:
    return {**job.public(since), "mode": mode, "kit_url": f"/kit/{job.id}", "pdf_url": f"/kit/{job.id}/pdf"}


class KitIn(BaseModel):
    url: str = Field(..., description="Ürün sayfası linki (Hepsiburada, Trendyol, Amazon TR …)")
    media: bool = Field(True, description="Kullanım sahnesi görseli ve 5 sn video da üretilsin")


@router.get("", summary="API bilgisi ve mevcut mod")
async def info(client=Depends(get_client)):
    return {
        "name": "Satış Kiti API", "version": "1", "mode": _mode(client),
        "client": {"id": client.id, "name": client.name, "rate_per_hour": client.rate_per_hour} if client else None,
        "endpoints": {"create": "POST /v1/kits", "get": "GET /v1/kits/{id}", "list": "GET /v1/kits",
                      "pdf": "GET /v1/kits/{id}/pdf", "demo": "GET /v1/demo", "mcp": "POST /mcp"},
        "docs": "/docs",
    }


@router.get("/demo", summary="Örnek kit (anahtar gerekmez, maliyetsiz)")
async def demo(request: Request):
    return _out(request.app.state.jobs.get(DEMO_ID) or demo_job(), "demo")


@router.post("/kits", summary="Satış Kiti üretimini başlat", status_code=202)
async def create_kit(body: KitIn, request: Request, client=Depends(get_client)):
    mode = _mode(client)
    if mode == "demo":
        _check_url(body.url)
        out = _out(request.app.state.jobs.get(DEMO_ID), mode)
        out["notice"] = "Demo modu: linkiniz işlenmedi, örnek kit döndü. Kendi ürününüz için API anahtarı gerekir."
        return out
    if client:
        _client_limit(client)
    else:
        rate_limit(request)
    url = _check_url(body.url)
    svc = request.app.state.services
    _ready(svc)

    async def runner(svc, url, emit, on_text_ready):
        if body.media:
            return await _run_kit(svc, url, emit, on_text_ready)
        from . import pipeline
        return await pipeline.build_kit(svc, url, emit=emit, with_media=False, on_text_ready=on_text_ready)

    job = request.app.state.jobs.start(svc, url, runner)
    if client:
        apikeys.add_kit(client.id, job.id)
    return _out(job, mode)


@router.get("/kits", summary="Bu anahtarla oluşturulan kitler")
async def list_kits(request: Request, limit: int = 20, client=Depends(get_client)):
    if not client:
        return {"mode": _mode(client), "kits": []}
    store = request.app.state.jobs
    kits = []
    for kid in apikeys.kits_of(client.id, max(1, min(limit, 100))):
        job = store.get(kid)
        if job:
            name = ((job.result or {}).get("product") or {}).get("name")
            kits.append({"id": job.id, "url": job.url, "status": job.status, "product": name,
                         "created_at": job.created_at, "kit_url": f"/kit/{job.id}"})
    return {"mode": "live", "kits": kits}


@router.get("/kits/{kit_id}", summary="Kit durumu, ilerleme olayları ve sonuç")
async def get_kit(kit_id: str, request: Request, since: int = 0, client=Depends(get_client)):
    job = request.app.state.jobs.get(kit_id)
    if not job:
        raise HTTPException(404, "Kit bulunamadı.")
    return _out(job, "demo" if kit_id == DEMO_ID else _mode(client), since)


@router.get("/kits/{kit_id}/pdf", summary="Kiti PDF olarak indir")
async def kit_pdf(kit_id: str):
    return RedirectResponse(f"/kit/{kit_id}/pdf", status_code=307)
