"""API anahtarları SQLite'ta (data/keys.db, git'e girmez). .env gerekmez.

Anahtarlar sadece sunucuda okunur; hiçbir uç noktası değerleri döndürmez
(health sadece "tanımlı mı" ve son 4 haneyi gösterir).

Çok değerli anahtarlar (APIFY_TOKENS) birden fazla satır olarak tutulur,
uygulamaya virgülle birleştirilmiş verilir.
"""
from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

DEFAULT_DB = Path(os.environ.get("KEYSTORE_PATH", "data/keys.db"))

# Anahtar adı -> Settings alanı
KNOWN_KEYS = {
    "SCRAPEDO_TOKEN": "scrapedo_token",
    "APIFY_TOKENS": "apify_tokens",
    "WIRO_API_KEY": "wiro_api_key",
    "WIRO_API_SECRET": "wiro_api_secret",
    "FAL_KEY": "fal_key",
    "GEMINI_API_KEY": "gemini_api_key",
}
MULTI_VALUE = {"APIFY_TOKENS"}


def _connect(db: Path) -> sqlite3.Connection:
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db)
    con.execute(
        """CREATE TABLE IF NOT EXISTS api_keys (
               name TEXT NOT NULL,
               value TEXT NOT NULL,
               label TEXT DEFAULT '',
               created_at REAL NOT NULL,
               PRIMARY KEY (name, value)
           )"""
    )
    try:
        os.chmod(db, 0o600)  # sadece sahibi okuyabilsin
    except OSError:
        pass
    return con


def _check_name(name: str) -> str:
    name = name.strip().upper()
    if name not in KNOWN_KEYS:
        raise ValueError(f"Bilinmeyen anahtar: {name}. Geçerli: {', '.join(KNOWN_KEYS)}")
    return name


def set_key(name: str, value: str, label: str = "", db: Path = DEFAULT_DB) -> None:
    """Tek değerli anahtarı yazar (eskisini siler). Çok değerlide ekleme yapar."""
    name, value = _check_name(name), value.strip()
    if not value:
        raise ValueError("Boş değer")
    with _connect(db) as con:
        dup = con.execute("SELECT name FROM api_keys WHERE value = ? AND name != ?", (value, name)).fetchone()
        if dup:
            raise ValueError(f"Bu değer zaten {dup[0]} olarak kayıtlı. Panoda eski key duruyor, doğru key'i kopyalayın.")
        if name not in MULTI_VALUE:
            con.execute("DELETE FROM api_keys WHERE name = ?", (name,))
        con.execute(
            "INSERT OR REPLACE INTO api_keys (name, value, label, created_at) VALUES (?, ?, ?, ?)",
            (name, value, label, time.time()),
        )


def remove_key(name: str, suffix: str | None = None, db: Path = DEFAULT_DB) -> int:
    """Anahtarı siler. suffix verilirse sadece o son 4 haneyle biten değer silinir."""
    name = _check_name(name)
    with _connect(db) as con:
        rows = con.execute("SELECT value FROM api_keys WHERE name = ?", (name,)).fetchall()
        targets = [v for (v,) in rows if suffix is None or v.endswith(suffix)]
        con.executemany("DELETE FROM api_keys WHERE name = ? AND value = ?", [(name, v) for v in targets])
        return len(targets)


def load(db: Path = DEFAULT_DB) -> dict[str, str]:
    """Settings alan adı -> değer. Veritabanı yoksa boş döner."""
    if not db.exists():
        return {}
    with _connect(db) as con:
        rows = con.execute("SELECT name, value FROM api_keys ORDER BY created_at").fetchall()
    out: dict[str, list[str]] = {}
    for name, value in rows:
        if name in KNOWN_KEYS:
            out.setdefault(KNOWN_KEYS[name], []).append(value)
    return {field: ",".join(vals) for field, vals in out.items()}


def masked(db: Path = DEFAULT_DB) -> list[dict]:
    if not db.exists():
        return []
    with _connect(db) as con:
        rows = con.execute("SELECT name, value, label, created_at FROM api_keys ORDER BY name, created_at").fetchall()
    return [{"name": n, "value": f"…{v[-4:]}" if len(v) > 8 else "…", "label": l,
             "added": time.strftime("%H:%M %d.%m", time.localtime(c))} for n, v, l, c in rows]
