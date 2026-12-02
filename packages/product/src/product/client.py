"""Senkron ve asenkron HTTP istemcisi.

Anahtar verilmezse (ve PRODUCT_API_KEY tanımlı değilse) istekler demo modunda gider:
sunucu örnek bir Satış Kiti döndürür, ücretli hiçbir servis çağrılmaz.
"""
from __future__ import annotations

import asyncio
import os
import time
from typing import Any, Callable

import httpx

DEFAULT_BASE_URL = "http://localhost:8000"
DONE = ("done", "failed")
TEXT_READY = ("text_ready", "done", "failed")

EventHook = Callable[[dict], None]


class ProductError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"{status}: {message}")
        self.status = status
        self.message = message


def _config(api_key: str | None, base_url: str | None) -> tuple[str | None, str]:
    key = api_key if api_key is not None else os.environ.get("PRODUCT_API_KEY") or None
    url = (base_url or os.environ.get("PRODUCT_API_URL") or DEFAULT_BASE_URL).rstrip("/")
    return key, url


def _headers(api_key: str | None, extra: dict | None) -> dict:
    h = {"User-Agent": "productkit-python/0.1", "Accept": "application/json"}
    if api_key:
        h["Authorization"] = f"Bearer {api_key}"
    h.update(extra or {})
    return h


def _raise_for(r: httpx.Response) -> None:
    if r.is_success:
        return
    try:
        msg = r.json().get("detail") or r.text
    except ValueError:
        msg = r.text
    raise ProductError(r.status_code, str(msg))


def _targets(until: str) -> tuple[str, ...]:
    if until not in ("text", "done"):
        raise ValueError("until 'text' ya da 'done' olmalı")
    return TEXT_READY if until == "text" else DONE


class Product:
    """Senkron istemci.

    >>> p = Product()                       # demo modu
    >>> p = Product(api_key="sk_...")       # canlı mod
    >>> kit = p.kit("https://...")          # başlat + metin hazır olana kadar bekle
    """

    def __init__(self, api_key: str | None = None, base_url: str | None = None, *,
                 timeout: float = 60, transport: httpx.BaseTransport | None = None, headers: dict | None = None):
        self.api_key, self.base_url = _config(api_key, base_url)
        self._http = httpx.Client(base_url=self.base_url, timeout=timeout, transport=transport,
                                  headers=_headers(self.api_key, headers), follow_redirects=True)

    @property
    def demo(self) -> bool:
        return not self.api_key

    def _req(self, method: str, path: str, **kw) -> httpx.Response:
        r = self._http.request(method, path, **kw)
        _raise_for(r)
        return r

    def info(self) -> dict:
        return self._req("GET", "/v1").json()

    def create_kit(self, url: str, media: bool = True) -> dict:
        """İşi başlatır, hemen döner: {id, status, kit_url, mode}."""
        return self._req("POST", "/v1/kits", json={"url": url, "media": media}).json()

    def get_kit(self, kit_id: str, since: int = 0) -> dict:
        return self._req("GET", f"/v1/kits/{kit_id}", params={"since": since}).json()

    def list_kits(self, limit: int = 20) -> list[dict]:
        return self._req("GET", "/v1/kits", params={"limit": limit}).json()["kits"]

    def sample(self) -> dict:
        """Örnek kit (anahtar gerekmez, maliyetsiz)."""
        return self._req("GET", "/v1/demo").json()

    def pdf(self, kit_id: str) -> bytes:
        return self._req("GET", f"/v1/kits/{kit_id}/pdf", timeout=120).content

    def kit_url(self, kit_id: str) -> str:
        return f"{self.base_url}/kit/{kit_id}"

    def wait(self, kit_id: str, until: str = "text", timeout: float = 600, poll: float = 3,
             on_event: EventHook | None = None) -> dict:
        """until='text': metin kiti hazır (≈1-2 dk). until='done': görsel ve video da hazır."""
        targets, since, deadline = _targets(until), 0, time.monotonic() + timeout
        while True:
            job = self.get_kit(kit_id, since)
            for ev in job.get("events") or []:
                if on_event:
                    on_event(ev)
            since = job.get("next", since)
            if job["status"] in targets:
                return job
            if time.monotonic() > deadline:
                raise TimeoutError(f"Kit {kit_id} {timeout:.0f} sn içinde hazır olmadı (durum: {job['status']}).")
            time.sleep(poll)

    def kit(self, url: str, until: str = "text", media: bool = True, **wait_kw) -> dict:
        job = self.create_kit(url, media=media)
        return self.wait(job["id"], until=until, **wait_kw)

    def close(self) -> None:
        self._http.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class AsyncProduct:
    """Asenkron istemci, Product ile aynı yöntemler (await ile)."""

    def __init__(self, api_key: str | None = None, base_url: str | None = None, *,
                 timeout: float = 60, transport: httpx.AsyncBaseTransport | None = None, headers: dict | None = None):
        self.api_key, self.base_url = _config(api_key, base_url)
        self._http = httpx.AsyncClient(base_url=self.base_url, timeout=timeout, transport=transport,
                                       headers=_headers(self.api_key, headers), follow_redirects=True)

    @property
    def demo(self) -> bool:
        return not self.api_key

    async def _req(self, method: str, path: str, **kw) -> httpx.Response:
        r = await self._http.request(method, path, **kw)
        _raise_for(r)
        return r

    async def info(self) -> dict:
        return (await self._req("GET", "/v1")).json()

    async def create_kit(self, url: str, media: bool = True) -> dict:
        return (await self._req("POST", "/v1/kits", json={"url": url, "media": media})).json()

    async def get_kit(self, kit_id: str, since: int = 0) -> dict:
        return (await self._req("GET", f"/v1/kits/{kit_id}", params={"since": since})).json()

    async def list_kits(self, limit: int = 20) -> list[dict]:
        return (await self._req("GET", "/v1/kits", params={"limit": limit})).json()["kits"]

    async def sample(self) -> dict:
        return (await self._req("GET", "/v1/demo")).json()

    async def pdf(self, kit_id: str) -> bytes:
        return (await self._req("GET", f"/v1/kits/{kit_id}/pdf", timeout=120)).content

    def kit_url(self, kit_id: str) -> str:
        return f"{self.base_url}/kit/{kit_id}"

    async def wait(self, kit_id: str, until: str = "text", timeout: float = 600, poll: float = 3,
                   on_event: EventHook | None = None) -> dict:
        targets, since, deadline = _targets(until), 0, time.monotonic() + timeout
        while True:
            job = await self.get_kit(kit_id, since)
            for ev in job.get("events") or []:
                if on_event:
                    on_event(ev)
            since = job.get("next", since)
            if job["status"] in targets:
                return job
            if time.monotonic() > deadline:
                raise TimeoutError(f"Kit {kit_id} {timeout:.0f} sn içinde hazır olmadı (durum: {job['status']}).")
            await asyncio.sleep(poll)

    async def kit(self, url: str, until: str = "text", media: bool = True, **wait_kw) -> dict:
        job = await self.create_kit(url, media=media)
        return await self.wait(job["id"], until=until, **wait_kw)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.aclose()


