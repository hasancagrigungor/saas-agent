"""Wiro ile yapılandırılmış çıkarım: sayfa metninden fiyat, stok, yorum, soru-cevap.

- Birden çok sayfa TEK Wiro çağrısında işlenir (Wiro eşzamanlılık limiti: $10 başına 1 görev).
- JSON-LD'den okunan değerler ipucu olarak verilir; fiyat çelişirse JSON-LD kazanır
  (deterministik ve sayfanın kendi beyanı), fark işaretlenir.
- KVKK: yorum sahibinin adı/profili istenmez; metindeki e-posta/telefon silinir.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from ..wiro.client import WiroClient, WiroError
from .structured import extract_product, simplify_text

log = logging.getLogger(__name__)

NUM = {"type": ["number", "null"]}
STR = {"type": ["string", "null"]}
BOOL = {"type": ["boolean", "null"]}

PAGE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["pages"],
    "properties": {
        "pages": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "page_id", "is_product_page", "same_product", "product_name", "price", "old_price",
                    "currency", "in_stock", "seller", "shipping", "rating", "review_count", "reviews", "questions",
                ],
                "properties": {
                    "page_id": {"type": "integer"},
                    "is_product_page": {"type": "boolean"},
                    "same_product": {"type": "string", "enum": ["yes", "no", "unsure"]},
                    "product_name": STR,
                    "price": NUM,
                    "old_price": NUM,
                    "currency": STR,
                    "in_stock": BOOL,
                    "seller": STR,
                    "shipping": STR,
                    "rating": NUM,
                    "review_count": NUM,
                    "reviews": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["text", "rating", "date"],
                            "properties": {"text": {"type": "string"}, "rating": NUM, "date": STR},
                        },
                    },
                    "questions": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["question", "answer"],
                            "properties": {"question": {"type": "string"}, "answer": STR},
                        },
                    },
                },
            },
        }
    },
}

SYSTEM = """Sen bir e-ticaret veri çıkarım motorusun. Sana ham sayfa metinleri veriliyor.
Her sayfa için SADECE metinde açıkça yazan bilgiyi çıkar; tahmin etme, bilmiyorsan null yaz.
- price: ürünün şu anki satış fiyatı (sepette indirim değil, sayfada görünen güncel fiyat), sayı olarak (1.299,90 TL -> 1299.9).
- old_price: üstü çizili eski fiyat varsa.
- in_stock: "tükendi", "stokta yok", "gelince haber ver" -> false; sepete ekle aktifse -> true.
- same_product: sayfadaki ürün, referans ürünle aynı model VE aynı varyant mı?
- reviews: en fazla 15 müşteri yorumu, metni kısaltmadan. Yorum yapan kişinin adını, kullanıcı adını,
  profilini ASLA yazma (KVKK). Satıcı cevaplarını yorum sayma.
