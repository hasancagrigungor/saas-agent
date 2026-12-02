"""Ürünün gerçek fotoğrafından kullanım sahnesi görseli ve 5-8 sn video (fal).

Demo süresi için medya, ürün sayfası çekilir çekilmez başlar (analizi beklemez):
1. Wiro küçük bir çağrıyla sahne + İngilizce prompt'lar + Türkçe seslendirme metni yazar.
2. fal görsel düzenleme: gerçek ürün fotoğrafı referans, ürün birebir korunur.
3. fal image-to-video: üretilen sahneden kısa, tek kamera hareketli video.

Kural: "Üretilen görsel ve video ürünün gerçek özelliklerini değiştiremez." Bu yüzden her
prompt'a koruma talimatı kodda eklenir (modelin yazmasına bırakılmaz).
"""
from __future__ import annotations

import logging
import time
from typing import Awaitable, Callable
from urllib.parse import urljoin

from ..wiro.client import WiroClient, WiroError
from .fal_client import FalClient, FalError

log = logging.getLogger(__name__)

Emit = Callable[[str, dict], Awaitable[None] | None]

KEEP_PRODUCT = (
    " Use the product exactly as it appears in the reference photo: identical shape, proportions, colors, "
    "materials, logo (same logo color) and markings. Show exactly ONE instance of the product, never a duplicate "
    "or a second similar item. Do not add, remove or alter any part, accessory, button or text on the product. "
    "Photorealistic, natural light, no text overlays, no watermarks."
)
KEEP_PRODUCT_VIDEO = (
    " The product stays exactly as in the image; nothing new appears on it, no parts move unless real. "
    "One slow, smooth camera movement. No text, no logos added."
)

BRIEF_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["scene", "image_prompt", "video_prompt", "voiceover"],
    "properties": {"scene": {"type": "string"}, "image_prompt": {"type": "string"},
                   "video_prompt": {"type": "string"}, "voiceover": {"type": "string"}},
}

BRIEF_SYSTEM = """E-ticaret ürün görseli için sahne yönetmenisin.
Ürünün GERÇEKTE kullanıldığı, hedef müşterinin kendini göreceği tek bir sahne seç.
scene: Türkçe tek cümle. image_prompt: İngilizce, ürünün sahnede nerede durduğunu ve ortamı anlat;
ürünü SADECE "the product from the reference photo" diye an; rengini, logosunu, malzemesini TARİF ETME
(ürün adındaki renk fotoğraftakiyle aynı olmayabilir). Ürün sahnede tek bir tane olsun; elde ikinci bir
ürün tutulmasın. Ürüne yeni özellik ekleme, insan yüzü gösterme (eller olabilir).
video_prompt: İngilizce, 5 saniyelik tek ve yavaş kamera hareketi (push-in, orbit ya da pan) ve ortamdaki
hafif hareket (buhar, ışık, yaprak). voiceover: Türkçe, en fazla 14 kelime, ürünün gerçek faydası, abartısız."""


def product_image_url(product: dict, page_url: str) -> str | None:
    img = product.get("image")
    if isinstance(img, dict):
        img = img.get("url") or img.get("contentUrl")
    if not isinstance(img, str) or not img.strip():
        return None
    img = img.strip().replace("{size}", "1500").replace("{width}", "1500")
    if img.startswith("//"):
        img = "https:" + img
    img = urljoin(page_url, img)
    return img if img.startswith("http") else None


async def media_brief(wiro: WiroClient, product: dict, model: str) -> tuple[dict | None, str | None]:
    facts = {k: product.get(k) for k in ("name", "brand") if product.get(k)}
    try:
        res = await wiro.llm(model, f"Ürün: {facts}", system=BRIEF_SYSTEM, schema=BRIEF_SCHEMA,
                             schema_name="media_brief", thinking="low", timeout=60)
    except WiroError as e:
        return None, f"wiro:{e.reason}"
    data = res.json()
    if not isinstance(data, dict) or not data.get("image_prompt"):
        return None, "wiro:unparseable_output"
    return data, None


async def _emit(emit: Emit | None, stage: str, **d):
    if emit:
        r = emit(stage, {"t": round(time.time(), 2), **d})
        if hasattr(r, "__await__"):
            await r


async def generate_media(
    fal: FalClient, wiro: WiroClient, product: dict, page_url: str, settings, emit: Emit | None = None,
) -> dict:
    out: dict = {"source_image": product_image_url(product, page_url), "errors": {}}
    if not fal.enabled:
        out["errors"]["fal"] = "no_fal_key"
        return out
    if not out["source_image"]:
        out["errors"]["image"] = "Ürün sayfasında fotoğraf bulunamadı"
        return out

    await _emit(emit, "media_brief")
    brief, err = await media_brief(wiro, product, settings.wiro_model)
    if err or not brief:
        name = product.get("name") or "the product"
        brief = {"scene": "Ürün doğal kullanım ortamında", "voiceover": "",
                 "image_prompt": f"{name} placed naturally in a realistic everyday setting where it is used.",
                 "video_prompt": "Slow cinematic push-in towards the product, soft natural light."}
        out["errors"]["brief"] = err
    out["brief"] = brief

    # 1) Görsel: gerçek fotoğraf + sahne
    image_prompt = brief["image_prompt"].strip() + KEEP_PRODUCT
    await _emit(emit, "image_start", model=settings.fal_image_model)
    t0 = time.monotonic()
    try:
        res = await fal.run(settings.fal_image_model, {
            "prompt": image_prompt, "image_urls": [out["source_image"]], "num_images": 1,
            "aspect_ratio": "4:5", "output_format": "jpeg",
        }, timeout=180, on_progress=lambda p: _emit(emit, "image_progress", **p))
        url = ((res.get("images") or [{}])[0]).get("url")
        if not url:
            raise FalError("no_image_in_output")
        out["image"] = {"url": url, "model": settings.fal_image_model, "prompt": image_prompt,
                        "seconds": round(time.monotonic() - t0, 1)}
        await _emit(emit, "image_ready", url=url)
    except FalError as e:
        out["errors"]["image"] = e.reason
        await _emit(emit, "image_failed", reason=e.reason)
        return out

    # 2) Video: üretilen sahneden 5 sn
    video_prompt = brief["video_prompt"].strip() + KEEP_PRODUCT_VIDEO
    model = settings.fal_video_model
    payload = {"prompt": video_prompt, "image_url": out["image"]["url"]}
    if "kling" in model:
        payload["duration"] = "5"
    elif "veo" in model:
        payload.update({"duration": "6s", "generate_audio": False, "resolution": "720p"})
    else:
        payload["duration"] = "6"
    await _emit(emit, "video_start", model=model)
    t0 = time.monotonic()
    try:
        res = await fal.run(model, payload, timeout=480, on_progress=lambda p: _emit(emit, "video_progress", **p))
        url = (res.get("video") or {}).get("url")
        if not url:
            raise FalError("no_video_in_output")
        out["video"] = {"url": url, "model": model, "prompt": video_prompt, "duration_s": 5 if "kling" in model else 6,
                        "seconds": round(time.monotonic() - t0, 1), "cover_image": out["image"]["url"]}
        await _emit(emit, "video_ready", url=url)
    except FalError as e:
        out["errors"]["video"] = e.reason
        await _emit(emit, "video_failed", reason=e.reason)
    return out
