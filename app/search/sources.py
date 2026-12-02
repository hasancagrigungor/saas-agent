"""Deterministik kaynak sayfaları: LLM'in link tahminine güvenmeden, sitelerin kendi
arama/marka sayfaları. Hepsi Scrape.do ile canlı çekilir.

- Akakçe arama: aynı ürünün satıcı fiyatları tek sayfada (pazar kartı)
- Şikayetvar marka sayfası: "neden vazgeçiyor" (şikâyet başlıkları)
- Ekşi Sözlük arama: uzun vadeli kullanım deneyimi (alakasızsa Wiro eler)
"""
from __future__ import annotations

import math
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


def akakce_cards(html: str) -> list[dict]:
    """Akakçe arama kartları: ürün linki + kartta yazan en ucuz fiyat + satıcı sayısı.
    Kart metni: '... En Ucuz 2.899 , 00 TL +2 FİYAT' ya da '... TEK FİYAT'."""
    ms = list(re.finditer(r'href="(?:https://www\.akakce\.com)?(/[^"]*en-ucuz-[^"]*fiyati,\d+\.html)"', html))
    cards, seen = [], set()
    for idx, m in enumerate(ms):
        path = m.group(1)
        if path in seen:
            continue
        seen.add(path)
        nxt = next((x.start() for x in ms[idx + 1:] if x.group(1) != path), m.end() + 4000)
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html[m.end():nxt]))
        pm = re.search(r"En Ucuz\s*([\d.]+)\s*,\s*(\d{2})\s*TL", text)
        price = float(pm.group(1).replace(".", "") + "." + pm.group(2)) if pm else None
        sm = re.search(r"\+\s*(\d{1,4})\s*F[İI]YAT", text)
        sellers = int(sm.group(1)) + 1 if sm else (1 if "TEK FİYAT" in text else 0)
        cards.append({"path": path, "price": price, "sellers": sellers})
    return cards


def akakce_product_links(html: str, query: str, brand: str | None = None, limit: int = 2,
                         ref_price: float | None = None) -> list[str]:
    """Akakçe arama sayfasından aranan ürüne en uygun ürün sayfaları.

    1) Marka ve sorgu kelimeleri link yolunda geçmeli (üstteki genel popüler ürün linkleri elenir).
    2) En yüksek kelime benzerliğine yakın adaylar arasında, kart fiyatı ürünün kendi fiyatının 0.6x-1.6x
       aralığındakiler tercih edilir ve fiyatı en yakın olan seçilir (aynı adlı pahalı özel seriler elenir).
    3) Eşitlikte satıcısı çok olan önce.
    """
    words = [w for w in slug(query).split("-") if len(w) > 1]
    b = slug(brand or "")
    cands = []
    for c in akakce_cards(html):
        path = c["path"].lower()
        if b and b not in path:
            continue
        score = sum(1 for w in words if w in path)
        if score >= 2:
            cands.append({**c, "score": score})
    if not cands:
        return []
    top = max(c["score"] for c in cands)
    pool = [c for c in cands if c["score"] >= top - 1]
    near = [c for c in pool if ref_price and c["price"] and 0.6 <= c["price"] / ref_price <= 1.6]
    if near:
        near.sort(key=lambda c: (abs(math.log(c["price"] / ref_price)), -c["sellers"], -c["score"]))
        pool = near
    else:
        pool.sort(key=lambda c: (-c["score"], -c["sellers"]))
    return ["https://www.akakce.com" + c["path"] for c in pool[:limit]]