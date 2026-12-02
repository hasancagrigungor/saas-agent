"""Deterministik kaynak sayfaları: LLM'in link tahminine güvenmeden, sitelerin kendi
arama/marka sayfaları. Hepsi Scrape.do ile canlı çekilir.

- Akakçe arama: aynı ürünün satıcı fiyatları tek sayfada (pazar kartı)
- Şikayetvar marka sayfası: "neden vazgeçiyor" (şikâyet başlıkları)
- Ekşi Sözlük arama: uzun vadeli kullanım deneyimi (alakasızsa Wiro eler)
"""
from __future__ import annotations

import re
from urllib.parse import quote_plus

_TR = str.maketrans("çğıöşüÇĞİÖŞÜâîû", "cgiosuCGIOSUaiu")
# Arama sorgusunda işe yaramayan pazarlama kelimeleri
_NOISE = {"orijinal", "yeni", "kampanya", "indirim", "ücretsiz", "kargo", "hediyeli", "resmi", "distribütör",
          "garantili", "türkiye", "adet", "ithalatçı"}


def slug(s: str) -> str:
    s = (s or "").translate(_TR).lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def search_query(product: dict, max_words: int = 6) -> str:
    """Ürün adından kısa arama sorgusu: marka + model + ayırt edici kelimeler."""
    name = product.get("name") or ""
    brand = (product.get("brand") or "").strip()
    words = [w for w in re.split(r"[\s,/|()\-]+", name) if w and w.lower() not in _NOISE]
    if brand and (not words or words[0].lower() != brand.lower()):
        words = [brand] + [w for w in words if w.lower() != brand.lower()]
    return " ".join(words[:max_words])


def akakce_search(query: str) -> str:
    return f"https://www.akakce.com/arama/?q={quote_plus(query)}"


def sikayetvar_brand(brand: str) -> str | None:
    s = slug(brand)
    return f"https://www.sikayetvar.com/{s}" if s else None


def eksi_search(query: str) -> str:
    """Ekşi başlık araması (en çok entry'li başlıklar önce). ?q= doğrudan aynı adlı alakasız başlığa
    yönlenebildiği için (ör. 'stanley' -> tiyatro karakteri) arama sayfası kullanılır."""
    return f"https://eksisozluk.com/basliklar/ara?SearchForm.Keywords={quote_plus(query)}&SearchForm.SortOrder=Count"


def eksi_topic_links(html: str, query: str, limit: int = 2) -> list[str]:
    """Arama sonucundaki başlık linkleri; sorgunun ilk kelimesi (marka) başlıkta geçmeli.
    '?a=nice' ile başlığın en beğenilen entry'leri açılır."""
    words = [w for w in slug(query).split("-") if len(w) > 2]
    key = words[0] if words else ""
    out = []
    for path in dict.fromkeys(re.findall(r'href="(/[a-z0-9-]+--\d+)', html)):
        if key and key in path:
            out.append(f"https://eksisozluk.com{path}?a=nice")
        if len(out) >= limit:
            break
    return out


def voice_pages(product: dict) -> list[dict]:
    out = []
    brand = product.get("brand") or (product.get("name") or "").split(" ")[0]
    sv = sikayetvar_brand(brand)
    if sv:
        out.append({"url": sv, "site": "sikayetvar.com", "kind": "complaint", "topic": f"{brand} şikâyetleri",
                    "found_by": "direct"})
    q = search_query(product, 2)  # Ekşi başlıkları kısa: marka + model
    if q:
        out.append({"url": eksi_search(q), "site": "eksisozluk.com", "kind": "forum", "topic": f"Ekşi Sözlük: {q}",
                    "found_by": "direct"})
    return out


def akakce_product_links(html: str, query: str, brand: str | None = None, limit: int = 2) -> list[str]:
    """Akakçe arama sayfasından aranan ürüne en çok benzeyen ürün sayfası linkleri.

    Sayfanın üstündeki genel "popüler ürünler" linklerini elemek için marka ve sorgu
    kelimelerinin link yolunda geçmesine bakar.
    """
    found = re.findall(r'href="(?:https://www\.akakce\.com)?(/[^"]*en-ucuz-[^"]*fiyati,\d+\.html)"', html)
    links = list(dict.fromkeys(found))
    words = [w for w in slug(query).split("-") if len(w) > 1]
    b = slug(brand or "")
    scored = []
    for l in links:
        path = l.lower()
        if b and b not in path:
            continue
        score = sum(1 for w in words if w in path)
        if score >= 2:
            scored.append((score, l))
    scored.sort(key=lambda x: -x[0])
    return ["https://www.akakce.com" + l for _, l in scored[:limit]]
