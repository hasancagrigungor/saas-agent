"""Satış Kiti PDF'i: print.html şablonu Playwright Chromium ile A4 PDF'e çevrilir.

Ek sistem kütüphanesi gerekmez (fetch yedeği için Chromium zaten kurulu).
Görseller fal CDN'inden yüklenir; video PDF'te kapak görseli + link olarak yer alır.
"""
from __future__ import annotations

from .fetch.playwright_fetcher import PlaywrightFetcher


async def html_to_pdf(pw: PlaywrightFetcher, html: str, timeout_ms: int = 45000, full_bleed: bool = False) -> bytes:
    browser = await pw._ensure_browser()
    ctx = await browser.new_context(locale="tr-TR")
    try:
        page = await ctx.new_page()
        await page.set_content(html, wait_until="networkidle", timeout=timeout_ms)
        await page.emulate_media(media="print")
        if full_bleed:  # katalog: kenar boşluğu yok, sayfa boyutu CSS'ten (@page)
            return await page.pdf(format="A4", print_background=True, prefer_css_page_size=True,
                                  margin={"top": "0", "bottom": "0", "left": "0", "right": "0"})
        return await page.pdf(format="A4", print_background=True,
                              margin={"top": "12mm", "bottom": "12mm", "left": "10mm", "right": "10mm"})
    finally:
        await ctx.close()
