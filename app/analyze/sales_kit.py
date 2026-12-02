"""Wiro ile analiz ve satış metni: case'in 2. ve 3. sorusu.

- Müşteri sesi: en çok övülen 3 özellik, en çok şikâyet edilen 3 konu, satın alma öncesi sorular.
- Ürün sayfası metni: başlık, kısa açıklama, maddeler, en sık sorulan soruya cevap.
- fal için görsel/video prompt'u ve seslendirme metni.

Kaynak izi: her yorum/soru/kaynak bir ID alır (R3, Q1, V2). Model ID döndürür, linke
biz çeviririz; böylece model link uyduramaz. Alıntılar kaynak metinde aranır, yoksa
kaynağın kendi metniyle değiştirilir (yanıltıcı içerik kuralı).
"""
from __future__ import annotations

import logging
import re

from ..wiro.client import WiroClient, WiroError

log = logging.getLogger(__name__)

MAX_REVIEWS = 120
REVIEW_CHARS = 400

_INSIGHT = {
    "type": "object", "additionalProperties": False,
    "required": ["title", "detail", "mentions", "quote", "source_ids"],
    "properties": {
        "title": {"type": "string"}, "detail": {"type": "string"},
        "mentions": {"type": "integer"}, "quote": {"type": "string"},
        "source_ids": {"type": "array", "items": {"type": "string"}},
    },
}
_COMPLAINT = {
    **_INSIGHT,
    "required": _INSIGHT["required"] + ["copy_fix"],
    "properties": {**_INSIGHT["properties"], "copy_fix": {"type": "string"}},
}

