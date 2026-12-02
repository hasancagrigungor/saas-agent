"""Rakip ürün keşfi: aynı ürünün diğer satıcıları DEĞİL, müşterinin alternatif olarak
karşılaştırdığı FARKLI ürünler.

Algoritma:
1. Wiro üzerinden OpenAI (GPT, webSearch=true) ürünün kategorisini, kullanım amacını ve
   fiyat bandını alır; Türkiye'de aynı ihtiyaç için en çok karşılaştırılan 3-4 ürünü bulur.
   Her biri için "neden karşılaştırılıyor" ve kısa bir arama sorgusu döndürür.
2. Her rakip için Akakçe arama sayfası Scrape.do ile CANLI çekilir; fiyat ve satıcı sayısı
   oradan gelir (modelin söylediği fiyat kullanılmaz).
3. Çıkarım adımında Wiro, arama sayfasındaki kartın aranan rakiple eşleştiğini doğrular.
"""
from __future__ import annotations

import logging

from ..wiro.client import WiroClient, WiroError
from .base import identity
from .sources import akakce_search

log = logging.getLogger(__name__)

SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["category", "use_case", "competitors"],
    "properties": {
        "category": {"type": "string"},
        "use_case": {"type": "string"},
        "competitors": {
            "type": "array",
            "items": {
                "type": "object", "additionalProperties": False,
                "required": ["name", "brand", "why_compared", "advantage", "disadvantage", "search_query"],
                "properties": {
                    "name": {"type": "string"}, "brand": {"type": "string"},
                    "why_compared": {"type": "string"},
                    "advantage": {"type": "string"},  # rakibin bizim ürüne göre artısı
                    "disadvantage": {"type": "string"},  # rakibin eksisi
                    "search_query": {"type": "string"},
                },
            },
        },
    },
}

SYSTEM = """Sen Türkiye e-ticaret pazarını bilen bir kategori analistisin. Web'de ara.
Verilen ürüne Türkiye'de müşterilerin en çok ALTERNATİF olarak baktığı FARKLI ürünleri bul
(aynı ürünün başka satıcısı değil; aynı markanın farklı modeli olabilir).
Ölçütler: aynı kullanım amacı, benzer fiyat bandı (±%50), Türk pazaryerlerinde gerçekten satılıyor olması.
Karşılaştırma yazıları, "X mi Y mi" tartışmaları ve pazaryeri "benzer ürünler" listeleri iyi sinyaldir.
advantage/disadvantage: rakibin referans ürüne göre artısı ve eksisi, kısa ve somut.
search_query: Akakçe'de aratılacak 2-5 kelimelik sorgu (marka + model).
Fiyat yazma; fiyatlar ayrıca canlı çekilecek."""


async def find_competitors(
    wiro: WiroClient, product: dict, price: float | None, model: str = "openai/gpt-5-5",
    limit: int = 4, timeout: float = 150,
) -> tuple[dict | None, str | None]:
    if not wiro.enabled:
        return None, "no_wiro_key"
    prompt = (f"Referans ürün:\n{identity(product)}\n"
              f"Fiyat: {f'{price:.0f} TL' if price else 'bilinmiyor'}\n\n"
              f"En fazla {limit} rakip ürün döndür.")
    try:
        res = await wiro.llm(model, prompt, system=SYSTEM, web_search=True, schema=SCHEMA,
                             schema_name="competitors", thinking="low", timeout=timeout)
    except WiroError as e:
        # Bazı modeller webSearch ile şemayı birlikte kabul etmeyebilir: şemasız dene
        if e.code in (96, 97, 93, 92) or "unauthorized" in e.reason or e.reason == "timeout":
            return None, f"wiro:{e.reason}"
        try:
            res = await wiro.llm(model, prompt + "\nSadece JSON döndür.", system=SYSTEM, web_search=True,
                                 thinking="low", timeout=timeout)
        except WiroError as e2:
            return None, f"wiro:{e2.reason}"
    data = res.json()
    if not isinstance(data, dict):
        return None, "wiro:unparseable_output"
    comps = []
    for c in (data.get("competitors") or [])[:limit]:
        if not isinstance(c, dict) or not c.get("name"):
            continue
        q = (c.get("search_query") or c["name"]).strip()
        comps.append({**c, "search_query": q, "search_url": akakce_search(q), "model": model})
    return {"category": data.get("category"), "use_case": data.get("use_case"), "competitors": comps}, None
