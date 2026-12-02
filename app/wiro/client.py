"""Wiro API istemcisi: ajanın beyni (kaynak seçimi, çıkarım, analiz, metin).

Docs: https://wiro.ai/docs  ·  Base: https://api.wiro.ai/v1
- POST /Run/{owner}/{model}/sync   -> bitmiş Task Detail JSON'u döner (LLM için ideal)
- POST /Task/Detail {taskid}        -> 504 sonrası takip
Başarı: tasklist[0].pexit == "0". Metin: debugoutput.
Hatalar çoğu zaman HTTP 200 + result:false + errors[{code,message}] olarak gelir.
  96 = eşzamanlılık limiti (her $10 bakiye için 1 görev) -> bekle, tekrar dene
  97 = bakiye yetersiz · 93 = harcama limiti · 92 = model erişimi engelli
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
from dataclasses import dataclass, field

import httpx

log = logging.getLogger(__name__)

API = "https://api.wiro.ai/v1"
DONE_STATUSES = ("task_postprocess_end", "task_cancel")


class WiroError(Exception):
    def __init__(self, reason: str, code: int | None = None, taskid: str | None = None):
        super().__init__(reason)
        self.reason = reason
        self.code = code
        self.taskid = taskid


@dataclass
class WiroResult:
    taskid: str
    text: str
    segments: list = field(default_factory=list)
    cost_usd: float | None = None
    elapsed_s: float | None = None
    raw: dict = field(default_factory=dict)

    def json(self):
        from ..search.base import parse_json_block  # noqa: E402

        return parse_json_block(self.text)


def _bool(v: bool) -> str:
    return "true" if v else "false"  # Wiro select parametreleri string bekler


class WiroClient:
    def __init__(
        self,
        api_key: str,
        api_secret: str = "",
        auth_mode: str = "auto",  # auto | key | signature
        client: httpx.AsyncClient | None = None,
        timeout: float = 180,
        max_concurrency: int = 1,
        retry_wait: float = 3.0,
        max_retries: int = 6,
    ):
        self.api_key = api_key
        self.api_secret = api_secret
        self.auth_mode = auth_mode
        self._client = client
        self.timeout = timeout
        # Wiro limiti bakiyeye bağlı (her $10 için 1). Kendi tarafımızda da sıraya sok.
        self._sem = asyncio.Semaphore(max(1, max_concurrency))
        self.retry_wait = retry_wait
        self.max_retries = max_retries
        self.total_cost = 0.0

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient()
        return self._client

    def headers(self) -> dict:
        h = {"x-api-key": self.api_key, "Content-Type": "application/json"}
        use_sig = self.auth_mode == "signature" or (self.auth_mode == "auto" and self.api_secret)
        if use_sig:
            nonce = str(int(time.time() * 1000))
            sig = hmac.new(
                self.api_key.encode(), (self.api_secret + nonce).encode(), hashlib.sha256
            ).hexdigest()
            h.update({"x-nonce": nonce, "x-signature": sig})
        return h

    # ---------- düşük seviye ----------
    async def _post(self, path: str, body: dict, timeout: float) -> httpx.Response:
        try:
            return await self._http().post(f"{API}{path}", json=body, headers=self.headers(), timeout=timeout)
        except httpx.TimeoutException:
            raise WiroError("timeout")
        except httpx.HTTPError as e:
            raise WiroError(f"network:{type(e).__name__}")

    @staticmethod
    def _first_error(data: dict) -> tuple[int | None, str]:
        errs = data.get("errors") or []
        if not errs:
            return None, "unknown_error"
        e = errs[0]
        if isinstance(e, dict):
            return e.get("code"), str(e.get("message", ""))
        return None, str(e)

    async def task_detail(self, taskid: str) -> dict:
        r = await self._post("/Task/Detail", {"taskid": taskid}, 30)
        data = r.json()
        if not data.get("result"):
            code, msg = self._first_error(data)
            raise WiroError(f"task_detail:{msg}", code, taskid)
        return (data.get("tasklist") or [{}])[0]

    async def _wait_task(self, taskid: str, deadline: float) -> dict:
        while time.monotonic() < deadline:
            task = await self.task_detail(taskid)
            if task.get("status") in DONE_STATUSES:
                return task
            await asyncio.sleep(2)
        raise WiroError("timeout", taskid=taskid)

    # ---------- ana çağrı ----------
    async def run(self, model: str, params: dict, timeout: float | None = None) -> WiroResult:
        """Modeli /sync ile çalıştırır. 96'da bekleyip tekrar dener, 504'te Task/Detail ile takip eder."""
        if not self.api_key:
            raise WiroError("no_wiro_key")
        timeout = timeout or self.timeout
        deadline = time.monotonic() + timeout

        async with self._sem:
            for attempt in range(self.max_retries + 1):
                r = await self._post(f"/Run/{model}/sync", params, timeout + 10)
                if r.status_code == 401:
                    raise WiroError("unauthorized: key/secret ya da auth yöntemi yanlış", 0)
                try:
                    data = r.json()
                except json.JSONDecodeError:
                    raise WiroError(f"http_{r.status_code}:non_json")

                if r.status_code == 504 and data.get("taskid"):
                    task = await self._wait_task(str(data["taskid"]), deadline)
                    return self._to_result(task)
                if data.get("result") is False:
                    code, msg = self._first_error(data)
                    if code == 96 and attempt < self.max_retries and time.monotonic() < deadline:
                        log.info("Wiro eşzamanlılık limiti (96), %.1fs sonra tekrar", self.retry_wait)
                        await asyncio.sleep(self.retry_wait * (attempt + 1))
                        continue
                    raise WiroError(msg or "wiro_error", code)
                if r.status_code == 429 and attempt < self.max_retries:
                    await asyncio.sleep(self.retry_wait * (attempt + 1))
                    continue
                task = (data.get("tasklist") or [None])[0]
                if not task:
                    raise WiroError(f"http_{r.status_code}:no_task")
                return self._to_result(task)
        raise WiroError("retries_exhausted", 96)

    def _to_result(self, task: dict) -> WiroResult:
        taskid = str(task.get("id", ""))
        if task.get("status") == "task_cancel":
            raise WiroError("task_cancelled", taskid=taskid)
        if str(task.get("pexit")) != "0":
            raise WiroError(f"model_failed:{(task.get('debugerror') or '')[:300]}", taskid=taskid)
        segments: list = []
        for out in task.get("outputs") or []:
            content = out.get("content") if isinstance(out, dict) else None
            if isinstance(content, dict) and content.get("segments"):
                segments = content["segments"]
        answer = "".join(s.get("text", "") for s in segments if s.get("type") == "answer")
        text = answer or task.get("debugoutput") or ""
        cost = None
        try:
            cost = float(task.get("totalcost")) if task.get("totalcost") is not None else None
            self.total_cost += cost or 0
        except (TypeError, ValueError):
            pass
        elapsed = None
        try:
            elapsed = float(task.get("elapsedseconds"))
        except (TypeError, ValueError):
            pass
        return WiroResult(taskid, text, segments, cost, elapsed, task)

    # ---------- LLM yardımcıları ----------
    async def llm(
        self,
        model: str,
        prompt: str,
        system: str = "",
        web_search: bool = False,
        schema: dict | None = None,
        schema_name: str = "result",
        thinking: str | None = None,
        max_output_tokens: int | None = None,
        session_id: str | None = None,
        timeout: float | None = None,
    ) -> WiroResult:
        params: dict = {"prompt": prompt}
        if web_search:  # sadece destekleyen modellere gönder (ör. gemini-3-8-flash)
            params["webSearch"] = _bool(True)
        if system:
            params["systemInstructions"] = system
        if schema:
            # Wiro'nun düz biçimi (OpenAI'nin iç içe json_schema sarmalı değil)
            params["response_format"] = {"type": "json_schema", "name": schema_name, "schema": schema}
        is_openai = model.startswith("openai/")
        if thinking:
            # Gemini: thinkingLevel · OpenAI: reasoning (Wiro model parametre adları farklı)
            params["reasoning" if is_openai else "thinkingLevel"] = thinking
        if max_output_tokens:
            params["max_output_tokens" if is_openai else "maxOutputTokens"] = max_output_tokens
        if session_id:
            params["session_id"] = session_id
        return await self.run(model, params, timeout)
