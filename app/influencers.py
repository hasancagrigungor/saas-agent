"""Influencer & Kampanya: rakip markaların Instagram işbirlikleri -> influencer önerileri ve kampanya fikirleri.

Katmanlar:
1) Wiro web araması: ürün markası ve rakip markaların resmi Instagram hesapları; bu markalarla ya da
   kategoride #reklam / #işbirliği / #tanıtım ile paylaşım yapmış Türk içerik üreticileri, kanıt linkiyle.
2) Apify (token varsa): marka hesaplarının son gönderileri; reklam etiketli gönderilerde etiketlenen ya da
   anılan hesaplar = geçmiş işbirlikleri; bu hesapların takipçi ve ortalama beğeni sayıları.
3) Wiro analiz: önerilen influencer'lar (neden uygun, geçmiş işbirlikleri, format) ve kampanya fikirleri.

KVKK (veri en aza indirme + saklamama):
- Kalıcı olarak (kits.db, kit linki, API, PDF) sadece kişisel olmayan çıktı tutulur: rakip stratejisi
  gözlemleri, kampanya fikirleri, marka (şirket) hesapları ve sayılar.
- Influencer kullanıcı adları, takipçi/etkileşim ve öneri listesi sadece sunucu belleğinde PEOPLE_TTL
  süresince durur, sonra silinir. Veritabanına hiç yazılmaz.
- Sadece ticari faaliyeti kanıtlı hesaplar listelenir (reklam paylaşımı kanıtı, işletme ya da doğrulanmış
  hesap). İsim, biyografi, iletişim bilgisi, yorum yapanlar hiç alınmaz.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time

from .fetch.apify_pool import ApifyError, ApifyPool
from .wiro.client import WiroClient, WiroError

log = logging.getLogger(__name__)

AD_TAGS = re.compile(r"#(reklam|işbirliği|isbirligi|iş_birliği|tanıtım|tanitim|sponsor|ad|ürüniş(birliği)?|collab)\b", re.I)
HANDLE = re.compile(r"@([a-zA-Z0-9._]{2,30})")
PROFILE_ACTOR = "apify/instagram-profile-scraper"
PEOPLE_TTL = 3600  # saniye: influencer verisi bellekte en fazla 1 saat

# job_id -> (son_geçerlilik, {"influencers": [...], "recommendations": [...]})
_EPHEMERAL: dict[str, tuple[float, dict]] = {}


def put_people(job_id: str, people: dict) -> float:
    _purge()
    until = time.time() + PEOPLE_TTL
    _EPHEMERAL[job_id] = (until, people)
    return until


def get_people(job_id: str) -> dict | None:
    _purge()
    hit = _EPHEMERAL.get(job_id)
    return hit[1] if hit else None


def _purge() -> None:
    now = time.time()
    for k in [k for k, (until, _) in _EPHEMERAL.items() if until < now]:
        _EPHEMERAL.pop(k, None)


def commercial_only(people: list[dict]) -> list[dict]:
    """Sadece ticari faaliyeti kanıtlı hesaplar: reklam paylaşımı linki, işletme ya da doğrulanmış hesap."""
    keep = []
    for p in people:
        evidence = isinstance(p.get("evidence_url"), str) and p["evidence_url"].startswith("http")
        if evidence or p.get("is_business") or p.get("verified"):
            keep.append({k: p.get(k) for k in ("handle", "niche", "worked_with", "evidence_url", "approx_followers",
                                                "followers", "avg_likes", "engagement_pct", "source")})
    return keep


def split_for_storage(full: dict) -> tuple[dict, dict]:
    """(kalıcı kişisel-olmayan kısım, bellekte tutulacak kişi verisi)."""
    plan = full.get("plan") or {}
    people = {"influencers": full.get("influencers") or [], "recommendations": plan.get("recommendations") or []}
    stored = {
        "brands": full.get("brands") or [],
        "plan": {"insights": plan.get("insights") or [], "campaigns": plan.get("campaigns") or []},
        "counts": {"influencers": len(people["influencers"]), "recommendations": len(people["recommendations"])},
        "apify_used": full.get("apify_used"), "errors": full.get("errors") or {}, "computed_at": full.get("computed_at"),
    }
    return stored, people

DISCOVER_SYSTEM = """Türkiye'de Instagram influencer pazarlamasını takip eden bir araştırmacısın. Web'de ara.
1) Verilen ürün markasının ve rakip markaların RESMİ Instagram kullanıcı adlarını bul.
2) Bu markalarla ya da aynı ürün kategorisinde son 12 ayda #reklam, #işbirliği, #tanıtım ile paylaşım
   yapmış Türk İÇERİK ÜRETİCİLERİNİ (influencer) bul. Sadece herkese açık içerik üreticisi hesapları.
