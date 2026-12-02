"""fal kuyruk API istemcisi: görsel ve video üretimi (zorunlu sponsor rolü: "fal içeriği üretir").

POST https://queue.fal.run/{model}        -> request_id, status_url, response_url
GET  status_url                           -> IN_QUEUE | IN_PROGRESS | COMPLETED
GET  response_url                         -> model çıktısı (images[].url / video.url)
Kimlik: Authorization: Key {FAL_KEY}
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Awaitable, Callable

import httpx

log = logging.getLogger(__name__)

QUEUE = "https://queue.fal.run"

Progress = Callable[[dict], Awaitable[None] | None]


class FalError(Exception):
    def __init__(self, reason: str, status: int | None = None):
        super().__init__(reason)
        self.reason = reason
        self.status = status


class FalClient:
    def __init__(self, key: str, client: httpx.AsyncClient | None = None, poll_interval: float = 2.0):
        self.key = key
        self._client = client
        self.poll_interval = poll_interval

    @property
    def enabled(self) -> bool:
        return bool(self.key)

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient()
        return self._client

    def _headers(self) -> dict:
        return {"Authorization": f"Key {self.key}", "Content-Type": "application/json"}

    async def _req(self, method: str, url: str, **kw) -> httpx.Response:
        try:
            return await self._http().request(method, url, headers=self._headers(), timeout=kw.pop("timeout", 30), **kw)
        except httpx.TimeoutException:
            raise FalError("timeout")
        except httpx.HTTPError as e:
            raise FalError(f"network:{type(e).__name__}")

    async def submit(self, model: str, payload: dict) -> dict:
        if not self.key:
            raise FalError("no_fal_key")
        r = await self._req("POST", f"{QUEUE}/{model}", json=payload)
        if r.status_code in (401, 403):
            raise FalError("unauthorized: FAL_KEY yanlış ya da kredi yok", r.status_code)
        if r.status_code >= 400:
            raise FalError(f"submit_http_{r.status_code}:{r.text[:300]}", r.status_code)
        return r.json()

    async def wait(self, req: dict, timeout: float = 420, on_progress: Progress | None = None) -> dict:
        status_url, response_url = req["status_url"], req["response_url"]
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            r = await self._req("GET", status_url)
            if r.status_code >= 400 and r.status_code != 202:
                raise FalError(f"status_http_{r.status_code}:{r.text[:200]}", r.status_code)
            st = r.json()
            status = st.get("status")
            if status != last or status == "IN_QUEUE":
                last = status
                if on_progress:
                    res = on_progress({"status": status, "queue_position": st.get("queue_position")})
                    if asyncio.iscoroutine(res):
                        await res
            if status == "COMPLETED":
                out = await self._req("GET", response_url, timeout=60)
                if out.status_code >= 400:
                    raise FalError(f"result_http_{out.status_code}:{out.text[:300]}", out.status_code)
                return out.json()
            await asyncio.sleep(self.poll_interval)
        raise FalError("timeout")

    async def run(self, model: str, payload: dict, timeout: float = 420, on_progress: Progress | None = None) -> dict:
        req = await self.submit(model, payload)
        if on_progress:
            res = on_progress({"status": "SUBMITTED", "request_id": req.get("request_id")})
            if asyncio.iscoroutine(res):
                await res
        return await self.wait(req, timeout, on_progress)
