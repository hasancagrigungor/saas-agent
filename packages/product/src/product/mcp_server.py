"""Satış Kiti MCP sunucusu.

Yerel (stdio), Claude Desktop / Claude Code için:
    uvx --from "productkit[mcp]" product-mcp
    PRODUCT_API_KEY=sk_... PRODUCT_API_URL=https://... product-mcp

Uzak (HTTP) sürüm Satış Kiti sunucusunun /mcp adresinde aynı araçlarla çalışır
(bkz. app/mcp_remote.py); claude.ai'de "custom connector" olarak eklenir.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Callable

from .client import AsyncProduct, ProductError, TEXT_READY, summarize

try:
    from mcp.server.mcpserver import Context, MCPServer
    from mcp.types import ToolAnnotations
except ImportError as e:  # pragma: no cover
    raise SystemExit("MCP için: pip install 'productkit[mcp]'") from e

# ctx -> async with ... as (client, public_base_url)
ClientFactory = Callable[[Context | None], AbstractAsyncContextManager[tuple[AsyncProduct, str]]]

INSTRUCTIONS = """\
Satış Kiti (Produck) turns a marketplace product link (Hepsiburada, Trendyol, Amazon TR, n11 …) into a
sales kit for small sellers: competitor prices and price position, customer praise and complaints from
reviews, pre-purchase questions and ready-to-use listing copy (title and description). Output is in Turkish.

A text kit takes about 1-3 minutes. create_sales_kit returns the kit id and, if it is not ready within the
wait time, status "running"; get_sales_kit returns the same kit once it is ready. Results with
mode "demo" are a stored sample kit, not an analysis of the given link.
"""

# Cloudflare gibi vekiller isteği ~100 sn'de keser; kalanı get_sales_kit ile sorulur
MAX_WAIT = 80

def _ro(title: str) -> ToolAnnotations:
    return ToolAnnotations(title=title, read_only_hint=True, open_world_hint=False)


def _dump(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=1)


def build_server(client_for: ClientFactory, name: str = "satis-kiti") -> MCPServer:
    mcp = MCPServer(name=name, title="Satış Kiti", instructions=INSTRUCTIONS, version="0.1.0")

    async def _wait(client: AsyncProduct, kit_id: str, budget: float, ctx: Context | None) -> dict:
        deadline, since = time.monotonic() + budget, 0
        while True:
            job = await client.get_kit(kit_id, since)
            since = job.get("next", since)
            evs = job.get("events") or []
            if ctx and evs:
                try:
                    await ctx.report_progress(since, None, evs[-1].get("stage"))
                except Exception:
                    pass
            if job["status"] in TEXT_READY or time.monotonic() > deadline:
                return job
            await asyncio.sleep(3)

    def _with_hint(s: dict) -> str:
        if s.get("status") not in ("done", "failed", "text_ready"):
            s["pending"] = f"Kit is still being prepared; get_sales_kit(kit_id='{s['id']}') returns it when ready."
        if s.get("mode") == "demo":
            s["demo_notice"] = "Sample kit: the given link was not analyzed. Analyzing your own products needs an API key."
        s.pop("media", None)  # bağlayıcı yapay zekâ görseli/videosu üretmez
        return _dump(s)

    @mcp.tool(title="Create sales kit",
              annotations=ToolAnnotations(title="Create sales kit", read_only_hint=False,
                                          destructive_hint=False, open_world_hint=True))
    async def create_sales_kit(ctx: Context, url: str, wait_seconds: int = 75) -> str:
        """Analyze a marketplace product page URL and build a text sales kit: seller prices and price position,
        competitor products, customer praise/complaints from reviews, pre-purchase questions and listing copy.
        Waits up to wait_seconds (max 80) for the result; otherwise returns the kit id with status "running".
        Uses the Produck Sales Kit API (POST /v1/kits, docs: https://produck.tr/docs)."""
        async with client_for(ctx) as (client, base):
            try:
                started = await client.create_kit(url, media=False)
                job = await _wait(client, started["id"], max(0, min(wait_seconds, MAX_WAIT)), ctx)
            except ProductError as e:
                return _dump({"error": e.message, "status": e.status})
            job.setdefault("mode", started.get("mode"))
            return _with_hint(summarize(job, base))

    @mcp.tool(title="Get sales kit", annotations=_ro("Get sales kit"))
    async def get_sales_kit(ctx: Context, kit_id: str) -> str:
        """Return the status and, when ready, the summary of a sales kit by its id (from create_sales_kit)."""
        async with client_for(ctx) as (client, base):
            try:
                job = await client.get_kit(kit_id)
            except ProductError as e:
                return _dump({"error": e.message, "status": e.status})
            return _with_hint(summarize(job, base))

    @mcp.tool(title="Sample sales kit", annotations=_ro("Sample sales kit"))
    async def sample_sales_kit(ctx: Context) -> str:
        """Return a stored example sales kit (a Stanley thermos on Hepsiburada) that shows what a kit contains."""
        async with client_for(ctx) as (client, base):
            return _with_hint(summarize(await client.sample(), base))

    @mcp.tool(title="List my sales kits", annotations=_ro("List my sales kits"))
    async def list_sales_kits(ctx: Context, limit: int = 10) -> str:
        """List recent sales kits created with your API key (empty without an API key)."""
        async with client_for(ctx) as (client, base):
            try:
                kits = await client.list_kits(limit)
            except ProductError as e:
                return _dump({"error": e.message, "status": e.status})
            for k in kits:
                k["kit_url"] = f"{base}/kit/{k['id']}"
            return _dump(kits)

    @mcp.prompt(title="Sales kit from a product link")
    def sales_kit(url: str) -> str:
        """Bir ürün linki için Satış Kiti çıkarıp yorumlar."""
        return (f"{url} için create_sales_kit aracıyla Satış Kiti oluştur. Sonra: 1) fiyat konumunu ve "
                "fiyat önerisini, 2) en sık 3 şikâyeti ve listing'de nasıl karşılanacağını, 3) önerilen başlık "
                "ve kısa açıklamayı Türkçe, kısa maddelerle yaz. Kit linkini en sona ekle.")

    return mcp


def local_factory(api_key: str | None = None, base_url: str | None = None) -> ClientFactory:
    """stdio için: tek, uzun ömürlü istemci."""
    client = AsyncProduct(api_key, base_url)

    @asynccontextmanager
    async def factory(_ctx):
        yield client, client.base_url

    return factory


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="product-mcp", description="Satış Kiti MCP sunucusu")
    p.add_argument("--api-key", default=None, help="yoksa PRODUCT_API_KEY; o da yoksa demo modu")
    p.add_argument("--base-url", default=None, help="yoksa PRODUCT_API_URL")
    p.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    p.add_argument("--port", type=int, default=8765)
    a = p.parse_args(argv)
    server = build_server(local_factory(a.api_key, a.base_url))
    if a.transport == "stdio":
        server.run("stdio")
    else:
        server.run("streamable-http", port=a.port)


if __name__ == "__main__":
    main()
