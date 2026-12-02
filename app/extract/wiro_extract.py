"""Wiro ile yapılandırılmış çıkarım: sayfa metninden fiyat, stok, yorum, soru-cevap.

- Birden çok sayfa TEK Wiro çağrısında işlenir (Wiro eşzamanlılık limiti: $10 başına 1 görev).
- JSON-LD'den okunan değerler ipucu olarak verilir; fiyat çelişirse JSON-LD kazanır
  (deterministik ve sayfanın kendi beyanı), fark işaretlenir.
- KVKK: yorum sahibinin adı/profili istenmez; metindeki e-posta/telefon silinir.
"""
from __future__ import annotations

import asyncio
import logging
import re
from urllib.parse import urljoin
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
                    "listings",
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
                    "listings": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["title", "seller", "price", "seller_count", "url", "matches_target"],
                            "properties": {
                                "title": {"type": "string"}, "seller": STR, "price": NUM, "seller_count": NUM, "url": STR,
                                "matches_target": {"type": "string", "enum": ["yes", "no", "unsure"]},
                            },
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
- reviews: ürün sayfalarında en fazla 25, yorum/soru sayfalarında (URL'de "yorum" geçen) en fazla 60 müşteri
  yorumu, metni kısaltmadan; olumlu ve olumsuz yorumları dengeli seç; rating yıldız sayısı (1-5).
- questions: soru-cevap sayfalarında ("saticiya-sor") en fazla 30 soru ve satıcı cevabı. Yorum yapan kişinin adını, kullanıcı adını,
  profilini ASLA yazma (KVKK). Satıcı cevaplarını yorum sayma.
- questions: ürün soru-cevap bölümündeki en fazla 10 soru ve satıcı cevabı (kişi adı yazma).
- listings: SADECE arama/karşılaştırma sayfalarında (ör. Akakçe arama): en fazla 8 ürün kartı;
  price = kartta görünen en düşük fiyat, seller_count = "X satıcı" yazıyorsa X, url = karttaki link.
  matches_target: kart, sayfa için verilen "aranan ürün" ile aynı model mi?
- Fiyat karşılaştırma ÜRÜN sayfasında (Akakçe "en-ucuz-...-fiyati"): listings = "Tüm Fiyatlar" bölümündeki
  satıcı teklifleri (en ucuzdan başlayarak en fazla 10; "Piyasa fiyatları" özetini değil, tek tek satıcıları al);
  title = "satıcı adı · mağaza" (ör. "DIGITALMARKT · Hepsiburada"), price = teklif fiyatı, seller_count = null,
  matches_target = yes. same_product bu sayfadaki ürünün referansla aynı model olup olmadığıdır.
- Pazaryeri ARAMA sayfalarında (Trendyol/Hepsiburada/Amazon/n11 "ara", "sr", "/s?k="): listings = ürün kartları
  (en fazla 15), seller = kartta görünen satıcı/mağaza adı (yoksa null), matches_target = aranan ürünle aynı model+varyant mı.
- listings'te seller: Akakçe tekliflerinde satıcı adı ve mağaza ("DIGITALMARKT · Hepsiburada").
- Normal ürün sayfalarında listings boş.
- Forum/şikâyet sayfalarında (Ekşi, Şikayetvar) sadece referans ürün ya da markası hakkındaki girdileri
  reviews'a al; konu alakasızsa (başka bir "Stanley" gibi) reviews boş kalsın.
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
    role: str = "offer"  # origin | offer | reviews | voice | market_search | competitor
    target: str = ""  # arama sayfalarında aranan ürün (listings eşleşmesi için)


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
    listings: list = field(default_factory=list)
    target: str = ""
    price_source: str | None = None  # jsonld | wiro
    price_conflict: dict | None = None

    def to_dict(self) -> dict:
        return dict(self.__dict__)


def _page_text(p: PageInput, budget: int) -> str:
    text = simplify_text(p.html, 400000)
    if p.role == "market_offers":
        # Akakçe ürün sayfası: satıcı listesi "Tüm Fiyatlar" başlığından sonra; üstteki menü metni bütçeyi yemesin
        i = text.find("Tüm Fiyatlar")
        if i > 0:
            text = text[i:]
    return text[:budget]


def _page_block(i: int, p: PageInput, structured: dict, budget: int) -> str:
    hints = {k: structured.get(k) for k in ("name", "price", "currency", "in_stock", "rating", "review_count")
             if structured.get(k) is not None}
    target = f"Aranan ürün: {p.target}\n" if p.target else ""
    return (
        f"=== SAYFA page_id={i} ===\nURL: {p.url}\n{target}"
        f"Yapılandırılmış veri ipucu (JSON-LD): {hints or 'yok'}\n"
        f"METİN:\n{_page_text(p, budget)}\n"
    )


def _budget(p: PageInput, default: int) -> int:
    """Yorum içeren sayfalara daha çok, arama/rakip sayfalarına daha az metin (hız ve maliyet)."""
    return {"origin": default, "reviews": 60000, "voice": 9000, "market_offers": 22000,
            "market_search": 6000, "mp_search": 14000, "competitor": 4000, "offer": 7000}.get(p.role, default)


def _fallback(p: PageInput, s: dict) -> PageData:
    return PageData(
        url=p.url, via=p.via, role=p.role, extracted_by="structured", target=p.target,
        product_name=s.get("name"), price=s.get("price"), currency=s.get("currency"),
        in_stock=s.get("in_stock"), rating=s.get("rating"), review_count=s.get("review_count"),
        price_source="jsonld" if s.get("price") is not None else None,
    )


def _merge(p: PageInput, s: dict, w: dict) -> PageData:
    d = PageData(url=p.url, via=p.via, role=p.role, extracted_by="wiro", target=p.target)
    d.listings = [
        {**l, "url": urljoin(p.url, l["url"]) if l.get("url") else None}
        for l in (w.get("listings") or []) if isinstance(l, dict) and l.get("title")
    ]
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


# Paralel çıkarım grupları: her grup ayrı Wiro çağrısı (eşzamanlılık bakiyeye bağlı)
GROUPS = (
    ("origin", "reviews", "offer", "market_search", "market_offers"),
    ("voice",),
    ("competitor",),
    ("mp_search",),
)


async def _extract_batch(wiro, ids, pages, structured, ref, model, chars_per_page, timeout):
    prompt = (
        f"Referans ürün: {ref or 'bilinmiyor'}\n"
        f"{len(ids)} sayfa var. Her biri için bir nesne döndür, page_id'leri koru.\n\n"
        + "\n".join(_page_block(i, pages[i], structured[i], _budget(pages[i], chars_per_page)) for i in ids)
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
        return {}, f"wiro:{e.reason}"
    data = res.json()
    items = data.get("pages") if isinstance(data, dict) else data if isinstance(data, list) else None
    if not isinstance(items, list):
        return {}, "wiro:unparseable_output"
    return {it.get("page_id"): it for it in items if isinstance(it, dict)}, None


async def extract_pages(
    wiro: WiroClient,
    pages: list[PageInput],
    reference: dict,
    model: str = "google/gemini-3-8-flash",
    chars_per_page: int = 18000,
    timeout: float = 150,
) -> tuple[list[PageData], str | None]:
    """Sayfaları rol gruplarına göre paralel Wiro çağrılarıyla çıkarır. Döner: (sonuçlar, hata ya da None).

    Wiro başarısız olursa o grubun sayfaları JSON-LD ile doldurulur, ajan çökmez.
    """
    structured = [extract_product(p.html) for p in pages]
    if not pages:
        return [], None
    if not wiro.enabled:
        return [_fallback(p, s) for p, s in zip(pages, structured)], "no_wiro_key"

    ref = ", ".join(f"{k}={reference.get(k)}" for k in ("name", "brand", "sku", "gtin") if reference.get(k))
    batches = [[i for i, p in enumerate(pages) if p.role in g] for g in GROUPS]
    grouped = {i for b in batches for i in b}
    batches[0] += [i for i in range(len(pages)) if i not in grouped]  # bilinmeyen roller ilk gruba
    batches = [b for b in batches if b]

    results = await asyncio.gather(*(
        _extract_batch(wiro, b, pages, structured, ref, model, chars_per_page, timeout) for b in batches
    ))
    by_id, errs = {}, []
    for got, err in results:
        by_id.update(got)
        if err:
            errs.append(err)

    out = []
    for i, (p, s) in enumerate(zip(pages, structured)):
        w = by_id.get(i)
        out.append(_merge(p, s, w) if w else _fallback(p, s))
    return out, ("; ".join(dict.fromkeys(errs)) or None)
