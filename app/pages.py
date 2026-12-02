"""Herkese açık belge sayfaları: /connect (bağlayıcı kurulumu) ve /privacy (gizlilik politikası).

Anthropic ve OpenAI bağlayıcı dizinleri belge ve gizlilik politikası adresi ister.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from .config import get_settings

router = APIRouter(include_in_schema=False)
UPDATED = "2 December 2026"


def _ctx(request: Request) -> dict:
    s = get_settings()
    return {"base": str(request.base_url).rstrip("/"), "contact": s.public_contact_email or "—",
            "operator": s.public_operator, "updated": UPDATED}


@router.get("/connect", response_class=HTMLResponse)
async def connect(request: Request):
    from .main import templates
    return templates.TemplateResponse(request, "legal/connect.html", _ctx(request))


@router.get("/privacy", response_class=HTMLResponse)
async def privacy(request: Request):
    from .main import templates
    return templates.TemplateResponse(request, "legal/privacy.html", _ctx(request))
