"""Fetch katmanı ortak tipleri ve engel tespiti."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Protocol

# Bot koruması / captcha sayfalarında sık görülen izler
_BLOCK_PATTERNS = [
    r"captcha",
    r"access denied",
    r"cf-challenge|cf_chl_|challenge-platform",
    r"px-captcha|perimeterx",
    r"are you a robot|robot olmadığınızı|bot olmadığınızı",
    r"request unsuccessful\. incapsula",
    r"distil_r_captcha",
    r"just a moment\.\.\.",
]
_BLOCK_RE = re.compile("|".join(_BLOCK_PATTERNS), re.IGNORECASE)
MIN_HTML_LEN = 3000


class FetchError(Exception):
    def __init__(self, provider: str, reason: str, status: int | None = None):
        super().__init__(f"{provider}: {reason}")
        self.provider = provider
        self.reason = reason
        self.status = status


@dataclass
class FetchResult:
    url: str
    final_url: str
    html: str
    status: int
    via: str  # scrapedo | playwright | apify
    elapsed_ms: int
    fetched_at: float = field(default_factory=time.time)
    meta: dict = field(default_factory=dict)


@dataclass
class Attempt:
    provider: str
    ok: bool
    reason: str = ""
    status: int | None = None
    elapsed_ms: int = 0


class Fetcher(Protocol):
    name: str

    async def fetch(self, url: str) -> FetchResult: ...


def block_reason(html: str, status: int) -> str | None:
    """Sayfa gerçek içerik değilse nedenini döndürür, yoksa None."""
    if status in (401, 403, 407, 429, 503):
        return f"http_{status}"
    if status >= 400:
        return f"http_{status}"
    if len(html) < MIN_HTML_LEN:
        return "too_short"
    # Sadece ilk kısma bak: gerçek ürün sayfalarının script'lerinde "captcha" kelimesi geçebilir
    head = html[:20000]
    if len(html) < 60000 and _BLOCK_RE.search(head):
        return "blocked_page"
    return None
