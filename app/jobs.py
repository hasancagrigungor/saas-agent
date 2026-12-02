"""Arka plan işleri: kit üretimi dakikalar sürer (özellikle video), istek beklemez.

- POST /api/jobs -> iş başlar, id döner
- GET /api/jobs/{id}?since=N -> durum + yeni ilerleme olayları + (hazırsa) sonuç
- Sonuç data/kits.db'ye yazılır: /kit/{id} linki sunucu yeniden başlasa da çalışır.

Durumlar: running -> text_ready (metin kiti hazır, medya sürüyor) -> done | failed
Kişisel veri saklanmaz: yorumlar zaten isimsiz ve e-posta/telefon temizlenmiş halde.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

log = logging.getLogger(__name__)

DB = Path(os.environ.get("KITS_DB_PATH", "data/kits.db"))
MAX_EVENTS = 400


@dataclass
class Job:
    id: str
    url: str
    status: str = "running"
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    events: list = field(default_factory=list)
    result: dict | None = None
    error: str | None = None

    def public(self, since: int = 0) -> dict:
        return {
            "id": self.id, "url": self.url, "status": self.status, "error": self.error,
            "created_at": self.created_at, "updated_at": self.updated_at,
            "elapsed_s": round((self.updated_at if self.status in ("done", "failed") else time.time()) - self.created_at, 1),
            "events": self.events[since:], "next": len(self.events), "result": self.result,
        }


class JobStore:
    def __init__(self, db: Path = DB):
        self.db = db
        self.jobs: dict[str, Job] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self._init()

    def _con(self) -> sqlite3.Connection:
        self.db.parent.mkdir(parents=True, exist_ok=True)
        return sqlite3.connect(self.db)

    def _init(self):
        with self._con() as con:
            con.execute("""CREATE TABLE IF NOT EXISTS kits (
                id TEXT PRIMARY KEY, url TEXT, status TEXT, error TEXT,
                created_at REAL, updated_at REAL, events TEXT, result TEXT)""")

    def _save(self, job: Job):
        job.updated_at = time.time()
        with self._con() as con:
            con.execute(
                "INSERT OR REPLACE INTO kits VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (job.id, job.url, job.status, job.error, job.created_at, job.updated_at,
                 json.dumps(job.events, ensure_ascii=False), json.dumps(job.result, ensure_ascii=False)),
            )

    def get(self, job_id: str) -> Job | None:
        if job_id in self.jobs:
            return self.jobs[job_id]
        with self._con() as con:
            row = con.execute("SELECT id, url, status, error, created_at, updated_at, events, result FROM kits WHERE id = ?",
                              (job_id,)).fetchone()
        if not row:
            return None
        job = Job(id=row[0], url=row[1], status=row[2], error=row[3], created_at=row[4], updated_at=row[5],
                  events=json.loads(row[6] or "[]"), result=json.loads(row[7]) if row[7] else None)
        if job.status in ("running", "text_ready"):
            # Sunucu iş sürerken yeniden başlamış: yarım kaldı
            job.status, job.error = "failed", "Sunucu yeniden başladı, iş yarıda kaldı."
        return job

    def recent(self, limit: int = 20) -> list[dict]:
        """Kenar çubuğu için: ürün adı, küçük görsel ve fiyat sonuç JSON'undan okunur."""
        with self._con() as con:
            rows = con.execute(
                """SELECT id, url, status, created_at,
                          json_extract(result, '$.product.name'), json_extract(result, '$.media.source_image'),
                          json_extract(result, '$.price_position.this'), json_extract(result, '$.product.price')
                   FROM kits ORDER BY created_at DESC LIMIT ?""", (limit,)).fetchall()
        out = []
        for r in rows:
            status = r[2]
            if status in ("running", "text_ready") and r[0] not in self.jobs:
                status = "failed"  # sunucu yeniden başlamış, yarım kalmış
            elif r[0] in self.jobs:
                status = self.jobs[r[0]].status
            host = (urlparse(r[1]).hostname or "").removeprefix("www.")
            out.append({"id": r[0], "url": r[1], "status": status, "created_at": r[3], "name": r[4],
                        "image": r[5], "price": r[6] or r[7], "site": host})
        return out

    def purge_influencer_people(self) -> int:
        """Kayıtlı sonuçlardan influencer kişi verisini (kullanıcı adı listeleri, öneriler) siler."""
        n = 0
        with self._con() as con:
            rows = con.execute("SELECT id, result FROM kits WHERE result LIKE '%\"influencers\"%'").fetchall()
            for kit_id, raw in rows:
                try:
                    r = json.loads(raw)
                except (TypeError, ValueError):
                    continue
                inf = r.get("influencers") if isinstance(r, dict) else None
                if isinstance(inf, dict) and ("influencers" in inf or (inf.get("plan") or {}).get("recommendations")):
                    inf.pop("influencers", None)
                    if isinstance(inf.get("plan"), dict):
                        inf["plan"].pop("recommendations", None)
                    con.execute("UPDATE kits SET result = ? WHERE id = ?", (json.dumps(r, ensure_ascii=False), kit_id))
                    n += 1
        return n

    def usage(self, limit: int = 30) -> dict:
        """Hesabım > Kullanım: kit sayıları, ortalama süre, Wiro maliyeti, son kitler."""
        with self._con() as con:
            rows = con.execute(
                """SELECT id, url, status, created_at, json_extract(result, '$.finished_at'),
                          json_extract(result, '$.product.name'), json_extract(result, '$.wiro_spent_usd')
                   FROM kits WHERE id != 'demo' ORDER BY created_at DESC""").fetchall()
        month_start = time.mktime(time.localtime()[:2] + (1, 0, 0, 0, 0, 0, -1))
        kits = []
        for r in rows:
            status = self.jobs[r[0]].status if r[0] in self.jobs else (
                "failed" if r[2] in ("running", "text_ready") else r[2])
            kits.append({"id": r[0], "url": r[1], "status": status, "created_at": r[3],
                         "seconds": (r[4] - r[3]) if status == "done" and r[4] else None,
                         "name": r[5], "wiro_usd": r[6]})
        done = [k for k in kits if k["status"] == "done"]
        secs = [k["seconds"] for k in done if k["seconds"]]
        return {
            "total": len(kits), "done": len(done), "failed": sum(k["status"] == "failed" for k in kits),
            "avg_seconds": sum(secs) / len(secs) if secs else None,
            "wiro_usd": round(sum(k["wiro_usd"] or 0 for k in kits), 4),
            "this_month": sum(k["created_at"] >= month_start for k in kits),
            "kits": kits[:limit],
        }

    def start(self, svc, url: str, runner) -> Job:
        """runner(svc, url, emit, on_text_ready) -> sonuç dict (pipeline.build_kit)."""
        job = Job(id=secrets.token_urlsafe(6), url=url)
        self.jobs[job.id] = job
        self._save(job)

        def emit(stage: str, detail: dict):
            job.events.append({"stage": stage, **detail})
            if len(job.events) > MAX_EVENTS:
                del job.events[: len(job.events) - MAX_EVENTS]
            job.updated_at = time.time()

        def on_text_ready(result: dict):
            job.result = result
            job.status = "text_ready"
            self._save(job)

        async def run():
            try:
                result = await runner(svc, url, emit=emit, on_text_ready=on_text_ready)
                if isinstance(result, dict):
                    result["finished_at"] = time.time()  # süre: sonradan yapılan tasarım kayıtlarından etkilenmesin
                job.result = result
                if not result.get("ok"):
                    job.status, job.error = "failed", "Ürün sayfası çekilemedi."
                else:
                    job.status = "done"
            except Exception as e:
                log.exception("job %s failed", job.id)
                job.status, job.error = "failed", f"{type(e).__name__}: {e}"
            finally:
                emit("job_end", {"status": job.status})
                self._save(job)
                self.tasks.pop(job.id, None)

        self.tasks[job.id] = asyncio.create_task(run())
        return job

    async def shutdown(self):
        for t in list(self.tasks.values()):
            t.cancel()
