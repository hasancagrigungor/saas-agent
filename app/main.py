from __future__ import annotations

import asyncio
import base64
import ipaddress
import logging
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import Undefined as JinjaUndefined
from pydantic import BaseModel, Field

from .config import get_settings
from . import keystore, pipeline
from .chat import ChatStore
from .design import cutout as design_cutout_fn
from .influencers import build as influencer_build
from .search_rank import build as ranking_build_fn
from .influencers import get_people as influencer_people
from .influencers import put_people as influencer_put
from .influencers import split_for_storage as influencer_split
from .platform_calc import all_rates as all_commission_rates
from .platform_calc import compute as platform_compute
from .design import social_post as social_post_fn
from .chat import answer as chat_answer
from .jobs import JobStore
from .pdf import html_to_pdf
from .search.sources import slug as slugify_filename
from .extract.structured import extract_product, simplify_text
from .services import Services

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

templates = Jinja2Templates(directory="app/templates")

ROLE_TR = {"origin": "ürün sayfası", "reviews": "yorumlar", "market_search": "Akakçe arama",
           "market_offers": "Akakçe satıcılar", "offer": "diğer satıcı", "voice": "müşteri sesi",
           "competitor": "rakip fiyatı"}


def _tl(v) -> str:
    if v is None or v == "" or isinstance(v, JinjaUndefined):
        return "—"
    try:
        v = float(v)
    except (TypeError, ValueError):
        return str(v)
    s = f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return (s[:-3] if s.endswith(",00") else s) + " TL"


templates.env.filters["tl"] = _tl
templates.env.filters["host"] = lambda u: (urlparse(u or "").hostname or "").removeprefix("www.")
templates.env.filters["role"] = lambda r: ROLE_TR.get(r, r)


@asynccontextmanager
async def lifespan(app: FastAPI):
    from . import mcp_remote
    from .api_v1 import demo_job

    app.state.services = Services(get_settings())
    app.state.jobs = JobStore()
    app.state.chats = ChatStore()
    demo = demo_job()
    app.state.jobs.jobs[demo.id] = demo  # /kit/demo ve /v1/demo anahtarsız çalışsın
    await app.state.services.startup()
    async with mcp_remote.run(app):
        yield
    await app.state.jobs.shutdown()
    await app.state.services.shutdown()


app = FastAPI(title="Produck Satış Kiti", lifespan=lifespan)
app.mount("/static", StaticFiles(directory="app/static"), name="static")

# Ana sayfada akan örnek ürünler (buildathon test ürünleri; fotoğraflar app/static/products)
try:
    import json as _json
    _PRODUCTS = _json.loads(Path("app/static/products.json").read_text(encoding="utf-8"))
except (OSError, ValueError):
    _PRODUCTS = []

# PDF set_content ile render edilir (göreli URL yok): logo veri URI olarak gömülür
_LOGO_PRINT = "data:image/png;base64," + base64.b64encode(Path("app/static/logo-horizontal-print.png").read_bytes()).decode()


# ---------- basit IP rate limit (salondaki herkes deneyebilir) ----------
_hits: dict[str, deque] = defaultdict(deque)


def rate_limit(request: Request) -> None:
    limit = get_settings().rate_limit_per_hour
    ip = request.headers.get("x-forwarded-for", "").split(",")[0].strip() or (
        request.client.host if request.client else "?"
    )
    now = time.time()
    q = _hits[ip]
    while q and now - q[0] > 3600:
        q.popleft()
    if len(q) >= limit:
        raise HTTPException(429, "Saatlik deneme limitine ulaştınız, biraz sonra tekrar deneyin.")
    q.append(now)


class FetchIn(BaseModel):
    url: str


