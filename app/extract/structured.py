"""LLM'e gitmeden önce ucuz çıkarım: JSON-LD / OpenGraph / microdata.

Çoğu pazaryeri ürün sayfası schema.org Product bilgisini JSON-LD olarak koyar.
Bu, fetch başarısını doğrulamak ve Wiro'ya giden metni küçültmek için kullanılır.
"""
from __future__ import annotations

import html as html_lib
import json
import re

from selectolax.parser import HTMLParser


def _walk(obj):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def _is_type(node: dict, name: str) -> bool:
    t = node.get("@type")
    return t == name or (isinstance(t, list) and name in t)


def _to_float(v) -> float | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace("\xa0", "").replace(" ", "")
    s = re.sub(r"[^\d.,]", "", s)
    if not s:
        return None
    # TR biçimi 1.299,90 -> 1299.90 ; EN biçimi 1,299.90 -> 1299.90
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".") if len(s.split(",")[-1]) <= 2 else s.replace(",", "")
    elif "." in s and re.fullmatch(r"\d{1,3}(\.\d{3})+", s):
        s = s.replace(".", "")  # TR binlik: 12.999 -> 12999 (fiyatta 3 ondalık olmaz)
    try:
        return float(s)
    except ValueError:
        return None


def _availability(v) -> bool | None:
    if not v:
        return None
    v = str(v).lower()
    if "instock" in v or "limitedavailability" in v or "preorder" in v:
        return True
    if "outofstock" in v or "soldout" in v or "discontinued" in v:
        return False
    return None


def extract_product(html: str) -> dict:
    tree = HTMLParser(html)
    out: dict = {
        "name": None, "brand": None, "sku": None, "gtin": None,
        "price": None, "currency": None, "in_stock": None,
        "rating": None, "review_count": None, "image": None,
        "offers_count": None, "low_price": None, "high_price": None, "rating_count": None,
        "source": None,
    }

    for node in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(node.text(strip=False) or "")
        except (json.JSONDecodeError, TypeError):
            continue
        for obj in _walk(data):
            if not _is_type(obj, "Product"):
                continue
            out["source"] = "jsonld"
            out["name"] = out["name"] or obj.get("name")
            b = obj.get("brand")
            out["brand"] = out["brand"] or (b.get("name") if isinstance(b, dict) else b)
            out["sku"] = out["sku"] or obj.get("sku") or obj.get("mpn")
            out["gtin"] = out["gtin"] or obj.get("gtin13") or obj.get("gtin") or obj.get("gtin8")
            img = obj.get("image")
            out["image"] = out["image"] or (img[0] if isinstance(img, list) and img else img if isinstance(img, str) else None)
            ar = obj.get("aggregateRating") or {}
            if isinstance(ar, dict):
                out["rating"] = out["rating"] or _to_float(ar.get("ratingValue"))
                out["review_count"] = out["review_count"] or _to_float(ar.get("reviewCount") or ar.get("ratingCount"))
            offers = obj.get("offers")
            offer_list = offers if isinstance(offers, list) else [offers] if offers else []
            for off in offer_list:
                if not isinstance(off, dict):
                    continue
                if _is_type(off, "AggregateOffer"):
                    out["low_price"] = _to_float(off.get("lowPrice"))
                    out["high_price"] = _to_float(off.get("highPrice"))
                    out["offers_count"] = _to_float(off.get("offerCount"))
                price = _to_float(off.get("price") or off.get("lowPrice"))
                if price and out["price"] is None:
                    out["price"] = price
                    out["currency"] = off.get("priceCurrency")
                    out["in_stock"] = _availability(off.get("availability"))
            break

    # OpenGraph / meta yedekleri
    def meta(prop):
        n = tree.css_first(f'meta[property="{prop}"]') or tree.css_first(f'meta[name="{prop}"]')
        return n.attributes.get("content") if n else None

    if out["price"] is None:
        p = _to_float(meta("product:price:amount") or meta("og:price:amount"))
        if p:
            out["price"] = p
            out["currency"] = meta("product:price:currency") or meta("og:price:currency")
            out["source"] = out["source"] or "meta"
    out["name"] = out["name"] or meta("og:title")
    out["image"] = out["image"] or meta("og:image")
    if out["in_stock"] is None:
        out["in_stock"] = _availability(meta("product:availability") or meta("og:availability"))
    # JSON-LD'de olmayan puan/yorum sayıları: sayfanın gömülü verisi (ör. Trendyol)
    if out["rating"] is None:
        m = re.search(r'"averageRating"\s*:\s*([0-9.]+)', html)
        out["rating"] = round(float(m.group(1)), 2) if m else None
    if out["review_count"] is None:
        m = re.search(r'"commentCount"\s*:\s*(\d+)', html)
        out["review_count"] = float(m.group(1)) if m else None
    m = re.search(r'"ratingCount"\s*:\s*(\d+)', html)
    out["rating_count"] = float(m.group(1)) if m else out.get("rating_count")
    for k in ("name", "brand"):
        if isinstance(out[k], str):
            out[k] = html_lib.unescape(out[k]).strip()  # JBL HOPARL&#xD6;R -> HOPARLÖR
    return out


def simplify_text(html: str, max_chars: int = 30000) -> str:
    """Wiro LLM'ine gidecek sade metin: script/style/nav atılır."""
    tree = HTMLParser(html)
    for sel in ("script", "style", "noscript", "svg", "iframe", "header", "footer", "nav"):
        for n in tree.css(sel):
            n.decompose()
    body = tree.body or tree.root
    text = body.text(separator="\n", strip=True) if body else ""
    text = re.sub(r"\n{2,}", "\n", text)
    return text[:max_chars]