# ---------- LLM/CLI için kısa özet (ham sonuç ~30 KB) ----------

def _pick(d: dict | None, *keys: str) -> dict:
    d = d or {}
    return {k: d[k] for k in keys if d.get(k) not in (None, "", [], {})}


def summarize(job: dict, base_url: str | None = None) -> dict[str, Any]:
    """GET /v1/kits/{id} yanıtını sohbet/CLI için okunur bir özete indirger."""
    res = job.get("result") or {}
    ins = res.get("insights") or {}
    media = res.get("media") or {}
    out: dict[str, Any] = {
        "id": job.get("id"),
        "status": job.get("status"),
        "mode": job.get("mode"),
    }
    if base_url and job.get("id"):
        out["kit_url"] = f"{base_url.rstrip('/')}/kit/{job['id']}"
        out["pdf_url"] = f"{base_url.rstrip('/')}/kit/{job['id']}/pdf"
    if job.get("error"):
        out["error"] = job["error"]
    if not res:
        return out
    out["product"] = _pick(res.get("product"), "name", "brand", "price", "currency", "in_stock", "rating", "review_count")
    out["category"] = res.get("category")
    out["price_position"] = res.get("price_position")
    out["market"] = [
        _pick(m, "site", "seller", "price", "in_stock", "url") for m in (res.get("market") or [])
        if not m.get("outlier")
    ][:8]
    out["competitors"] = [
        _pick(c, "name", "price", "advantage", "disadvantage", "url") for c in (res.get("competitors") or [])
    ][:5]
    out["summary"] = ins.get("summary")
    out["market_insight"] = ins.get("market_insight")
    out["praises"] = [_pick(p, "title", "detail", "mentions", "quote") for p in ins.get("praises") or []]
    out["complaints"] = [_pick(p, "title", "detail", "mentions", "quote") for p in ins.get("complaints") or []]
    out["pre_purchase_questions"] = [_pick(q, "question", "answer") for q in ins.get("pre_purchase_questions") or []]
    out["listing_copy"] = ins.get("copy")
    out["media"] = {
        "image": (media.get("image") or {}).get("url"),
        "video": (media.get("video") or {}).get("url"),
    }
    out["sources"] = [v.get("url") for v in res.get("voice_sources") or [] if v.get("url")][:10]
    return {k: v for k, v in out.items() if v not in (None, "", [], {})}