def _check_url(url: str) -> str:
    url = url.strip()
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.netloc:
        raise HTTPException(400, "Geçerli bir http(s) ürün linki girin.")
    host = p.hostname or ""
    # SSRF koruması: iç ağ adreslerine istek atma
    try:
        ip = ipaddress.ip_address(host)
        internal = ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
    except ValueError:
        internal = host == "localhost" or host.endswith((".local", ".internal", ".localhost"))
    if internal:
        raise HTTPException(400, "Bu adres desteklenmiyor.")
    return url


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    return templates.TemplateResponse(request, "index.html", {"products": _PRODUCTS})


def _inf_people(job) -> dict | None:
    """Influencer hesapları: kitte kayıtlıysa oradan, yoksa (eski kitler) bellekten."""
    stored = ((job.result or {}).get("influencers") or {}).get("people")
    return stored or influencer_people(job.id)


def _job_or_404(request: Request, job_id: str):
    job = request.app.state.jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Kit bulunamadı.")
    return job


@app.get("/app", response_class=HTMLResponse)
async def workspace_home(request: Request):
    """Çalışma alanı: solda ürünler, sağda seçili ürün yok (yeni kit başlat)."""
    return templates.TemplateResponse(request, "workspace.html",
                                      {"job": None, "recent": request.app.state.jobs.recent(40)})


@app.get("/app/account", response_class=HTMLResponse)
async def account_page(request: Request):
    """Hesabım: çalışma alanı düzeninde profil, kullanım, entegrasyonlar, plan."""
    s = request.app.state.services.settings
    integrations = [
        ("Wiro", "Ajanın beyni: web araması, çıkarım, analiz, metin ve sohbet.", bool(s.wiro_api_key)),
        ("Scrape.do", "Ürün, satıcı, yorum ve şikâyet sayfalarının canlı çekimi.", bool(s.scrapedo_token)),
        ("fal", "Arka plan kaldırma, kullanım sahnesi görseli ve video.", bool(s.fal_key)),
        ("Instagram", "Tasarımı doğrudan hesabına paylaş (Meta Business hesabı gerekir).", None),
        ("Trendyol mağazası", "Ürünlerini mağazandan otomatik içe aktar.", None),
        ("Hepsiburada mağazası", "Fiyat değişimlerini takip et ve uyarı al.", None),
    ]
    return templates.TemplateResponse(request, "workspace.html", {
        "job": None, "account": True, "integrations": integrations, "recent": request.app.state.jobs.recent(40)})


@app.get("/api/account/usage")
async def account_usage(request: Request):
    return request.app.state.jobs.usage()


@app.get("/kit/{job_id}", response_class=HTMLResponse)
async def kit_page(job_id: str, request: Request):
    """Paylaşılabilir Satış Kiti: VS Code düzeni (solda ürünler, sağda sekmeler + sohbet)."""
    job = _job_or_404(request, job_id)
    return templates.TemplateResponse(request, "workspace.html",
                                      {"job": job, "recent": request.app.state.jobs.recent(40),
                                       "inf_people": _inf_people(job)})


@app.get("/kit/{job_id}/panes", response_class=HTMLResponse)
async def kit_panes(job_id: str, request: Request):
    job = _job_or_404(request, job_id)
    k = job.result if job.result and job.result.get("ok") else None
    return templates.TemplateResponse(request, "_panes.html", {"k": k, "media": (k or {}).get("media"),
                                                               "inf_people": _inf_people(job)})


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


_chat_hits: dict[str, deque] = defaultdict(deque)


@app.get("/api/kits/{job_id}/chat")
async def chat_list(job_id: str, request: Request):
    _job_or_404(request, job_id)
    return {"messages": request.app.state.chats.list(job_id)}


