"""Müşteri API anahtarları (Satış Kiti API'sini kullananlar için; sağlayıcı anahtarlarından ayrı).

Anahtarın kendisi saklanmaz, sadece SHA-256 özeti. Oluşturulduğunda bir kez gösterilir.

  python -m app.apikeys create --name acme [--rate 60]
  python -m app.apikeys list
  python -m app.apikeys revoke <id>
"""
from __future__ import annotations

import argparse
import hashlib
import os
import secrets
import sqlite3
import sys
import time
from dataclasses import dataclass
from pathlib import Path

PREFIX = "sk_live_"


def _db() -> Path:
    # Varsayılan: kits.db ile aynı klasör (sunucuda /var/lib/produck, kalıcı)
    default = Path(os.environ.get("KITS_DB_PATH", "data/kits.db")).parent / "apikeys.db"
    return Path(os.environ.get("API_KEYS_DB_PATH", default))


@dataclass
class Client:
    id: str
    name: str
    rate_per_hour: int


def _con(db: Path | None = None) -> sqlite3.Connection:
    db = db or _db()
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db)
    con.execute("""CREATE TABLE IF NOT EXISTS clients (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, key_hash TEXT UNIQUE NOT NULL, last4 TEXT,
        rate_per_hour INTEGER NOT NULL, created_at REAL NOT NULL, revoked_at REAL)""")
    con.execute("""CREATE TABLE IF NOT EXISTS client_kits (
        client_id TEXT NOT NULL, kit_id TEXT NOT NULL, created_at REAL NOT NULL,
        PRIMARY KEY (client_id, kit_id))""")
    try:
        os.chmod(db, 0o600)
    except OSError:
        pass
    return con


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def create(name: str, rate_per_hour: int = 60) -> tuple[Client, str]:
    key = PREFIX + secrets.token_urlsafe(24)
    c = Client(id="cl_" + secrets.token_hex(4), name=name.strip() or "isimsiz", rate_per_hour=rate_per_hour)
    with _con() as con:
        con.execute("INSERT INTO clients VALUES (?, ?, ?, ?, ?, ?, NULL)",
                    (c.id, c.name, _hash(key), key[-4:], rate_per_hour, time.time()))
    return c, key


def verify(key: str) -> Client | None:
    if not key or not key.startswith(PREFIX):
        return None
    with _con() as con:
        row = con.execute("SELECT id, name, rate_per_hour FROM clients WHERE key_hash = ? AND revoked_at IS NULL",
                          (_hash(key),)).fetchone()
    return Client(*row) if row else None


def revoke(client_id: str) -> bool:
    with _con() as con:
        return con.execute("UPDATE clients SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                           (time.time(), client_id)).rowcount > 0


def list_clients() -> list[dict]:
    with _con() as con:
        rows = con.execute("SELECT id, name, last4, rate_per_hour, created_at, revoked_at FROM clients "
                           "ORDER BY created_at").fetchall()
    return [{"id": r[0], "name": r[1], "key": f"{PREFIX}…{r[2]}", "rate_per_hour": r[3],
             "created_at": r[4], "revoked": bool(r[5])} for r in rows]


def add_kit(client_id: str, kit_id: str) -> None:
    with _con() as con:
        con.execute("INSERT OR IGNORE INTO client_kits VALUES (?, ?, ?)", (client_id, kit_id, time.time()))


def kits_of(client_id: str, limit: int = 20) -> list[str]:
    with _con() as con:
        rows = con.execute("SELECT kit_id FROM client_kits WHERE client_id = ? ORDER BY created_at DESC LIMIT ?",
                           (client_id, limit)).fetchall()
    return [r[0] for r in rows]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.apikeys")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create")
    c.add_argument("--name", required=True)
    c.add_argument("--rate", type=int, default=60, help="saatlik kit limiti")
    sub.add_parser("list")
    r = sub.add_parser("revoke")
    r.add_argument("id")
    a = p.parse_args(argv)
    if a.cmd == "create":
        client, key = create(a.name, a.rate)
        print(f"{client.id} ({client.name}) oluşturuldu. Anahtar (bir daha gösterilmez):\n\n  {key}\n")
    elif a.cmd == "list":
        for row in list_clients():
            print(f"  {row['id']}  {row['name']:<16} {row['key']}  {row['rate_per_hour']}/saat"
                  f"{'  (iptal)' if row['revoked'] else ''}")
    elif a.cmd == "revoke":
        if not revoke(a.id):
            print("Bulunamadı ya da zaten iptal.", file=sys.stderr)
            return 1
        print("İptal edildi.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
