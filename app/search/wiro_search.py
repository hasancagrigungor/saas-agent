"""Wiro üzerinden web arama (ANA YOL): google/gemini-3-8-flash + webSearch=true.

Wiro'nun Gemini modelleri webSearch açıkken Google Search ile grounding yapar
($14 / 1000 arama). Kaynak linklerinin çıktıda ayrı alan olarak dönüp dönmediği
dokümanda yazmıyor; segment/output içinde URL alanı varsa topluyoruz, yoksa
linkler modelin JSON cevabından gelir (zaten Scrape.do ile doğrulanır).
"""
from __future__ import annotations

import re

from ..wiro.client import WiroClient, WiroError
from .base import GroundedAnswer, SearchBase, SearchError, Source

_URL_RE = re.compile(r"https?://[^\s\"'<>)\]]+")


def _collect_urls(obj, out: list[Source], depth: int = 0) -> None:
    """Çıktıdaki citation/annotation benzeri alanlardan URL topla (format belgelenmemiş)."""
    if depth > 6:
        return
    if isinstance(obj, dict):
        url = obj.get("url") or obj.get("uri")
        if isinstance(url, str) and url.startswith("http") and "wiro.ai" not in url:
            out.append(Source(url, str(obj.get("title", ""))))
        for k, v in obj.items():
            if k not in ("text", "raw", "prompt"):
                _collect_urls(v, out, depth + 1)
    elif isinstance(obj, list):
        for v in obj:
            _collect_urls(v, out, depth + 1)


class WiroSearch(SearchBase):
    name = "wiro"

    def __init__(self, wiro: WiroClient, model: str = "google/gemini-3-8-flash", timeout: float = 120):
        self.wiro = wiro
        self.model = model
        self.timeout = timeout

    @property
    def enabled(self) -> bool:
        return self.wiro.enabled

    async def search(self, prompt: str) -> GroundedAnswer:
        try:
            res = await self.wiro.llm(
                self.model,
                prompt,
                system="Sen bir e-ticaret araştırma asistanısın. Web'de ara, sadece gördüğün gerçek linkleri ver. "
                       "Kişisel veri (kullanıcı adı, profil) yazma. Cevabı istenen JSON biçiminde ver.",
                web_search=True,
                thinking="low",
                timeout=self.timeout,
            )
        except WiroError as e:
            raise SearchError(f"wiro:{e.reason}") from e

        sources: list[Source] = []
        for out in (res.raw.get("outputs") or []):
            _collect_urls(out, sources)
        # Metindeki ama JSON'a girmemiş linkler de kaynak sayılır
        for u in _URL_RE.findall(res.text):
            sources.append(Source(u.rstrip(".,"), ""))
        seen, uniq = set(), []
        for s in sources:
            if s.url not in seen:
                seen.add(s.url)
                uniq.append(s)
        return GroundedAnswer(text=res.text, sources=uniq, provider=self.name)