@app.post("/api/kits/{job_id}/chat")
async def chat_send(job_id: str, body: ChatIn, request: Request):
    """Kit verisi üzerinden soru-cevap (Wiro). Kit linkini açan herkes sohbeti görür."""
    job = _job_or_404(request, job_id)
    if not job.result or not job.result.get("ok"):
        raise HTTPException(409, "Kit hazır olunca sohbet açılır.")
    ip = request.client.host if request.client else "?"
    q, now = _chat_hits[ip], time.time()
    while q and now - q[0] > 3600:
        q.popleft()
    if len(q) >= 60:
        raise HTTPException(429, "Saatlik sohbet limitine ulaştınız.")
    q.append(now)
    svc: Services = request.app.state.services
    store = request.app.state.chats
    history = store.list(job_id)
    text, err = await chat_answer(svc.wiro, job.result, history, body.message, model=svc.settings.wiro_model)
    if err:
        raise HTTPException(502, f"Cevap üretilemedi ({err}).")
    store.add(job_id, "user", body.message)
    store.add(job_id, "assistant", text)
    return {"answer": text}


def _ready_kit(request: Request, job_id: str):
    job = _job_or_404(request, job_id)
    if not job.result or not job.result.get("ok"):
        raise HTTPException(409, "Kit hazır olunca tasarım açılır.")
    return job


@app.post("/api/kits/{job_id}/cutout")
async def design_cutout(job_id: str, request: Request):
    """Ürün fotoğrafının arka planını fal ile kaldırır (şeffaf PNG). Sonuç kitte saklanır."""
    job = _ready_kit(request, job_id)
    media = job.result.setdefault("media", {}) or {}
    if (media.get("cutout") or {}).get("url"):
        return media["cutout"]
    src = media.get("source_image")
    if not src:
        raise HTTPException(422, "Ürün fotoğrafı bulunamadı.")
    svc: Services = request.app.state.services
    url, err = await design_cutout_fn(svc.fal, src)
    if err:
        raise HTTPException(502, f"Arka plan kaldırılamadı ({err}).")
    media["cutout"] = {"url": url}
    job.result["media"] = media
    request.app.state.jobs._save(job)
    return media["cutout"]


@app.post("/api/kits/{job_id}/platform")
async def platform_refresh(job_id: str, request: Request):
    """Platform & Ciro: komisyonlar (önbellek ya da Wiro web araması), eşit kâr fiyatı, satış/ciro tahmini."""
    job = _ready_kit(request, job_id)
    svc: Services = request.app.state.services
    job.result["platform"] = await platform_compute(svc.wiro, job.result, model=svc.settings.wiro_model)
    request.app.state.jobs._save(job)
    return job.result["platform"]


# ---------- uzun taramalar arka planda (Cloudflare 100 sn'de isteği keser: 524) ----------
_KIT_TASKS: dict[tuple[str, str], dict] = {}


def _kit_rate_limit(request: Request) -> None:
    ip = request.client.host if request.client else "?"
    q, now = _chat_hits[ip], time.time()
    while q and now - q[0] > 3600:
        q.popleft()
    if len(q) >= 60:
        raise HTTPException(429, "Saatlik limit doldu.")
    q.append(now)


def _start_kit_task(request: Request, job, kind: str, coro_factory) -> dict:
    key = (job.id, kind)
    cur = _KIT_TASKS.get(key)
    if cur and cur["status"] == "running":
        return {"status": "running", "started_at": cur["started_at"]}
    state = {"status": "running", "started_at": time.time(), "error": None}
    _KIT_TASKS[key] = state
    store = request.app.state.jobs

    async def run():
        try:
            await coro_factory()
            store._save(job)
            state["status"] = "done"
        except Exception as e:
            logging.getLogger(__name__).exception("kit task %s/%s failed", job.id, kind)
            state["status"], state["error"] = "error", f"{type(e).__name__}: {e}"
        state["finished_at"] = time.time()

    state["task"] = asyncio.create_task(run())
    return {"status": "running", "started_at": state["started_at"]}


@app.get("/api/kits/{job_id}/tasks/{kind}")
async def kit_task_status(job_id: str, kind: str):
    st = _KIT_TASKS.get((job_id, kind))
    if not st:
        return {"status": "idle"}
    return {k: v for k, v in st.items() if k != "task"}