Her influencer için kanıt olarak gördüğün paylaşım ya da haber linkini ver. Link ya da hesap uydurma;
emin değilsen ekleme. Kişisel bilgi (gerçek isim, telefon, e-posta, adres) YAZMA.
Sadece şu JSON'u döndür:
{"brands": [{"brand": "...", "handle": "kullaniciadi", "evidence_url": "https://..."}],
 "influencers": [{"handle": "kullaniciadi", "niche": "kamp/outdoor", "worked_with": ["Marka"],
                  "evidence_url": "https://...", "approx_followers": "50K"}]}"""

RECO_SYSTEM = """Sen bir influencer pazarlama stratejistisin; pazaryeri satıcısına (KOBİ) öneri veriyorsun. Türkçe yaz.
Sana ürün, müşteri sesi (övgüler/şikâyetler), rakipler ve rakiplerin Instagram işbirliği verisi veriliyor.
- recommendations: en fazla 6 influencer. Sadece verilen listedeki hesaplardan seç. tier: nano (<10K),
  micro (10-100K), mid (100K-500K), macro (500K+) ya da bilinmiyor. why_fit: ürün ve kitleyle uyumu.
  past_collabs: veride geçen markalar. format: reels / story / gönderi / canlı yayın. KOBİ bütçesine uygunluğu düşün.
