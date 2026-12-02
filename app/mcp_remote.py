"""Uzak MCP sunucusu: https://<sunucu>/mcp (Streamable HTTP, stateless).

claude.ai > Ayarlar > Bağlayıcılar > "Özel bağlayıcı ekle" ile URL girilerek eklenir.
Kimlik doğrulama yok = demo modu. Claude Code / API'de `Authorization: Bearer sk_live_...`
başlığı gönderilirse canlı moda geçer.

Araçlar productkit paketindekiyle aynıdır; istemci bu uygulamaya ağa çıkmadan (ASGI) bağlanır.
"""
from __future__ import annotations

from contextlib import asynccontextmanager

import httpx
from starlette.responses import PlainTextResponse
from mcp.server.transport_security import TransportSecuritySettings
from product.client import AsyncProduct
from product.mcp_server import build_server

FORWARD = ("authorization", "x-api-key", "x-forwarded-for")


def create(app):
    @asynccontextmanager
    async def client_for(ctx):
        req = getattr(getattr(ctx, "request_context", None), "request", None) if ctx else None
        headers, base = {}, "http://localhost"
        if req is not None:
            headers = {h: req.headers[h] for h in FORWARD if h in req.headers}
            if "x-forwarded-for" not in headers and req.client:
                headers["x-forwarded-for"] = req.client.host
            base = str(req.base_url).rstrip("/")
        transport = httpx.ASGITransport(app=app)
        async with AsyncProduct(api_key="", base_url="http://internal", transport=transport,
                                headers=headers, timeout=120) as client:
            yield client, base

    return build_server(client_for)


class MCPEndpoint:
    """/mcp rotası; oturum yöneticisi her lifespan'da yeniden kurulur (testler birden çok kez başlatır)."""

    async def __call__(self, scope, receive, send):
        if scope["method"] != "POST":
            # Stateless sunucunun itecek olayı yok: GET ile açılan SSE akışı hiç kapanmaz, Cloudflare
            # 100 sn'de keser ve yeniden başlatmayı bekletir. Spec 405'e izin verir; DELETE için oturum yok.
            await PlainTextResponse("Method Not Allowed", 405, headers={"Allow": "POST"})(scope, receive, send)
            return
        await scope["app"].state.mcp_manager.handle_request(scope, receive, send)


@asynccontextmanager
async def run(app):
    server = create(app)
    server.streamable_http_app(
        stateless_http=True, json_response=True,
        # Herkese açık uzak sunucu: Host kısıtı yok (tarayıcı CORS'u ayrıca geçerli değil, kimlik yok)
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    async with server.session_manager.run():
        app.state.mcp_manager = server.session_manager
        yield
