"""Scrape.do: ana veri yolu (zorunlu sponsor).

Docs: https://scrape.do/documentation/
render=true  -> headless tarayıcıda JS çalıştırır
super=true   -> residential/mobile proxy (pazaryeri bot koruması için)
geoCode=tr   -> Türkiye fiyatı
"""
from __future__ import annotations

import time

import httpx

from .base import FetchError, FetchResult, block_reason

API_URL = "https://api.scrape.do/"


class ScrapeDoFetcher:
    name = "scrapedo"

    def __init__(
        self,
        token: str,
        timeout: float = 60,
        client: httpx.AsyncClient | None = None,
        render: bool = True,
        super_proxy: bool = True,
        geo_code: str = "tr",
    ):
        self.token = token
        self.timeout = timeout
        self._client = client
        self.render = render
        self.super_proxy = super_proxy
        self.geo_code = geo_code

    def _params(self, url: str, render: bool) -> dict:
        p = {"token": self.token, "url": url, "geoCode": self.geo_code}
        if render:
            p["render"] = "true"
            p["waitUntil"] = "networkidle2"
            p["blockResources"] = "true"  # görsel/font yükleme, hızlanır
        if self.super_proxy:
            p["super"] = "true"
        return p

    async def fetch(self, url: str) -> FetchResult:
        if not self.token:
            raise FetchError(self.name, "no_token")
        client = self._client or httpx.AsyncClient()
        t0 = time.monotonic()
        try:
            resp = await client.get(
                API_URL, params=self._params(url, self.render), timeout=self.timeout
            )
        except httpx.TimeoutException:
            raise FetchError(self.name, "timeout")
        except httpx.HTTPError as e:
            raise FetchError(self.name, f"network:{type(e).__name__}")
        finally:
            if self._client is None:
                await client.aclose()

        elapsed = int((time.monotonic() - t0) * 1000)
        if resp.status_code == 401:
            raise FetchError(self.name, "unauthorized_or_no_credits", 401)
        html = resp.text
        final_url = resp.headers.get("scrape.do-resolved-url", url)
        if "select-country" in final_url:  # Trendyol: TR dışı IP'yi ülke seçimine yönlendiriyor
            raise FetchError(self.name, "geo_redirect", resp.status_code)
        reason = block_reason(html, resp.status_code)
        if reason:
            raise FetchError(self.name, reason, resp.status_code)
        return FetchResult(
            url=url,
            final_url=final_url,
            html=html,
            status=resp.status_code,
            via=self.name,
            elapsed_ms=elapsed,
            meta={"credits_left": resp.headers.get("scrape.do-remaining-credits")},
        )
