"""Kit sohbeti: kullanıcı, toplanmış kit verisi üzerinden yeni sorular sorar (Wiro cevaplar).

- Bağlam sadece o kitin canlı toplanmış verisi: pazar, rakipler, yorumlar, sorular, içgörüler, metin.
- Model veride olmayanı uydurmaz; kaynak verirken kitteki linkleri kullanır.
- Mesajlar data/kits.db içindeki chats tablosunda saklanır (kit linkini açan herkes görür).
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path

from .wiro.client import WiroClient, WiroError

MAX_HISTORY = 12
MAX_REVIEWS = 80

SYSTEM = """Sen Produck'ın e-ticaret asistanısın. Pazaryerinde satış yapan bir satıcıyla konuşuyorsun.
Sana bir ürünün CANLI toplanmış verisi (KİT VERİSİ) veriliyor. Kurallar:
- Sadece bu veriye dayan. Veride olmayan fiyat, özellik, rakam ya da yorum UYDURMA; yoksa "veride yok" de.
- Kaynak gösterirken veride geçen linkleri kullan (markdown link biçiminde).
- Türkçe, kısa ve uygulanabilir yaz. İstenirse yeni başlık, açıklama, kampanya metni, sosyal medya
  gönderisi, müşteri cevabı gibi metinler üret; bunlarda üründe olmayan özellik vaat etme.
- Satıcının yaptığı veride TEYİT EDİLMEMİŞ hizmetleri (özel paketleme, hızlı/ücretsiz kargo, ek garanti,
  iade kolaylığı, indirim) metne VARMIŞ gibi yazma. Gerekirse "[satıcı X yapıyorsa ekleyin]" diye köşeli
  parantezle öneri olarak belirt.
- Ürün rengini isimden değil, veriden emin değilsen yazma.
- Yorum sahiplerinin kimliğine dair hiçbir şey yazma."""


def _clip(s, n):
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def build_context(kit: dict) -> str:
    """Kit verisinin modele gidecek sıkıştırılmış hali."""
    i = kit.get("insights") or {}
    ctx = {
        "urun": {k: (kit.get("product") or {}).get(k) for k in ("name", "brand", "price", "rating", "review_count")},
        "kategori": kit.get("category"),
        "fiyat_konumu": kit.get("price_position"),
        "pazar": [{k: m.get(k) for k in ("site", "seller", "price", "in_stock", "url")} for m in kit.get("market") or []],
        "rakipler": [{k: c.get(k) for k in ("name", "price", "why_compared", "advantage", "disadvantage", "url")}
                     for c in kit.get("competitors") or []],
        "ozet": i.get("summary"),
        "pazar_yorumu": i.get("market_insight"),
        "ovulenler": [{k: x.get(k) for k in ("title", "detail", "mentions", "source_urls")} for x in i.get("praises") or []],
        "sikayetler": [{k: x.get(k) for k in ("title", "detail", "mentions", "copy_fix", "source_urls")}
                       for x in i.get("complaints") or []],
        "sorular": [{k: q.get(k) for k in ("question", "answer", "answer_basis")} for q in i.get("pre_purchase_questions") or []],
        "satis_metni": i.get("copy"),
        "yorumlar": [{"metin": _clip(r.get("text"), 300), "puan": r.get("rating"), "kaynak": r.get("source_url")}
                     for r in (kit.get("reviews") or [])[:MAX_REVIEWS]],
        "soru_cevaplar": [{"soru": _clip(q.get("question"), 200), "cevap": _clip(q.get("answer"), 200)}
                          for q in kit.get("questions") or []],
        "web_kaynaklari": [{k: v.get(k) for k in ("site", "kind", "topic", "url")} for v in kit.get("voice_sources") or []],
    }
    return json.dumps(ctx, ensure_ascii=False)


class ChatStore:
    def __init__(self, db: Path | None = None):
        self.db = db or Path(os.environ.get("KITS_DB_PATH", "data/kits.db"))
        self.db.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db) as con:
            con.execute("""CREATE TABLE IF NOT EXISTS chats (
                id INTEGER PRIMARY KEY AUTOINCREMENT, kit_id TEXT, role TEXT, content TEXT, ts REAL)""")

    def list(self, kit_id: str) -> list[dict]:
        with sqlite3.connect(self.db) as con:
            rows = con.execute("SELECT role, content, ts FROM chats WHERE kit_id = ? ORDER BY id", (kit_id,)).fetchall()
        return [{"role": r, "content": c, "ts": t} for r, c, t in rows]

    def add(self, kit_id: str, role: str, content: str) -> None:
        with sqlite3.connect(self.db) as con:
            con.execute("INSERT INTO chats (kit_id, role, content, ts) VALUES (?, ?, ?, ?)",
                        (kit_id, role, content, time.time()))


async def answer(wiro: WiroClient, kit: dict, history: list[dict], question: str,
                 model: str = "google/gemini-3-8-flash") -> tuple[str | None, str | None]:
    lines = [f"KİT VERİSİ:\n{build_context(kit)}", "", "ÖNCEKİ KONUŞMA:"]
    for m in history[-MAX_HISTORY:]:
        lines.append(f"{'Satıcı' if m['role'] == 'user' else 'Asistan'}: {_clip(m['content'], 1500)}")
    lines += ["", f"Satıcı: {question}", "Asistan:"]
    try:
        res = await wiro.llm(model, "\n".join(lines), system=SYSTEM, thinking="low", timeout=90)
    except WiroError as e:
        return None, f"wiro:{e.reason}"
    text = (res.text or "").strip()
    return (text or None), (None if text else "empty_answer")
