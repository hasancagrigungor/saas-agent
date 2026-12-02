"""Apify token havuzu: bir hesabın kredisi biterse otomatik sıradakine geçer.

Not: Apify şartları, ücretsiz katmanı aşmak için aynı kişinin çoklu hesap
açmasını yasaklar. Havuz, takım üyelerinin kendi hesapları / ücretli hesaplar
arasında failover içindir.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

import httpx

log = logging.getLogger(__name__)

API = "https://api.apify.com/v2"

# Kredi / kota bittiğini gösteren hata izleri
_EXHAUSTED_HINTS = (
    "not-enough-usage",
    "usage-limit",
    "monthly-usage",
    "limit-exceeded",
    "limit exceeded",
    "insufficient",
    "credit",
    "platform-feature-disabled",
    "quota",
)


class ApifyError(Exception):
    def __init__(self, reason: str, status: int | None = None):
        super().__init__(reason)
        self.reason = reason
        self.status = status


class AllTokensExhausted(ApifyError):
    pass


@dataclass
class TokenState:
    token: str
    exhausted: bool = False
    invalid: bool = False
    usage_usd: float | None = None
    limit_usd: float | None = None
    last_error: str = ""

    @property
    def label(self) -> str:
        return f"…{self.token[-4:]}"

    @property
    def remaining_usd(self) -> float | None:
        if self.usage_usd is None or self.limit_usd is None:
            return None
        return max(self.limit_usd - self.usage_usd, 0.0)

    @property
    def usable(self) -> bool:
        return not (self.exhausted or self.invalid)

    def public(self) -> dict:
        return {
            "token": self.label,
            "usable": self.usable,
            "exhausted": self.exhausted,
            "invalid": self.invalid,
            "remaining_usd": self.remaining_usd,
            "last_error": self.last_error,
        }


def _is_exhausted(status: int, body: str) -> bool:
    if status == 402:
        return True
    low = body.lower()
    return status in (400, 403) and any(h in low for h in _EXHAUSTED_HINTS)


class ApifyPool:
    def __init__(
        self,
        tokens: list[str],
        client: httpx.AsyncClient | None = None,
        backoff_base: float = 1.5,
        min_remaining_usd: float = 0.05,
    ):
        # Aynı token iki kez yazılmışsa tekilleştir
        self.states = [TokenState(t) for t in dict.fromkeys(tokens)]
        self._client = client
        self._lock = asyncio.Lock()
        self.backoff_base = backoff_base
        self.min_remaining_usd = min_remaining_usd

    # ---------- yardımcılar ----------
    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient()
        return self._client

    def ordered(self) -> list[TokenState]:
        """Kullanılabilir token'lar, en çok kredisi kalan önce (bilinmeyenler sonda)."""
        usable = [s for s in self.states if s.usable]
        return sorted(
            usable,
            key=lambda s: -(s.remaining_usd if s.remaining_usd is not None else -1),
        )

    async def refresh_limits(self) -> None:
        """Her hesabın kalan kredisini okur. Açılışta ve /admin/health'te çağrılır."""

        async def one(s: TokenState):
            try:
                r = await self._http().get(
                    f"{API}/users/me/limits",
                    headers={"Authorization": f"Bearer {s.token}"},
                    timeout=15,
                )
            except httpx.HTTPError as e:
                s.last_error = f"limits:{type(e).__name__}"
                return
            if r.status_code == 401:
                s.invalid, s.last_error = True, "invalid_token"
                return
            if r.status_code != 200:
                s.last_error = f"limits:http_{r.status_code}"
                return
            data = r.json().get("data", {})
            s.limit_usd = data.get("limits", {}).get("maxMonthlyUsageUsd")
            s.usage_usd = data.get("current", {}).get("monthlyUsageUsd")
            rem = s.remaining_usd
            if rem is not None and rem < self.min_remaining_usd:
                s.exhausted, s.last_error = True, "no_credit_left"

        await asyncio.gather(*(one(s) for s in self.states))

    # ---------- ana çağrı ----------
    async def run_actor(
        self,
        actor_id: str,
        run_input: dict,
        timeout: float = 120,
        memory_mb: int = 1024,
        max_items: int | None = None,
    ) -> list[dict]:
        """Actor'u senkron çalıştırır, dataset item'larını döndürür.

        Kredi biten token'ı işaretler ve aynı isteği sıradaki token'la tekrarlar.
        """
        if not self.states:
            raise AllTokensExhausted("no_apify_tokens")
        act = actor_id.replace("/", "~")
        params = {"timeout": int(timeout), "memory": memory_mb}
        if max_items:
            params["maxItems"] = max_items

        tried: list[str] = []
        while True:
            async with self._lock:
                candidates = [s for s in self.ordered() if s.token not in tried]
            if not candidates:
                raise AllTokensExhausted(
                    "all_tokens_exhausted:" + ",".join(s.label for s in self.states)
                )
            s = candidates[0]
            tried.append(s.token)

            for attempt in range(2):  # 429'da aynı token'la bir kez daha dene
                try:
                    r = await self._http().post(
                        f"{API}/acts/{act}/run-sync-get-dataset-items",
                        params=params,
                        json=run_input,
                        headers={"Authorization": f"Bearer {s.token}"},
                        timeout=timeout + 15,
                    )
                except httpx.TimeoutException:
                    raise ApifyError("timeout")
                except httpx.HTTPError as e:
                    raise ApifyError(f"network:{type(e).__name__}")

                if r.status_code in (200, 201):
                    items = r.json()
                    return items if isinstance(items, list) else [items]

                body = r.text[:500]
                if r.status_code == 429 and attempt == 0:
                    await asyncio.sleep(self.backoff_base)
                    continue
                if r.status_code == 429:
                    s.last_error = "rate_limited"
                    break  # sıradaki token
                if r.status_code == 401:
                    s.invalid, s.last_error = True, "invalid_token"
                    log.warning("Apify token %s geçersiz, sıradakine geçiliyor", s.label)
                    break
                if _is_exhausted(r.status_code, body):
                    s.exhausted, s.last_error = True, "credits_exhausted"
                    log.warning("Apify token %s kredisi bitti, sıradakine geçiliyor", s.label)
                    break
                # Token'la ilgisi olmayan hata (geçersiz input, actor çöktü): başka token'ı yakma
                raise ApifyError(f"http_{r.status_code}:{body[:200]}", r.status_code)

    def health(self) -> list[dict]:
        return [s.public() for s in self.states]

    async def aclose(self):
        if self._client:
            await self._client.aclose()
