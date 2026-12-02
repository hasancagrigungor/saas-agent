"""Uygulama genelinde paylaşılan nesneler (tek örnek)."""
from __future__ import annotations

import httpx

from .config import Settings
from .fetch.apify_fetcher import ApifyPageFetcher
from .fetch.apify_pool import ApifyPool
from .fetch.chain import FetchChain
from .fetch.playwright_fetcher import PlaywrightFetcher
from .fetch.scrapedo import ScrapeDoFetcher
from .media.fal_client import FalClient
from .search.base import FallbackSearch
from .search.gemini import GeminiSearch
from .search.wiro_search import WiroSearch
from .wiro.client import WiroClient


class Services:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.http = httpx.AsyncClient(follow_redirects=True)
        self.apify = ApifyPool(settings.apify_token_list, client=self.http)
        self.wiro = WiroClient(
            settings.wiro_api_key, settings.wiro_api_secret, auth_mode=settings.wiro_auth_mode,
            client=self.http, max_concurrency=settings.wiro_max_concurrency,
        )
        self.gemini = GeminiSearch(settings.gemini_api_key, model=settings.gemini_model, client=self.http)
        # Kaynak keşfi: önce Wiro (sponsor kuralı), olmazsa doğrudan Gemini
        self.search = FallbackSearch([WiroSearch(self.wiro, model=settings.wiro_search_model), self.gemini])
        self.fal = FalClient(settings.fal_key, client=self.http)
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