KIT_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["summary", "market_insight", "praises", "complaints", "pre_purchase_questions", "copy", "media"],
    "properties": {
        "summary": {"type": "string"},
        "market_insight": {
            "type": "object", "additionalProperties": False,
            "required": ["insight", "price_advice"],
            "properties": {"insight": {"type": "string"}, "price_advice": {"type": "string"}},
        },
        "praises": {"type": "array", "items": _INSIGHT},
        "complaints": {"type": "array", "items": _COMPLAINT},
        "pre_purchase_questions": {
            "type": "array",
            "items": {
                "type": "object", "additionalProperties": False,
                "required": ["question", "answer", "answer_basis", "source_ids"],
                "properties": {
                    "question": {"type": "string"}, "answer": {"type": "string"},
                    "answer_basis": {"type": "string", "enum": ["seller_answer", "product_info", "unknown"]},
                    "source_ids": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
        "copy": {
            "type": "object", "additionalProperties": False,
            "required": ["title", "short_description", "bullets", "faq", "keywords"],
            "properties": {
                "title": {"type": "string"},
                "short_description": {"type": "string"},
                "bullets": {"type": "array", "items": {"type": "string"}},
                "faq": {
                    "type": "object", "additionalProperties": False,
                    "required": ["question", "answer", "source_ids"],
                    "properties": {"question": {"type": "string"}, "answer": {"type": "string"},
                                   "source_ids": {"type": "array", "items": {"type": "string"}}},
                },
                "keywords": {"type": "array", "items": {"type": "string"}},
            },
        },
        "media": {
            "type": "object", "additionalProperties": False,
            "required": ["scene", "image_prompt", "video_prompt", "voiceover"],
            "properties": {"scene": {"type": "string"}, "image_prompt": {"type": "string"},
                           "video_prompt": {"type": "string"}, "voiceover": {"type": "string"}},
        },
    },
}

SYSTEM = """Sen pazaryerinde satış yapan KOBİ'lere çalışan kıdemli bir e-ticaret analisti ve metin yazarısın.
Sana bir ürünün canlı toplanmış pazar verisi, müşteri yorumları (R*), soru-cevapları (Q*) ve
web kaynakları (V*) veriliyor. Türkçe yaz.

KURALLAR
1. Her içgörü kaynak ID'lerine dayanmalı (source_ids). Kaynağı olmayan iddia yazma.
2. praises: en çok övülen 3 ÖZELLİK (ör. "Isı koruma süresi"), mentions = kaç kaynakta geçtiği.
3. complaints: en çok şikâyet edilen 3 KONU; ürün, kargo, satıcı ya da sahte ürün olabilir.
   copy_fix: satıcıya öneri, "Satıcı X yapıyorsa sayfada Y diye belirtin" biçiminde.
   Satıcının yaptığı teyit edilmemiş bir hizmeti (özel paketleme, hızlı kargo, ek garanti) VARMIŞ gibi yazma.
4. quote: kaynak metinden KELİMESİ KELİMESİNE kısa alıntı (en fazla 20 kelime). Kişi adı yok.
5. pre_purchase_questions: satın almadan önce en çok sorulan en fazla 5 soru.
   Cevap sadece satıcı cevabına (seller_answer, Q* kaynağı şart) ya da ürün bilgisine (product_info)
   dayanabilir; bilinmiyorsa answer_basis=unknown ve bunu açıkça söyle.
8. RAKİPLER verildiyse market_insight'ta ürünün rakiplere göre konumunu (fiyat, artı/eksi) değerlendir.
6. copy.title: en fazla 100 karakter, marka + model + müşterinin en çok önemsediği fayda.
   copy.short_description: 300-500 karakter, müşterinin dilini kullan, en büyük endişeyi gider.
   copy.bullets: 5 madde. copy.faq: en sık sorulan soru ve cevabı.
   Üründe olmayan bir özellik, sertifika, garanti ya da rakam UYDURMA; sadece verilen bilgiyi kullan.
   Ürün metni sadece ÜRÜNÜ anlatır: paketleme, kargo hızı, satıcı garantisi gibi hizmet vaatleri metne GİRMEZ.
   Müşteri yorumundaki ölçümleri (ör. "12 saatte 23 derece") ürün iddiası gibi yazma; "kullanıcılar ... belirtiyor" de.
7. media: ürünün gerçek fotoğrafından üretilecek bir kullanım sahnesi.
   image_prompt ve video_prompt İngilizce olsun; ürünün şekli, rengi, logosu, boyutu DEĞİŞMESİN,
   üründe olmayan özellik gösterilmesin. video_prompt 5-8 saniyelik tek, yavaş kamera hareketi.
   voiceover: videonun Türkçe seslendirmesi, en fazla 18 kelime.
Yorum yoksa praises/complaints boş dizi olabilir; uydurma."""


def _clip(s: str | None, n: int) -> str:
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def _position_label(pos: dict | None) -> str:
    if not pos or pos.get("sites", 0) < 2:
        return "Karşılaştırma için yeterli satıcı bulunamadı."
    pct = pos["pct"]
    where = "en uygun fiyatlılar arasında" if pct <= 20 else "pahalı tarafta" if pct >= 80 else "fiyat aralığının ortasında"
    return (f"Bu ürün {pos['sites']} satıcı arasında {pos['low']:.2f}–{pos['high']:.2f} TL aralığında; "
            f"bu sayfadaki fiyat {pos['this']:.2f} TL ile {where} (%{pct}).")


def build_sources(reviews: list, questions: list, voice: list) -> dict[str, dict]:
    src: dict[str, dict] = {}
    for i, r in enumerate(reviews[:MAX_REVIEWS], 1):
        src[f"R{i}"] = {"kind": "review", "url": r.get("source_url"), "text": r.get("text") or "",
                        "rating": r.get("rating")}
    for i, q in enumerate(questions, 1):
        src[f"Q{i}"] = {"kind": "question", "url": q.get("source_url"), "text": q.get("question") or "",
                        "answer": q.get("answer")}
    for i, v in enumerate(voice, 1):
        src[f"V{i}"] = {"kind": v.get("kind") or "web", "url": v.get("url"), "text": v.get("topic") or ""}
    return src


def build_prompt(product: dict, market: list, position: dict | None, sources: dict[str, dict],
                 competitors: list | None = None) -> str:
    facts = {k: product.get(k) for k in ("name", "brand", "sku", "gtin", "rating", "review_count") if product.get(k)}
    lines = [f"ÜRÜN BİLGİSİ (sayfadan): {facts}", "", "PAZAR (canlı):"]
    for m in market:
        stock = "stokta" if m.get("in_stock") else "stok yok" if m.get("in_stock") is False else "stok ?"
        lines.append(f"- {m.get('site')}: {m.get('price')} {m.get('currency') or ''} · {stock}"
                     f"{' · satıcı ' + m['seller'] if m.get('seller') else ''}"
                     f"{' · kargo ' + m['shipping'] if m.get('shipping') else ''}"
                     f"{' (bu sayfa)' if m.get('origin') else ''}")
    lines.append(f"Fiyat konumu: {_position_label(position)}")
    if competitors:
        lines += ["", "RAKİPLER (fiyatlar Akakçe'den canlı):"]
        for c in competitors:
            pr = f"{c['price']:.0f} TL'den başlayan" if c.get("price") else "fiyat bulunamadı"
            lines.append(f"- {c.get('name')} · {pr} · neden karşılaştırılıyor: {c.get('why_compared')} · "
                         f"artısı: {c.get('advantage')} · eksisi: {c.get('disadvantage')}")
    lines += ["", "KAYNAKLAR:"]
    for sid, s in sources.items():
        if s["kind"] == "review":
            star = f"{s['rating']}★ " if s.get("rating") is not None else ""
            lines.append(f"[{sid}] {star}{_clip(s['text'], REVIEW_CHARS)}")
        elif s["kind"] == "question":
            lines.append(f"[{sid}] SORU: {_clip(s['text'], 250)} | CEVAP: {_clip(s.get('answer'), 250) or '—'}")
        else:
            lines.append(f"[{sid}] ({s['kind']}) {_clip(s['text'], 200)} — {s['url']}")
    return "\n".join(lines)


def _norm(s: str) -> str:
    return re.sub(r"[^\wçğıöşü]+", " ", (s or "").lower()).strip()


def _resolve(item: dict, sources: dict[str, dict]) -> dict:
    ids = [i for i in dict.fromkeys(item.get("source_ids") or []) if i in sources]
    urls = list(dict.fromkeys(sources[i]["url"] for i in ids if sources[i].get("url")))
    out = {**item, "source_ids": ids, "source_urls": urls, "supported": bool(ids)}
    quote = item.get("quote")
    if quote is not None:
        if not any(_norm(quote) and _norm(quote) in _norm(sources[i]["text"]) for i in ids):
            # Alıntı kaynakta yok: uydurma alıntı yayınlama, kaynağın kendi metnini kullan
            out["quote"] = _clip(sources[ids[0]]["text"], 140) if ids else ""
            out["quote_verified"] = False
        else:
            out["quote_verified"] = True
    return out


def postprocess(raw: dict, sources: dict[str, dict], position: dict | None) -> dict:
    kit = dict(raw)
    kit["praises"] = [_resolve(x, sources) for x in (raw.get("praises") or [])][:3]
    kit["complaints"] = [_resolve(x, sources) for x in (raw.get("complaints") or [])][:3]
    qs = []
    for x in (raw.get("pre_purchase_questions") or [])[:5]:
        q = _resolve(x, sources)
        if q.get("answer_basis") == "seller_answer" and not any(i.startswith("Q") for i in q["source_ids"]):
            q["answer_basis"] = "unknown"  # satıcı cevabı iddiası kaynaksız: güvenme
            q["basis_downgraded"] = True
        qs.append(q)
    kit["pre_purchase_questions"] = qs
    copy = dict(raw.get("copy") or {})
    title = (copy.get("title") or "").strip()
    copy["title"] = title if len(title) <= 100 else title[:100].rsplit(" ", 1)[0]
    copy["bullets"] = (copy.get("bullets") or [])[:5]
    if isinstance(copy.get("faq"), dict):
        copy["faq"] = _resolve(copy["faq"], sources)
    kit["copy"] = copy
    mi = dict(raw.get("market_insight") or {})
    mi["position"] = _position_label(position)  # deterministik cümle, modelinkinin yanında
    kit["market_insight"] = mi
    kit["source_count"] = {"reviews": sum(1 for s in sources.values() if s["kind"] == "review"),
                           "questions": sum(1 for s in sources.values() if s["kind"] == "question"),
                           "web": sum(1 for s in sources.values() if s["kind"] not in ("review", "question"))}
    return kit


async def analyze(
    wiro: WiroClient, product: dict, market: list, position: dict | None,
    reviews: list, questions: list, voice: list,
    model: str = "google/gemini-3-8-flash", timeout: float = 150, competitors: list | None = None,
    thinking: str = "low",
) -> tuple[dict | None, str | None]:
    if not wiro.enabled:
        return None, "no_wiro_key"
    sources = build_sources(reviews, questions, voice)
    prompt = build_prompt(product, market, position, sources, competitors)

    async def call(with_schema: bool):
        return await wiro.llm(model, prompt, system=SYSTEM, schema=KIT_SCHEMA if with_schema else None,
                              schema_name="sales_kit", thinking=thinking, timeout=timeout)

    try:
        try:
            res = await call(True)
        except WiroError as e:
            if e.code in (96, 97, 93, 92) or "unauthorized" in e.reason or e.reason == "timeout":
                raise
            log.warning("Analiz şemalı çağrı başarısız (%s), şemasız deneniyor", e.reason)
            res = await call(False)
    except WiroError as e:
        return None, f"wiro:{e.reason}"

    raw = res.json()
    if not isinstance(raw, dict):
        return None, "wiro:unparseable_output"
    kit = postprocess(raw, sources, position)
    kit["model"] = model
    kit["cost_usd"] = res.cost_usd
    return kit, None