@app.post("/api/kits/{job_id}/influencers")
async def influencers_build(job_id: str, request: Request):
    """Influencer & Kampanya (arka planda, ~2-3 dk): rakip markaların Instagram işbirlikleri ->
    influencer önerileri, paylaşımlar ve kampanya fikirleri. Sonuç kitte saklanır."""
    job = _ready_kit(request, job_id)
    _kit_rate_limit(request)
    svc: Services = request.app.state.services

    async def work():
        full = await influencer_build(svc.wiro, svc.apify, job.result, svc.settings.wiro_model)
        stored, people = influencer_split(full)
        # Kullanıcı kararı: herkese açık ticari hesaplar kitte kalıcı saklanır
        job.result["influencers"] = {**stored, "people": people}

    return _start_kit_task(request, job, "influencers", work)


@app.post("/api/kits/{job_id}/ranking")
async def ranking_build(job_id: str, request: Request):
    """Arama & Rekabet (arka planda, ~1-2 dk): pazaryeri aramasında sıra, rakip markalar,
    resmi satıcılar ve dil modeli karşılaştırması. Sonuç kitte saklanır."""
    job = _ready_kit(request, job_id)
    _kit_rate_limit(request)
    svc: Services = request.app.state.services

    async def work():
        job.result["ranking"] = await ranking_build_fn(svc, job.result, svc.settings.wiro_model)

    return _start_kit_task(request, job, "ranking", work)


@app.get("/api/commissions")
async def commissions_list():
    return {"rates": all_commission_rates()}


