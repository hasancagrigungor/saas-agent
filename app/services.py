"""Uygulama genelinde paylaşılan nesneler (tek örnek)."""
from __future__ import annotations

import httpx

from .config import Settings
from .fetch.apify_fetcher import ApifyPageFetcher
from .fetch.apify_pool import ApifyPool
from .fetch.chain import FetchChain
from .fetch.playwright_fetcher import PlaywrightFetcher
from .fetch.scrapedo import ScrapeDoFetcher
from .search.gemini import GeminiSearch


class Services:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.http = httpx.AsyncClient(follow_redirects=True)
        self.apify = ApifyPool(settings.apify_token_list, client=self.http)
        self.gemini = GeminiSearch(settings.gemini_api_key, model=settings.gemini_model, client=self.http)
        self.playwright = PlaywrightFetcher(timeout=settings.playwright_timeout)

        available = {
            "scrapedo": ScrapeDoFetcher(
                settings.scrapedo_token, timeout=settings.scrapedo_timeout, client=self.http
            ),
            "playwright": self.playwright,
            "apify": ApifyPageFetcher(
                self.apify, actor_id=settings.apify_page_actor, timeout=settings.apify_timeout
            ),
        }
        self.fetch_chain = FetchChain(
            [available[n] for n in settings.fetch_chain_list if n in available]
        )

    async def startup(self):
        if self.apify.states:
            await self.apify.refresh_limits()

    async def shutdown(self):
        await self.playwright.close()
        await self.http.aclose()
