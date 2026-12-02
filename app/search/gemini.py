"""Doğrudan Gemini API + Google Search grounding (YEDEK).

Ana yol Wiro'dur (bkz. wiro_search.py): case "kaynak seçimi Wiro üzerinden" diyor.
Bu sınıf sadece Wiro çalışmazsa devreye girer.

REST: POST /v1beta/models/{model}:generateContent, tools=[{"google_search": {}}]
"""
from __future__ import annotations

import asyncio
import logging

import httpx

from .base import GroundedAnswer, SearchBase, SearchError, Source, host_of, parse_json_block  # noqa: F401

log = logging.getLogger(__name__)

API = "https://generativelanguage.googleapis.com/v1beta/models"
REDIRECT_HOST = "vertexaisearch.cloud.google.com"


class GeminiError(SearchError):
    pass


class GeminiSearch(SearchBase):
    name = "gemini"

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
        return GroundedAnswer(text=text, sources=sources, queries=gm.get("webSearchQueries", []),
                              provider=self.name)

    async def _resolve(self, sources: list[Source]) -> list[Source]:
        """Grounding linkleri vertexaisearch yönlendirmesidir; gerçek URL'yi çöz."""

        async def one(s: Source) -> Source:
            if host_of(s.url) != REDIRECT_HOST:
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