@app.get("/api/kits/{job_id}/source-image")
async def design_source_image(job_id: str, request: Request):
    """Kitteki ürün fotoğrafını aynı origin'den verir (tuval PNG dışa aktarımı için CORS).
    Sadece kitte kayıtlı adresi çeker; kullanıcıdan URL almaz (SSRF yok)."""
    job = _ready_kit(request, job_id)
    src = ((job.result.get("media") or {}).get("source_image")) or ""
    if not src.startswith("https://"):
        raise HTTPException(404, "Fotoğraf yok.")
    svc: Services = request.app.state.services
    try:
        r = await svc.http.get(src, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
    except Exception:
        raise HTTPException(502, "Fotoğraf alınamadı.")
    ctype = r.headers.get("content-type", "")
    if r.status_code != 200 or not ctype.startswith("image/") or len(r.content) > 8_000_000:
        raise HTTPException(502, "Fotoğraf alınamadı.")
    return Response(r.content, media_type=ctype, headers={"Cache-Control": "public, max-age=3600"})


@app.post("/api/kits/{job_id}/social")
async def design_social(job_id: str, request: Request, refresh: bool = False):
    """Instagram gönderisi: görsel başlığı, etiket, açıklama ve hashtag'ler (Wiro, kit verisinden)."""
    job = _ready_kit(request, job_id)
    if job.result.get("social") and not refresh:
        return job.result["social"]
    svc: Services = request.app.state.services
    data, err = await social_post_fn(svc.wiro, job.result, svc.settings.wiro_model)
    if err:
        raise HTTPException(502, f"Gönderi metni yazılamadı ({err}).")
    job.result["social"] = data
    request.app.state.jobs._save(job)
    return data


@app.get("/kit/{job_id}/sections", response_class=HTMLResponse)
async def kit_sections(job_id: str, request: Request):
    job = _job_or_404(request, job_id)
    if not job.result or not job.result.get("ok"):
        return HTMLResponse("")
    return templates.TemplateResponse(request, "_sections.html", {"k": job.result, "media": job.result.get("media")})


def kit_stages(k: dict) -> list[dict]:
    """Katalogdaki 'Bu kit nasıl hazırlandı' adımları: kitin kendi kayıtlarından sayılar."""
    log = k.get("fetch_log") or []
    ok = [f for f in log if any(a.get("ok") for a in f.get("attempts") or [])]
    via = {}
    for f in ok:
        prov = next(a["provider"] for a in f["attempts"] if a.get("ok"))
        via[prov] = via.get(prov, 0) + 1
    origin_via = next((m.get("via") for m in k.get("market") or [] if m.get("origin")), None)
    i = k.get("insights") or {}
    media = k.get("media") or {}
    names = {"scrapedo": "Scrape.do", "playwright": "tarayıcı", "apify": "Apify"}
    return [
        {"title": "Ürün sayfası", "value": "✓", "detail": f"canlı çekildi · {names.get(origin_via, origin_via or '—')}"},
        {"title": "Web araması", "value": str(len(k.get("voice_sources") or []) + len(k.get("competitors") or [])),
         "detail": "Wiro · şikâyet kaynağı ve rakip"},
        {"title": "Canlı sayfa", "value": str(len(ok)),
         "detail": " · ".join(f"{n} {names.get(p, p)}" for p, n in via.items()) or "—"},
        {"title": "Çıkarım", "value": f"{len(k.get('reviews') or [])} yorum",
         "detail": f"{len(k.get('questions') or [])} soru · {len(k.get('market') or [])} fiyat · Wiro"},
        {"title": "Analiz ve metin", "value": f"{len(i.get('praises') or [])}+{len(i.get('complaints') or [])}",
         "detail": "övgü + şikâyet, başlık, açıklama · Wiro"},
        {"title": "Görsel ve video", "value": ("2" if media.get("video") else "1" if media.get("image") else "0"),
         "detail": "fal · sahne" + (f" + {media['video'].get('duration_s')} sn video" if media.get("video") else "")},
    ]


@app.get("/kit/{job_id}/pdf")
async def kit_pdf(job_id: str, request: Request):
    """Tek tıkla PDF: aynı bölümler, video kapak görseli ve linkiyle."""
    job = _job_or_404(request, job_id)
    if not job.result or not job.result.get("ok"):
        raise HTTPException(409, "Kit henüz hazır değil.")
    link = str(request.base_url).rstrip("/") + f"/kit/{job.id}"
    svc: Services = request.app.state.services
    # Eski kitlerde satış tahmini yedek senaryolardan önce hesaplanmış olabilir: boşsa yeniden dene
    if not ((job.result.get("platform") or {}).get("sales") or {}).get("monthly_units"):
        try:
            job.result["platform"] = await asyncio.wait_for(
                platform_compute(svc.wiro, job.result, model=svc.settings.wiro_model), timeout=40)
            request.app.state.jobs._save(job)
        except Exception:
            logging.getLogger(__name__).warning("pdf: platform yeniden hesaplanamadı", exc_info=True)
    kit = pipeline.refresh_market_view(job.result)
    html = templates.get_template("catalog.html").render(
        k=kit, media=job.result.get("media"), link=link, logo_data=_LOGO_PRINT,
        created=time.strftime("%d.%m.%Y", time.localtime(job.created_at)),
        stages=kit_stages(job.result), people=_inf_people(job),
    )
    try:
        pdf = await html_to_pdf(svc.playwright, html, full_bleed=True)
    except Exception as e:
        raise HTTPException(500, f"PDF oluşturulamadı: {type(e).__name__}")
    name = slugify_filename((job.result.get("product") or {}).get("name") or "urun")
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="produck-satis-kiti-{name}.pdf"'})


@app.post("/api/fetch")
async def api_fetch(body: FetchIn, request: Request):
    """Tek bir sayfayı zincirle çeker. Şimdilik test ve demo log'u için."""
    rate_limit(request)
    url = _check_url(body.url)
    svc: Services = request.app.state.services
    res = await svc.fetch_chain.fetch(url)
    out = res.summary()
    if res.ok:
        r = res.result
        out["final_url"] = r.final_url
        out["elapsed_ms"] = r.elapsed_ms
        out["product"] = r.meta.get("product") or extract_product(r.html)
        out["text_preview"] = simplify_text(r.html, 1500)
        out["html_len"] = len(r.html)
    return out


class DiscoverIn(BaseModel):
    url: str
    fetch_offers: bool = True
    max_offers: int = Field(5, ge=0, le=8)


def _ready(svc: Services) -> None:
    if not svc.search.enabled:
        raise HTTPException(503, "WIRO_API_KEY (ya da yedek GEMINI_API_KEY) tanımlı değil.")


@app.post("/api/discover")
async def api_discover(body: DiscoverIn, request: Request):
    """Pazar kartı + ham müşteri sesi (analiz yok)."""
    rate_limit(request)
    url = _check_url(body.url)
    svc: Services = request.app.state.services
    _ready(svc)
    return await pipeline.discover(svc, url, fetch_offers=body.fetch_offers, max_offers=body.max_offers)


@app.post("/api/kit")
async def api_kit(body: DiscoverIn, request: Request):
    """Satış Kiti metin içeriği: pazar kartı + müşteri sesi analizi + ürün sayfası metni + medya prompt'ları."""
    rate_limit(request)
    url = _check_url(body.url)
    svc: Services = request.app.state.services
    _ready(svc)
    return await pipeline.build_kit(svc, url, fetch_offers=body.fetch_offers, max_offers=body.max_offers)


class JobIn(BaseModel):
    url: str


async def _run_kit(svc, url, emit, on_text_ready):
    return await pipeline.build_kit(svc, url, emit=emit, with_media=True, on_text_ready=on_text_ready)


@app.post("/api/jobs")
async def create_job(body: JobIn, request: Request):
    """Satış Kiti işini başlatır (metin + görsel + video). Sonuç /kit/{id} ve /api/jobs/{id}."""
    rate_limit(request)
    url = _check_url(body.url)
    svc: Services = request.app.state.services
    _ready(svc)
    job = request.app.state.jobs.start(svc, url, _run_kit)
    return {"id": job.id, "status_url": f"/api/jobs/{job.id}", "kit_url": f"/kit/{job.id}"}


@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str, request: Request, since: int = 0):
    job = request.app.state.jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Kit bulunamadı.")
    return job.public(since)


