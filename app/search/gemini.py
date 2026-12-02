"""Gemini + Google Search grounding: webde kaynak keşfi.

Rolü sadece KEŞİF: aynı ürünü satan sayfaları ve müşteri sesi kaynaklarını bulur.
Fiyat/stok/yorum verisi Gemini'nin söylediğinden alınmaz; bulunan linkler
fetch zincirinden (Scrape.do) canlı çekilir. Case kuralı: veri canlı taranmalı.

REST: POST /v1beta/models/{model}:generateContent, tools=[{"google_search": {}}]
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

import httpx

log = logging.getLogger(__name__)

API = "https://generativelanguage.googleapis.com/v1beta/models"
REDIRECT_HOST = "vertexaisearch.cloud.google.com"

# Türkiye'de fiyat karşılaştırma ve satış yapan bilinen siteler (eşleştirme önceliği)
TR_SHOPS = (
    "trendyol.com", "hepsiburada.com", "amazon.com.tr", "n11.com", "akakce.com", "cimri.com",
    "mediamarkt.com.tr", "vatanbilgisayar.com", "teknosa.com", "pazarama.com", "ciceksepeti.com",
    "kitapyurdu.com", "dr.com.tr", "toyzzshop.com", "decathlon.com.tr", "petlebi.com",
    "gratis.com", "watsons.com.tr", "boyner.com.tr", "koctas.com.tr", "idefix.com",
)
VOICE_SITES = ("sikayetvar.com", "eksisozluk.com", "donanimhaber.com", "youtube.com", "reddit.com")


class GeminiError(Exception):
    pass


@dataclass
class Source:
    url: str
    title: str = ""

    @property
    def host(self) -> str:
        h = urlparse(self.url).hostname or ""
        return h.removeprefix("www.")


@dataclass
class GroundedAnswer:
    text: str
    sources: list[Source] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)

    def json(self) -> dict | list | None:
        return parse_json_block(self.text)


def parse_json_block(text: str):
    """Google Search tool ile response_schema birlikte kullanılamıyor; metinden JSON ayıkla."""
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


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").removeprefix("www.")


class GeminiSearch:
    def __init__(
        self,
        api_key: str,
        model: str = "gemini-2.5-flash",
        client: httpx.AsyncClient | None = None,
        timeout: float = 60,
    ):
        self.api_key = api_key
        self.model = model
        self._client = client
        self.timeout = timeout

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient()
        return self._client

    async def search(self, prompt: str, temperature: float = 0.2) -> GroundedAnswer:
        if not self.api_key:
            raise GeminiError("no_gemini_key")
        body = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "tools": [{"google_search": {}}],
            "generationConfig": {"temperature": temperature},
        }
        try:
            r = await self._http().post(
                f"{API}/{self.model}:generateContent",
                json=body,
                headers={"x-goog-api-key": self.api_key},
                timeout=self.timeout,
            )
        except httpx.TimeoutException:
            raise GeminiError("timeout")
        except httpx.HTTPError as e:
            raise GeminiError(f"network:{type(e).__name__}")
        if r.status_code != 200:
            raise GeminiError(f"http_{r.status_code}:{r.text[:200]}")

        data = r.json()
        cands = data.get("candidates") or []
        if not cands:
            raise GeminiError("no_candidates")
        cand = cands[0]
        text = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts", []))
        gm = cand.get("groundingMetadata") or {}
        sources = [
            Source(c["web"].get("uri", ""), c["web"].get("title", ""))
            for c in gm.get("groundingChunks", [])
            if c.get("web", {}).get("uri")
        ]
        sources = await self._resolve(sources)
        return GroundedAnswer(text=text, sources=sources, queries=gm.get("webSearchQueries", []))

    async def _resolve(self, sources: list[Source]) -> list[Source]:
        """Grounding linkleri vertexaisearch yönlendirmesidir; gerçek URL'yi çöz."""

        async def one(s: Source) -> Source:
            if _host(s.url) != REDIRECT_HOST:
                return s
            try:
                r = await self._http().get(s.url, follow_redirects=False, timeout=10)
                loc = r.headers.get("location")
                if loc:
                    return Source(loc, s.title)
            except httpx.HTTPError:
                pass
            return s

        resolved = await asyncio.gather(*(one(s) for s in sources))
        seen, out = set(), []
        for s in resolved:
            if s.url not in seen:
                seen.add(s.url)
                out.append(s)
        return out

    # ---------- görev bazlı aramalar ----------
    async def find_offers(self, product: dict, exclude_url: str = "", limit: int = 6) -> list[dict]:
        """Aynı ürünü (aynı model/varyant) satan diğer TR sitelerindeki ürün sayfaları."""
        ident = _identity(product)
        prompt = f"""Türkiye'de şu ürünü satan online mağazaların ÜRÜN SAYFASI linklerini bul:
{ident}

Kurallar:
- Aynı model ve aynı varyant olmalı (renk/kapasite/boyut farklıysa alma).
- Kategori, arama ya da liste sayfası değil, tek ürün sayfası olmalı.
- Tercih edilen siteler: {", ".join(TR_SHOPS)}.
- Fiyat karşılaştırma sayfası (akakce.com, cimri.com) varsa onu da ekle.
- Bu link hariç: {exclude_url or "-"}
- En fazla {limit} sonuç.

Sadece şu JSON dizisini döndür:
[{{"site": "trendyol.com", "url": "https://...", "title": "...", "match": "exact|likely"}}]"""
        ans = await self.search(prompt)
        items = ans.json() or []
        exclude_host = _host(exclude_url)
        out = []
        for it in items if isinstance(items, list) else []:
            url = (it or {}).get("url", "")
            if not url.startswith("http") or url.rstrip("/") == exclude_url.rstrip("/"):
                continue
            out.append({**it, "site": _host(url), "same_site": _host(url) == exclude_host})
        # Model URL uydurmuş olabilir: grounding kaynaklarındaki mağaza linklerini de ekle
        known = {o["url"] for o in out}
        for s in ans.sources:
            if s.url not in known and any(s.host.endswith(d) for d in TR_SHOPS) and s.url != exclude_url:
                out.append({"site": s.host, "url": s.url, "title": s.title, "match": "grounding"})
        # Farklı sitelere öncelik: aynı siteden ikinci link en sona
        out.sort(key=lambda o: (o.get("same_site", False), o.get("match") != "exact"))
        return out[: limit + 2]

    async def find_voice_sources(self, product: dict, limit: int = 6) -> list[dict]:
        """Müşteri sesi: şikâyet, forum, inceleme sayfaları (yorum sahibi bilgisi alınmaz)."""
        ident = _identity(product)
        prompt = f"""Şu ürün hakkında Türk kullanıcıların şikâyet, deneyim ve soru paylaştığı sayfaları bul:
{ident}

Öncelik: {", ".join(VOICE_SITES)}, ayrıca inceleme blogları.
Her sayfa için içerikteki ana konuyu tek cümleyle özetle (kişi adı yazma).
En fazla {limit} sonuç. Sadece JSON dizisi döndür:
[{{"site": "sikayetvar.com", "url": "https://...", "kind": "complaint|review|forum|video", "topic": "..."}}]"""
        ans = await self.search(prompt)
        items = ans.json() or []
        out = [
            {**it, "site": _host(it["url"])}
            for it in (items if isinstance(items, list) else [])
            if isinstance(it, dict) and str(it.get("url", "")).startswith("http")
        ]
        known = {o["url"] for o in out}
        for s in ans.sources:
            if s.url not in known and any(s.host.endswith(d) for d in VOICE_SITES):
                out.append({"site": s.host, "url": s.url, "kind": "grounding", "topic": s.title})
        return out[:limit]


def _identity(p: dict) -> str:
    parts = [
        f"Ürün adı: {p.get('name') or '?'}",
        f"Marka: {p.get('brand')}" if p.get("brand") else "",
        f"Model/SKU: {p.get('sku')}" if p.get("sku") else "",
        f"GTIN/EAN: {p.get('gtin')}" if p.get("gtin") else "",
    ]
    return "\n".join(x for x in parts if x)
