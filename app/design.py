"""Tasarım sekmesi için: ürün fotoğrafının arka planını kaldırma (fal) ve Instagram gönderi metni (Wiro).

Sonuçlar kit sonucunda saklanır (media.cutout, social); ikinci çağrı ücretsizdir.
"""
from __future__ import annotations

from .media.fal_client import FalClient, FalError
from .wiro.client import WiroClient, WiroError

CUTOUT_MODELS = ("fal-ai/bria/background/remove", "fal-ai/birefnet/v2")

SOCIAL_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["headline", "subline", "badge", "caption", "hashtags", "cta"],
    "properties": {
        "headline": {"type": "string"}, "subline": {"type": "string"}, "badge": {"type": "string"},
        "caption": {"type": "string"}, "hashtags": {"type": "array", "items": {"type": "string"}},
        "cta": {"type": "string"},
    },
}

SOCIAL_SYSTEM = """Sen bir e-ticaret sosyal medya yazarı olarak Instagram ürün gönderisi hazırlıyorsun. Türkçe yaz.
Sadece verilen kit verisine dayan (müşterinin övdüğü özellikler, en büyük endişeler, fiyat konumu).
- headline: görselin üstüne yazılacak en fazla 5 kelimelik vurucu başlık (müşterinin en çok övdüğü fayda).
- subline: en fazla 8 kelimelik destek cümlesi.
- badge: görseldeki küçük etiket, en fazla 3 kelime (ör. "Stokta", "Çok satan" değil; veride yoksa fiyatı yaz ya da "Yeni").
- caption: 400-700 karakter gönderi metni; ilk satır dikkat çekici, en büyük şikâyeti dürüstçe gideren bir cümle,
  2-4 emoji, satır araları. Üründe olmayan özellik ya da teyit edilmemiş hizmet (özel paketleme, hızlı kargo,
  ek garanti, indirim) YAZMA.
- hashtags: 8-12 Türkçe/İngilizce hashtag, # ile.
- cta: tek kısa çağrı (ör. "Link profilde 👆")."""


async def cutout(fal: FalClient, image_url: str) -> tuple[str | None, str | None]:
    if not fal.enabled:
        return None, "no_fal_key"
    last = None
    for model in CUTOUT_MODELS:
        try:
            res = await fal.run(model, {"image_url": image_url}, timeout=120)
            url = (res.get("image") or {}).get("url")
            if url:
                return url, None
            last = "no_image_in_output"
        except FalError as e:
            last = e.reason
    return None, f"fal:{last}"


async def social_post(wiro: WiroClient, kit: dict, model: str) -> tuple[dict | None, str | None]:
    i = kit.get("insights") or {}
    p = kit.get("product") or {}
    pos = kit.get("price_position") or {}
    facts = {
        "urun": p.get("name"), "marka": p.get("brand"), "fiyat": pos.get("this") or p.get("price"),
        "fiyat_konumu": (i.get("market_insight") or {}).get("position"),
        "ovulenler": [x.get("title") for x in i.get("praises") or []],
        "sikayetler": [x.get("title") for x in i.get("complaints") or []],
        "satis_basligi": (i.get("copy") or {}).get("title"),
        "one_cikanlar": (i.get("copy") or {}).get("bullets"),
        "kategori": kit.get("category"),
    }
    try:
        res = await wiro.llm(model, f"KİT VERİSİ: {facts}", system=SOCIAL_SYSTEM, schema=SOCIAL_SCHEMA,
                             schema_name="social_post", thinking="low", timeout=90)
    except WiroError as e:
        return None, f"wiro:{e.reason}"
    data = res.json()
    if not isinstance(data, dict) or not data.get("caption"):
        return None, "wiro:unparseable_output"
    data["hashtags"] = [h if h.startswith("#") else "#" + h for h in (data.get("hashtags") or [])][:12]
    return data, None
