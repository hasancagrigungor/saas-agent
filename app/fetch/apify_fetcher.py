"""Apify: Scrape.do ve Playwright başarısız olursa son çare sayfa okuyucu."""
from __future__ import annotations

import html as html_lib
import time

from .apify_pool import ApifyError, ApifyPool
from .base import FetchError, FetchResult, block_reason


class ApifyPageFetcher:
    name = "apify"

    def __init__(self, pool: ApifyPool, actor_id: str = "apify/rag-web-browser", timeout: float = 120):
        self.pool = pool
        self.actor_id = actor_id
        self.timeout = timeout

    async def fetch(self, url: str) -> FetchResult:
        t0 = time.monotonic()
        try:
            items = await self.pool.run_actor(
                self.actor_id,
                {
                    "query": url,
                    "maxResults": 1,
                    "outputFormats": ["html", "markdown"],
                    "scrapingTool": "browser-playwright",
                },
                timeout=self.timeout,
            )
        except ApifyError as e:
            raise FetchError(self.name, e.reason, e.status)
        if not items:
            raise FetchError(self.name, "empty_result")

        item = items[0]
        html = item.get("html") or ""
        if not html and item.get("markdown"):
            # HTML yoksa markdown'ı sar: çıkarım katmanı metin olarak okur
            html = f"<html><body><pre>{html_lib.escape(item['markdown'])}</pre></body></html>"
        status = (item.get("crawl") or {}).get("httpStatusCode") or 200
        reason = block_reason(html, status)
        if reason and not (reason == "too_short" and len(html) > 800):
            raise FetchError(self.name, reason, status)
        return FetchResult(
            url=url,
            final_url=(item.get("metadata") or {}).get("url", url),
            html=html,
            status=status,
            via=self.name,
            elapsed_ms=int((time.monotonic() - t0) * 1000),
            meta={"actor": self.actor_id},
        )
