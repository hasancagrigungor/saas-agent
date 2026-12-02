"""Web arama ile kaynak keşfi: sağlayıcıdan bağımsız ortak mantık.

Rolü sadece KEŞİF: aynı ürünü satan sayfaları ve müşteri sesi kaynaklarını bulur.
Fiyat/stok/yorum verisi modelin söylediğinden alınmaz; bulunan linkler
fetch zincirinden (Scrape.do) canlı çekilir. Case kuralı: veri canlı taranmalı.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

# Türkiye'de fiyat karşılaştırma ve satış yapan bilinen siteler (eşleştirme önceliği)
TR_SHOPS = (
    "trendyol.com", "hepsiburada.com", "amazon.com.tr", "n11.com", "akakce.com", "cimri.com",
    "mediamarkt.com.tr", "vatanbilgisayar.com", "teknosa.com", "pazarama.com", "ciceksepeti.com",
    "kitapyurdu.com", "dr.com.tr", "toyzzshop.com", "decathlon.com.tr", "petlebi.com",
    "gratis.com", "watsons.com.tr", "boyner.com.tr", "koctas.com.tr", "idefix.com",
)
VOICE_SITES = ("sikayetvar.com", "eksisozluk.com", "donanimhaber.com", "youtube.com", "reddit.com")


class SearchError(Exception):
    pass


@dataclass
class Source:
    url: str
    title: str = ""

    @property
    def host(self) -> str:
        return host_of(self.url)


@dataclass
class GroundedAnswer:
    text: str
    sources: list[Source] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)
    provider: str = ""

    def json(self):
        return parse_json_block(self.text)


def host_of(url: str) -> str:
    return (urlparse(url).hostname or "").removeprefix("www.")


def parse_json_block(text: str):
    """Web arama açıkken JSON şeması kullanılamayabiliyor; metinden JSON ayıkla."""
    m = re.search(r"```(?:json)?\s*(.+?)```", text, re.S)
    raw = m.group(1) if m else text
    start = min([i for i in (raw.find("["), raw.find("{")) if i != -1], default=-1)
    if start == -1:
        return None
    end = max(raw.rfind("]"), raw.rfind("}"))
    try:
        return json.loads(raw[start : end + 1])
    except json.JSONDecodeError:
        return None


def identity(p: dict) -> str:
    parts = [
        f"Ürün adı: {p.get('name') or '?'}",
        f"Marka: {p.get('brand')}" if p.get("brand") else "",
        f"Model/SKU: {p.get('sku')}" if p.get("sku") else "",
        f"GTIN/EAN: {p.get('gtin')}" if p.get("gtin") else "",
    ]
    return "\n".join(x for x in parts if x)


class SearchBase:
    """Alt sınıf sadece `search(prompt) -> GroundedAnswer` yazar."""

    name = "base"

    @property
    def enabled(self) -> bool:  # pragma: no cover
        raise NotImplementedError

    async def search(self, prompt: str) -> GroundedAnswer:  # pragma: no cover
        raise NotImplementedError

    async def find_offers(self, product: dict, exclude_url: str = "", limit: int = 6) -> list[dict]:
        """Aynı ürünü (aynı model/varyant) satan diğer TR sitelerindeki ürün sayfaları."""
        prompt = f"""Türkiye'de şu ürünü satan online mağazaların ÜRÜN SAYFASI linklerini web'de ara ve bul:
{identity(product)}

Kurallar:
- Aynı model ve aynı varyant olmalı (renk/kapasite/boyut farklıysa alma).
- Kategori, arama ya da liste sayfası değil, tek ürün sayfası olmalı.
- Sadece aramada gerçekten gördüğün linkleri yaz, link uydurma.
- Tercih edilen siteler: {", ".join(TR_SHOPS)}.
- Fiyat karşılaştırma sayfası (akakce.com, cimri.com) varsa onu da ekle.
- Bu link hariç: {exclude_url or "-"}
- En fazla {limit} sonuç, mümkünse her biri farklı siteden.

Sadece şu JSON dizisini döndür:
[{{"site": "trendyol.com", "url": "https://...", "title": "...", "match": "exact|likely"}}]"""
        ans = await self.search(prompt)
        items = ans.json() or []
        exclude_host = host_of(exclude_url)
        out = []
        for it in items if isinstance(items, list) else []:
            url = (it or {}).get("url", "") if isinstance(it, dict) else ""
            if not url.startswith("http") or url.rstrip("/") == exclude_url.rstrip("/"):
                continue
            out.append({**it, "site": host_of(url), "same_site": host_of(url) == exclude_host,
                        "found_by": ans.provider})
        # Model URL uydurmuş olabilir: arama kaynaklarındaki mağaza linklerini de ekle
        known = {o["url"] for o in out}
        for s in ans.sources:
            if s.url not in known and any(s.host.endswith(d) for d in TR_SHOPS) and s.url != exclude_url:
                out.append({"site": s.host, "url": s.url, "title": s.title, "match": "grounding",
                            "same_site": s.host == exclude_host, "found_by": ans.provider})
        # Farklı sitelere öncelik: aynı siteden link ve belirsiz eşleşmeler sona
        out.sort(key=lambda o: (o.get("same_site", False), o.get("match") != "exact"))
        return out[: limit + 2]

    async def find_voice_sources(self, product: dict, limit: int = 6) -> list[dict]:
        """Müşteri sesi: şikâyet, forum, inceleme sayfaları (yorum sahibi bilgisi alınmaz)."""
        prompt = f"""Şu ürün hakkında Türk kullanıcıların şikâyet, deneyim ve soru paylaştığı sayfaları web'de ara:
{identity(product)}

Öncelik: {", ".join(VOICE_SITES)}, ayrıca inceleme blogları.
Her sayfa için içerikteki ana konuyu tek cümleyle özetle (kişi adı yazma).
Sadece aramada gerçekten gördüğün linkleri yaz.
En fazla {limit} sonuç. Sadece JSON dizisi döndür:
[{{"site": "sikayetvar.com", "url": "https://...", "kind": "complaint|review|forum|video", "topic": "..."}}]"""
        ans = await self.search(prompt)
        items = ans.json() or []
        out = [
            {**it, "site": host_of(it["url"]), "found_by": ans.provider}
            for it in (items if isinstance(items, list) else [])
            if isinstance(it, dict) and str(it.get("url", "")).startswith("http")
        ]
        known = {o["url"] for o in out}
        for s in ans.sources:
            if s.url not in known and any(s.host.endswith(d) for d in VOICE_SITES):
                out.append({"site": s.host, "url": s.url, "kind": "grounding", "topic": s.title,
                            "found_by": ans.provider})
        return out[:limit]


class FallbackSearch(SearchBase):
    """Sırayla dener: önce Wiro (sponsor kuralı), olmazsa doğrudan Gemini."""

    name = "fallback"

    def __init__(self, providers: list[SearchBase]):
        self.providers = providers
        self.last_errors: dict[str, str] = {}

    @property
    def enabled(self) -> bool:
        return any(p.enabled for p in self.providers)

    async def search(self, prompt: str) -> GroundedAnswer:
        self.last_errors = {}
        for p in self.providers:
            if not p.enabled:
                continue
            try:
                return await p.search(prompt)
            except Exception as e:  # sağlayıcı hatası diğerini denemeyi engellemesin
                self.last_errors[p.name] = str(e)
        raise SearchError("all_search_providers_failed: " + json.dumps(self.last_errors, ensure_ascii=False))