- campaigns: 3-4 kampanya fikri. Rakiplerin yaptığı işbirliklerinden ders çıkar, müşterinin en büyük
  şikâyetini gideren ve en çok övülen özelliği öne çıkaran fikirler. Her biri: name, idea, format, hook (ilk 3 sn),
  hashtags (#reklam zorunlu), kpi, budget_band (düşük/orta/yüksek).
- insights: rakiplerin influencer stratejisi hakkında 2-4 kısa gözlem.
Üründe olmayan özellik ya da teyit edilmemiş hizmet vaat etme. Kişisel bilgi yazma."""

RECO_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["insights", "recommendations", "campaigns"],
    "properties": {
        "insights": {"type": "array", "items": {"type": "string"}},
        "recommendations": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["handle", "tier", "why_fit", "past_collabs", "format"],
            "properties": {"handle": {"type": "string"}, "tier": {"type": "string"}, "why_fit": {"type": "string"},
                           "past_collabs": {"type": "array", "items": {"type": "string"}}, "format": {"type": "string"}}}},
        "campaigns": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["name", "idea", "format", "hook", "hashtags", "kpi", "budget_band"],
            "properties": {"name": {"type": "string"}, "idea": {"type": "string"}, "format": {"type": "string"},
                           "hook": {"type": "string"}, "hashtags": {"type": "array", "items": {"type": "string"}},
                           "kpi": {"type": "string"}, "budget_band": {"type": "string"}}}},
    },
}


def _clean_handle(h) -> str | None:
    h = str(h or "").strip().lstrip("@").split("/")[-1].split("?")[0].lower()
    return h if re.fullmatch(r"[a-z0-9._]{2,30}", h) else None


def _num(v) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


async def discover(wiro: WiroClient, product: dict, competitors: list, model: str) -> tuple[dict, str | None]:
    brands = [b for b in dict.fromkeys([product.get("brand")] + [c.get("brand") for c in competitors or []]) if b]
    prompt = (f"Ürün: {product.get('name')}\nÜrün markası: {product.get('brand') or '?'}\n"
              f"Rakip markalar: {', '.join(brands[1:]) or '-'}\nKategori: {product.get('category') or ''}")
    try:
        res = await wiro.llm(model, prompt, system=DISCOVER_SYSTEM, web_search=True, thinking="low", timeout=120)
    except WiroError as e:
        return {"brands": [], "influencers": []}, f"wiro:{e.reason}"
    data = res.json() if isinstance(res.json(), dict) else {}
    out_b, out_i, seen = [], [], set()
    for b in data.get("brands") or []:
        h = _clean_handle((b or {}).get("handle"))
        if h and h not in seen:
            seen.add(h)
            out_b.append({"brand": b.get("brand"), "handle": h, "evidence_url": b.get("evidence_url"), "source": "web"})
    for i in data.get("influencers") or []:
        h = _clean_handle((i or {}).get("handle"))
        if h and h not in seen:
            seen.add(h)
            out_i.append({"handle": h, "niche": i.get("niche"), "worked_with": i.get("worked_with") or [],
                          "evidence_url": i.get("evidence_url"), "approx_followers": i.get("approx_followers"),
                          "source": "web"})
    return {"brands": out_b, "influencers": out_i}, None


def _profile_summary(p: dict) -> dict:
    posts = p.get("latestPosts") or []
    likes = [x.get("likesCount") for x in posts if isinstance(x.get("likesCount"), int) and x["likesCount"] >= 0]
    followers = _num(p.get("followersCount"))
    avg = sum(likes) / len(likes) if likes else None
    return {"followers": followers, "avg_likes": round(avg) if avg else None,
            "engagement_pct": round(avg / followers * 100, 2) if avg and followers else None,
            "is_business": p.get("isBusinessAccount"), "verified": p.get("verified")}


def collabs_from_posts(brand_handle: str, posts: list[dict]) -> list[dict]:
    """Marka hesabının reklam etiketli gönderilerinde etiketlenen ya da anılan hesaplar."""
    found: dict[str, dict] = {}
    for post in posts:
        cap = post.get("caption") or ""
        tagged = [t.get("username") if isinstance(t, dict) else t for t in (post.get("taggedUsers") or [])]
        coauthors = [c.get("username") if isinstance(c, dict) else c for c in (post.get("coauthorProducers") or [])]
        is_ad = bool(AD_TAGS.search(cap)) or bool(post.get("isSponsored")) or bool(coauthors) or bool(post.get("paidPartnership"))
        if not is_ad:
            continue
        for h in tagged + coauthors + HANDLE.findall(cap):
            h = _clean_handle(h)
            if h and h != brand_handle:
                found.setdefault(h, {"handle": h, "worked_with": [brand_handle], "evidence_url": post.get("url"),
                                     "source": "instagram"})
    return list(found.values())


async def enrich_with_apify(pool: ApifyPool, data: dict, max_brands: int = 5, max_people: int = 12) -> tuple[dict, str | None]:
    if not pool.states:
        return data, "no_apify_tokens"
    brand_handles = [b["handle"] for b in data["brands"]][:max_brands]
    try:
        items = await pool.run_actor(PROFILE_ACTOR, {"usernames": brand_handles}, timeout=150) if brand_handles else []
    except ApifyError as e:
        return data, f"apify:{e.reason}"
    by_h = {(_clean_handle(p.get("username")) or ""): p for p in items}
    for b in data["brands"]:
        p = by_h.get(b["handle"])
        if p:
            b.update(_profile_summary(p))
            for c in collabs_from_posts(b["handle"], p.get("latestPosts") or []):
                existing = next((i for i in data["influencers"] if i["handle"] == c["handle"]), None)
                if existing:
                    existing["worked_with"] = list(dict.fromkeys((existing.get("worked_with") or []) + [b.get("brand") or b["handle"]]))
                    existing["source"] = "web+instagram"
                else:
                    data["influencers"].append({**c, "worked_with": [b.get("brand") or b["handle"]]})
    people = [i["handle"] for i in data["influencers"]][:max_people]
    if people:
        try:
            items = await pool.run_actor(PROFILE_ACTOR, {"usernames": people}, timeout=150)
            by_h = {(_clean_handle(p.get("username")) or ""): p for p in items}
            for i in data["influencers"]:
                if i["handle"] in by_h:
                    i.update(_profile_summary(by_h[i["handle"]]))
        except ApifyError as e:
            return data, f"apify:{e.reason}"
    return data, None


async def recommend(wiro: WiroClient, kit: dict, data: dict, model: str) -> tuple[dict | None, str | None]:
    i = kit.get("insights") or {}
    ctx = {
        "urun": (kit.get("product") or {}).get("name"), "kategori": kit.get("category"),
        "fiyat": (kit.get("price_position") or {}).get("this"),
        "ovulenler": [x.get("title") for x in i.get("praises") or []],
        "sikayetler": [x.get("title") for x in i.get("complaints") or []],
        "rakipler": [c.get("name") for c in kit.get("competitors") or []],
        "marka_hesaplari": data.get("brands"), "influencerlar": data.get("influencers"),
    }
    try:
        res = await wiro.llm(model, f"VERİ: {ctx}", system=RECO_SYSTEM, schema=RECO_SCHEMA,
                             schema_name="influencer_plan", thinking="low", timeout=120)
    except WiroError as e:
        return None, f"wiro:{e.reason}"
    out = res.json()
    if not isinstance(out, dict):
        return None, "wiro:unparseable_output"
    known = {x["handle"]: x for x in data.get("influencers") or []}
    recs = []
    for r in out.get("recommendations") or []:
        h = _clean_handle(r.get("handle"))
        if h in known:  # sadece bulunan hesaplardan öneri: model hesap uyduramaz
            recs.append({**r, "handle": h, **{k: known[h].get(k) for k in
                         ("followers", "avg_likes", "engagement_pct", "evidence_url", "approx_followers", "source")}})
    out["recommendations"] = recs
    for c in out.get("campaigns") or []:
        tags = [t if t.startswith("#") else "#" + t for t in c.get("hashtags") or []]
        if "#reklam" not in [t.lower() for t in tags]:
            tags.insert(0, "#reklam")  # reklam etiketini zorunlu tut (yanıltıcı reklam olmasın)
        c["hashtags"] = tags
    return out, None


async def build(wiro: WiroClient, pool: ApifyPool, kit: dict, model: str) -> dict:
    product = {**(kit.get("product") or {}), "category": kit.get("category")}
    data, err1 = await discover(wiro, product, kit.get("competitors") or [], model)
    data, err2 = await enrich_with_apify(pool, data)
    data["influencers"] = commercial_only(data["influencers"])
    plan, err3 = await recommend(wiro, kit, data, model) if (data["brands"] or data["influencers"]) else (None, "no_accounts_found")
    return {"brands": data["brands"], "influencers": data["influencers"], "plan": plan,
            "apify_used": err2 is None, "errors": {k: v for k, v in (("discover", err1), ("apify", err2), ("plan", err3)) if v},
            "computed_at": time.time()}