- questions: ürün soru-cevap bölümündeki en fazla 10 soru ve satıcı cevabı (kişi adı yazma).
- Sayfa captcha/hata sayfasıysa is_product_page=false.
Cevabın yalnızca istenen JSON olsun."""

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_PHONE = re.compile(r"(?:\+?90[\s-]?)?\(?0?5\d{2}\)?[\s-]?\d{3}[\s-]?\d{2}[\s-]?\d{2}")


def scrub(text: str | None) -> str | None:
    if not text:
        return text
    return _PHONE.sub("[telefon]", _EMAIL.sub("[e-posta]", text)).strip()


@dataclass
class PageInput:
    url: str
    html: str
    via: str = ""
    role: str = "offer"  # origin | offer | reviews


@dataclass
class PageData:
    url: str
    via: str
    role: str
    extracted_by: str  # wiro | structured
    is_product_page: bool = True
    same_product: str = "unsure"
    product_name: str | None = None
    price: float | None = None
    old_price: float | None = None
    currency: str | None = None
    in_stock: bool | None = None
    seller: str | None = None
    shipping: str | None = None
    rating: float | None = None
    review_count: float | None = None
    reviews: list = field(default_factory=list)
    questions: list = field(default_factory=list)
    price_source: str | None = None  # jsonld | wiro
    price_conflict: dict | None = None

    def to_dict(self) -> dict:
        return dict(self.__dict__)


def _page_block(i: int, p: PageInput, structured: dict, budget: int) -> str:
    hints = {k: structured.get(k) for k in ("name", "price", "currency", "in_stock", "rating", "review_count")
             if structured.get(k) is not None}
    return (
        f"=== SAYFA page_id={i} ===\nURL: {p.url}\n"
        f"Yapılandırılmış veri ipucu (JSON-LD): {hints or 'yok'}\n"
        f"METİN:\n{simplify_text(p.html, budget)}\n"
    )


def _fallback(p: PageInput, s: dict) -> PageData:
    return PageData(
        url=p.url, via=p.via, role=p.role, extracted_by="structured",
        product_name=s.get("name"), price=s.get("price"), currency=s.get("currency"),
        in_stock=s.get("in_stock"), rating=s.get("rating"), review_count=s.get("review_count"),
        price_source="jsonld" if s.get("price") is not None else None,
    )


def _merge(p: PageInput, s: dict, w: dict) -> PageData:
    d = PageData(url=p.url, via=p.via, role=p.role, extracted_by="wiro")
    for k in ("is_product_page", "same_product", "product_name", "price", "old_price", "currency",
              "in_stock", "seller", "shipping", "rating", "review_count"):
        if w.get(k) is not None:
            setattr(d, k, w[k])
    d.reviews = [
        {"text": scrub(r.get("text")), "rating": r.get("rating"), "date": r.get("date")}
        for r in (w.get("reviews") or []) if isinstance(r, dict) and (r.get("text") or "").strip()
    ]
    d.questions = [
        {"question": scrub(q.get("question")), "answer": scrub(q.get("answer"))}
        for q in (w.get("questions") or []) if isinstance(q, dict) and (q.get("question") or "").strip()
    ]
    # Fiyat: JSON-LD sayfanın kendi beyanı, LLM'den önce gelir
    jp, wp = s.get("price"), w.get("price")
    if jp is not None:
        d.price, d.price_source = jp, "jsonld"
        d.currency = s.get("currency") or d.currency
        if wp is not None and abs(wp - jp) / max(jp, 1) > 0.02:
            d.price_conflict = {"jsonld": jp, "wiro": wp}
    elif wp is not None:
        d.price_source = "wiro"
    if d.in_stock is None:
        d.in_stock = s.get("in_stock")
    for k in ("rating", "review_count"):
        if getattr(d, k) is None:
            setattr(d, k, s.get(k))
    d.currency = d.currency or ("TRY" if d.price is not None else None)
    if d.currency in ("TL", "₺"):
        d.currency = "TRY"
    return d


async def extract_pages(
    wiro: WiroClient,
    pages: list[PageInput],
    reference: dict,
    model: str = "google/gemini-3-8-flash",
    chars_per_page: int = 18000,
    timeout: float = 150,
) -> tuple[list[PageData], str | None]:
    """Tüm sayfaları tek Wiro çağrısında çıkarır. Döner: (sonuçlar, hata ya da None).

    Wiro başarısız olursa JSON-LD ile doldurulmuş sonuçlar döner, ajan çökmez.
    """
    structured = [extract_product(p.html) for p in pages]
    if not pages:
        return [], None
    if not wiro.enabled:
        return [_fallback(p, s) for p, s in zip(pages, structured)], "no_wiro_key"

    ref = ", ".join(f"{k}={reference.get(k)}" for k in ("name", "brand", "sku", "gtin") if reference.get(k))
    prompt = (
        f"Referans ürün: {ref or 'bilinmiyor'}\n"
        f"{len(pages)} sayfa var. Her biri için bir nesne döndür, page_id'leri koru.\n\n"
        + "\n".join(_page_block(i, p, s, chars_per_page) for i, (p, s) in enumerate(zip(pages, structured)))
    )

    async def call(with_schema: bool):
        return await wiro.llm(
            model, prompt, system=SYSTEM, schema=PAGE_SCHEMA if with_schema else None,
            schema_name="pages", thinking="low", timeout=timeout,
        )

    try:
        try:
            res = await call(True)
        except WiroError as e:
            # Model bu şemayı kabul etmezse şemasız dene, JSON'u metinden ayıkla
            if e.code in (96, 97, 93, 92) or "unauthorized" in e.reason or e.reason == "timeout":
                raise
            log.warning("Wiro şemalı çağrı başarısız (%s), şemasız deneniyor", e.reason)
            res = await call(False)
    except WiroError as e:
        return [_fallback(p, s) for p, s in zip(pages, structured)], f"wiro:{e.reason}"

    data = res.json()
    items = data.get("pages") if isinstance(data, dict) else data if isinstance(data, list) else None
    if not isinstance(items, list):
        return [_fallback(p, s) for p, s in zip(pages, structured)], "wiro:unparseable_output"

    by_id = {it.get("page_id"): it for it in items if isinstance(it, dict)}
    out = []
    for i, (p, s) in enumerate(zip(pages, structured)):
        w = by_id.get(i)
        out.append(_merge(p, s, w) if w else _fallback(p, s))
    return out, None
