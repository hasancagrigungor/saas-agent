"""Playwright: Scrape.do başarısız olursa yerel headless Chromium ile dener."""
from __future__ import annotations

import asyncio
import re
import time

from .base import FetchError, FetchResult, block_reason

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# Basit gizlenme: navigator.webdriver vb. otomasyon izlerini kaldır
STEALTH_JS = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
Object.defineProperty(navigator, 'languages', {get: () => ['tr-TR', 'tr', 'en-US']});
Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
window.chrome = window.chrome || {runtime: {}};
"""


class PlaywrightFetcher:
    name = "playwright"

    def __init__(self, timeout: float = 45, headless: bool = True, scroll_steps: int = 6):
        self.timeout = timeout
        self.headless = headless
        self.scroll_steps = scroll_steps
        self._pw = None
        self._browser = None
        self._lock = asyncio.Lock()
        # Aynı anda en fazla 2 sayfa: sunucuyu boğmasın
        self._sem = asyncio.Semaphore(2)

    async def _ensure_browser(self):
        async with self._lock:
            if self._browser and self._browser.is_connected():
                return self._browser
            try:
                from playwright.async_api import async_playwright
            except ImportError:
                raise FetchError(self.name, "playwright_not_installed")
            self._pw = await async_playwright().start()
            try:
                self._browser = await self._pw.chromium.launch(
                    headless=self.headless,
                    args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
                )
            except Exception as e:  # tarayıcı binary yoksa
                raise FetchError(self.name, f"launch_failed:{type(e).__name__}")
            return self._browser

    async def fetch(self, url: str) -> FetchResult:
        browser = await self._ensure_browser()
        async with self._sem:
            ctx = await browser.new_context(
                user_agent=UA,
                locale="tr-TR",
                timezone_id="Europe/Istanbul",
                viewport={"width": 1366, "height": 900},
            )
            await ctx.add_init_script(STEALTH_JS)
            page = await ctx.new_page()
            t0 = time.monotonic()
            try:
                resp = await page.goto(url, wait_until="domcontentloaded", timeout=self.timeout * 1000)
                try:
                    await page.wait_for_load_state("networkidle", timeout=8000)
                except Exception:
                    pass  # bazı siteler hiç idle olmaz
                # Yorumlar genelde lazy-load: aşağı kaydır
                steps = self.scroll_steps
                if re.search(r"/(yorumlar|saticiya-sor)\b|-yorumlari\b|/product-reviews/", url):
                    steps = max(steps, 25)  # yorum ve soru kartları kaydırdıkça yükleniyor
                for _ in range(steps):
                    await page.mouse.wheel(0, 1400)
                    await page.wait_for_timeout(400)
                html = await page.content()
                status = resp.status if resp else 0
                final_url = page.url
            except FetchError:
                raise
            except Exception as e:
                name = type(e).__name__
                raise FetchError(self.name, "timeout" if "Timeout" in name else f"error:{name}")
            finally:
                await ctx.close()

        elapsed = int((time.monotonic() - t0) * 1000)
        reason = block_reason(html, status or 200)
        if reason:
            raise FetchError(self.name, reason, status)
        return FetchResult(
            url=url, final_url=final_url, html=html, status=status,
            via=self.name, elapsed_ms=elapsed,
        )

    async def close(self):
        if self._browser:
            await self._browser.close()
        if self._pw:
            await self._pw.stop()