@app.get("/admin/health")
async def health(request: Request, refresh: bool = False):
    # Sadece sunucunun kendisinden (ssh ile curl) erişilebilir; dışarıdan 404
    if not request.client or request.client.host not in ("127.0.0.1", "::1", "testclient"):
        raise HTTPException(404, "Not Found")
    svc: Services = request.app.state.services
    if refresh:
        await svc.apify.refresh_limits()
    s = svc.settings
    return {
        "fetch_chain": s.fetch_chain_list,
        "scrapedo": bool(s.scrapedo_token),
        "wiro": bool(s.wiro_api_key),
        "wiro_auth": "signature" if (s.wiro_auth_mode == "signature" or (s.wiro_auth_mode == "auto" and s.wiro_api_secret)) else "key",
        "wiro_spent_usd": round(svc.wiro.total_cost, 4),
        "fal": bool(s.fal_key),
        "fal_models": [s.fal_image_model, s.fal_video_model],
        "gemini": bool(s.gemini_api_key),
        "apify_tokens": svc.apify.health(),
        "keystore": keystore.masked(),
    }


# ---------- v1 API ve uzak MCP (yukarıdaki yardımcıları kullanır, bu yüzden en sonda) ----------
from starlette.routing import Route  # noqa: E402

from .api_v1 import router as v1_router  # noqa: E402
from .mcp_remote import MCPEndpoint  # noqa: E402

from .pages import router as pages_router  # noqa: E402

app.include_router(v1_router)
app.include_router(pages_router)
app.router.routes.append(Route("/mcp", MCPEndpoint(), methods=["GET", "POST", "DELETE"]))
