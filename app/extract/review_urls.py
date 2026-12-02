"""Pazaryerlerinde yorumlar çoğu zaman ayrı sayfadadır. Ürün linkinden yorum sayfası linkini türet."""
from __future__ import annotations

import re
from urllib.parse import urlparse, urlunparse


def _clean(url: str) -> tuple[str, str, str]:
    p = urlparse(url)
    host = (p.hostname or "").removeprefix("www.")
    path = p.path.rstrip("/")
    return host, path, urlunparse((p.scheme, p.netloc, path, "", "", ""))


def review_urls(url: str) -> list[str]:
    host, path, base = _clean(url)
    out: list[str] = []
    if host.endswith("trendyol.com") and re.search(r"-p-\d+$", path):
        out += [f"{base}/yorumlar", f"{base}/saticiya-sor"]
    elif host.endswith("hepsiburada.com") and re.search(r"-p[m]?-[A-Z0-9]+$", path):
        out.append(f"{base}-yorumlari")
    elif host.endswith("amazon.com.tr"):
        m = re.search(r"/(?:dp|gp/product)/([A-Z0-9]{10})", path)
        if m:
            out.append(f"https://www.amazon.com.tr/product-reviews/{m.group(1)}/")
    return out
