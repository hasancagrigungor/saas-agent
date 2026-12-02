"""Fetch zinciri: Scrape.do -> Playwright -> Apify.

Sayfa gelmesi yetmez: `validate` (varsayılan: fiyat ya da ürün adı bulundu mu)
başarısız olursa sıradaki sağlayıcıya geçilir. İleride Wiro çıkarımı buraya
validator olarak bağlanır.
"""
from __future__ import annotations

import logging
import re
import time
from urllib.parse import urlparse
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from ..extract.structured import extract_product
from .base import Attempt, FetchError, Fetcher, FetchResult

log = logging.getLogger(__name__)
_PRICE_RE = re.compile(r"\d[\d.,]*\s?(?:TL|₺)|₺\s?\d")

# (FetchResult) -> (geçerli mi, neden)
Validator = Callable[[FetchResult], Awaitable[tuple[bool, str]]]


async def default_validator(res: FetchResult) -> tuple[bool, str]:
    product = extract_product(res.html)
    res.meta["product"] = product
    if product["price"] is not None:
        return True, ""
    # JSON-LD olmayan siteler: metinde TL fiyat izi varsa kabul et, Wiro çıkarsın
    if _PRICE_RE.search(res.html):
        return True, "no_structured_price"
    return False, "no_price_found"


async def any_content(res: FetchResult) -> tuple[bool, str]:
    """Yorum sayfaları gibi fiyat içermeyen sayfalar için: engel yoksa kabul et."""
    return True, ""


@dataclass
class ChainResult:
    url: str
    result: FetchResult | None
    attempts: list[Attempt] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.result is not None

    def summary(self) -> dict:
        return {
            "url": self.url,
            "ok": self.ok,
            "via": self.result.via if self.result else None,
            "attempts": [a.__dict__ for a in self.attempts],
        }


# Bazı sitelerde belirli sağlayıcı önce denenir: Scrape.do Trendyol'da TR dışı (Almanca / ülke seçimi)
# sürüm döndürüyor; yerel tarayıcı Türkiye sürümünü alıyor.
PREFER = {"trendyol.com": "playwright"}


class FetchChain:
    def __init__(self, fetchers: list[Fetcher], validator: Validator = default_validator):
        self.fetchers = fetchers
        self.validator = validator

    def order_for(self, url: str) -> list[Fetcher]:
        host = (urlparse(url).hostname or "").removeprefix("www.")
        first = next((name for dom, name in PREFER.items() if host.endswith(dom)), None)
        if not first:
            return self.fetchers
        return sorted(self.fetchers, key=lambda f: 0 if f.name == first else 1)

    async def fetch(self, url: str, validator: Validator | None = None) -> ChainResult:
        validator = validator or self.validator
        out = ChainResult(url=url, result=None)
        for f in self.order_for(url):
            t0 = time.monotonic()
            try:
                res = await f.fetch(url)
            except FetchError as e:
                out.attempts.append(Attempt(f.name, False, e.reason, e.status, _ms(t0)))
                log.info("fetch %s via %s failed: %s", url, f.name, e.reason)
                continue
            except Exception as e:  # sağlayıcı hatası zinciri kırmamalı
                out.attempts.append(Attempt(f.name, False, f"crash:{type(e).__name__}", None, _ms(t0)))
                log.exception("fetch %s via %s crashed", url, f.name)
                continue

            valid, why = await validator(res)
            if not valid:
                out.attempts.append(Attempt(f.name, False, why, res.status, _ms(t0)))
                continue
            out.attempts.append(Attempt(f.name, True, why, res.status, _ms(t0)))
            out.result = res
            return out
        return out


def _ms(t0: float) -> int:
    return int((time.monotonic() - t0) * 1000)
