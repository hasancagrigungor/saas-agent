"""Platform & Ciro: kategori komisyonları, eşit kâr fiyatı ve satış/ciro tahmini.

1) Komisyon: Wiro web araması ürünün kategorisi için Trendyol, Hepsiburada, Amazon ve n11
   komisyon oranlarını kaynak linkiyle bulur. Sonuç data/kits.db 'commissions' tablosuna yazılır,
   aynı kategori 30 gün tekrar aranmaz (veritabanı zamanla kendiliğinden dolar).
2) Fiyat: satıcının eline geçen tutarı platformlar arasında eşitleyen fiyat
      net_A = P_A * (1 - c_A) - sabit_A
      P_B   = (net_A + sabit_B) / (1 - c_B)
   ve Akakçe/pazar aralığıyla karşılaştırma.
3) Satış tahmini (sezgisel, kalibre edilmemiş): yorum sayısı / yorum bırakma oranı aralığı
   (%1-%5) ≈ toplam satış; son 30 gün yorum tarihleri ya da sayfadaki "X kişi aldı" sinyalleri
   aylık hıza çevrilir. Her sayı aralık olarak ve varsayımlarıyla gösterilir.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

from .wiro.client import WiroClient, WiroError

PLATFORMS = ("Trendyol", "Hepsiburada", "Amazon", "n11")
HOST_TO_PLATFORM = {"trendyol.com": "Trendyol", "hepsiburada.com": "Hepsiburada", "amazon.com.tr": "Amazon",
                    "n11.com": "n11"}
CACHE_DAYS = 30
REVIEW_RATE = (0.01, 0.05)  # alıcıların yorum bırakma oranı aralığı (varsayım)
LIFETIME_MONTHS = 24  # tarih yoksa toplam yorumların yayıldığı varsayılan süre (temkinli)

SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["rates"],
    "properties": {"rates": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["platform", "category_matched", "rate_pct", "fixed_fee_try", "source_url", "note"],
        "properties": {
            "platform": {"type": "string", "enum": list(PLATFORMS)},
            "category_matched": {"type": "string"},
            "rate_pct": {"type": ["number", "null"]},
            "fixed_fee_try": {"type": ["number", "null"]},
            "source_url": {"type": ["string", "null"]},
            "note": {"type": "string"},
        }}}},
}

SYSTEM = """Türkiye pazaryeri satıcı ücretleri uzmanısın. Web'de ara.
Verilen ürün kategorisi için Trendyol, Hepsiburada, Amazon Türkiye ve n11'in GÜNCEL kategori satış komisyon
oranını (KDV hariç, %) bul. Resmi satıcı sayfaları, komisyon tabloları ve güncel satıcı rehberleri tercih et.
- category_matched: platformun kategori ağacında eşleştirdiğin kategori adı.
- rate_pct: yüzde olarak sayı (ör. 21.5). Bulamazsan null yaz, TAHMİN ETME.
- fixed_fee_try: sipariş başına sabit hizmet bedeli (TL) biliniyorsa, yoksa null.
- source_url: oranı gördüğün sayfanın linki (gerçek, aramada gördüğün).
- note: kısa not (ör. "fiyat aralığına göre değişir", "KDV hariç").
Sadece şu biçimde JSON döndür:
{"rates": [{"platform": "Trendyol", "category_matched": "...", "rate_pct": 16.0, "fixed_fee_try": null,
            "source_url": "https://...", "note": "..."}, ... Hepsiburada, Amazon, n11]}"""


def _db() -> Path:
    return Path(os.environ.get("KITS_DB_PATH", "data/kits.db"))


def _con() -> sqlite3.Connection:
    p = _db()
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(p)
    con.execute("""CREATE TABLE IF NOT EXISTS commissions (
        platform TEXT, category TEXT, category_matched TEXT, rate_pct REAL, fixed_fee_try REAL,
        source_url TEXT, note TEXT, method TEXT, fetched_at REAL, PRIMARY KEY (platform, category))""")
    return con


def _platform_name(k: str) -> str | None:
    k = (k or "").lower()
    if "trendyol" in k:
        return "Trendyol"
    if "hepsi" in k:
        return "Hepsiburada"
    if "amazon" in k:
        return "Amazon"
    if "n11" in k:
        return "n11"
    return None


def normalize_rates(data) -> list[dict]:
    """Model farklı biçimler döndürebiliyor: {"rates": [...]}, {"platforms": {"trendyol": {...}}}, [...]."""
    items: list[dict] = []
    if isinstance(data, dict):
        if isinstance(data.get("rates"), list):
            items = data["rates"]
        else:
            src = data.get("platforms") if isinstance(data.get("platforms"), dict) else data
            for k, v in src.items():
                if isinstance(v, dict) and _platform_name(k):
                    items.append({**v, "platform": v.get("platform") or k})
    elif isinstance(data, list):
        items = data
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        name = _platform_name(str(it.get("platform", "")))
        if name:
            out.append({**it, "platform": name})
    return out


def _norm_cat(c: str | None) -> str:
    return re.sub(r"\s+", " ", (c or "").strip().lower())


def cached_rates(category: str) -> list[dict]:
    cutoff = time.time() - CACHE_DAYS * 86400
    with _con() as con:
        rows = con.execute(
            "SELECT platform, category_matched, rate_pct, fixed_fee_try, source_url, note, method, fetched_at "
            "FROM commissions WHERE category = ? AND fetched_at >= ?", (_norm_cat(category), cutoff)).fetchall()
    return [dict(zip(("platform", "category_matched", "rate_pct", "fixed_fee_try", "source_url", "note", "method",
                      "fetched_at"), r)) for r in rows]


def save_rates(category: str, rates: list[dict], method: str = "wiro_web") -> None:
    with _con() as con:
        for r in rates:
            con.execute("INSERT OR REPLACE INTO commissions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (r["platform"], _norm_cat(category), r.get("category_matched"), r.get("rate_pct"),
                         r.get("fixed_fee_try"), r.get("source_url"), r.get("note"), method, time.time()))


def all_rates(limit: int = 300) -> list[dict]:
    with _con() as con:
        rows = con.execute("SELECT platform, category, category_matched, rate_pct, fixed_fee_try, source_url, note, "
                           "method, fetched_at FROM commissions ORDER BY fetched_at DESC LIMIT ?", (limit,)).fetchall()
    keys = ("platform", "category", "category_matched", "rate_pct", "fixed_fee_try", "source_url", "note", "method",
            "fetched_at")
    return [dict(zip(keys, r)) for r in rows]


def _valid(r: dict) -> dict:
    rate = r.get("rate_pct")
    if not isinstance(rate, (int, float)) or not (0 < rate < 50):
        rate = None
    fee = r.get("fixed_fee_try")
    if not isinstance(fee, (int, float)) or not (0 <= fee < 500):
        fee = None
    url = r.get("source_url") if isinstance(r.get("source_url"), str) and r["source_url"].startswith("http") else None
    return {**r, "rate_pct": rate, "fixed_fee_try": fee, "source_url": url}


async def lookup_rates(wiro: WiroClient, category: str, product_name: str,
                       model: str = "google/gemini-3-8-flash") -> tuple[list[dict], str | None]:
    """Önce önbellek, yoksa Wiro web araması. Döner: (oranlar, hata)."""
    if not category:
        return [], "no_category"
    hit = cached_rates(category)
    if len(hit) >= len(PLATFORMS):
        return hit, None
    if not wiro.enabled:
        return hit, "no_wiro_key"
    prompt = f"Ürün: {product_name}\nKategori: {category}\nYıl: {datetime.now().year}"
    try:
        res = await wiro.llm(model, prompt, system=SYSTEM, web_search=True, thinking="low", timeout=120)
    except WiroError as e:
        return hit, f"wiro:{e.reason}"
    items = normalize_rates(res.json())
    if not items:
        return hit, "wiro:unparseable_output"
    rates = []
    for it in items:
        if isinstance(it, dict) and it.get("platform") in PLATFORMS:
            rates.append(_valid(it))
    save_rates(category, [r for r in rates if r.get("rate_pct") is not None])
    for r in rates:
        r.setdefault("method", "wiro_web")
        r.setdefault("fetched_at", time.time())
    return rates, None


# ---------- satış sinyalleri ----------
_NUM = r"(\d{1,3}(?:[.,]\d{3})*|\d+(?:[.,]\d+)?)\s*(bin|b|k)?"


def _num(s: str, suffix: str | None) -> float:
    s = s.replace(".", "").replace(",", ".") if re.search(r"\d[.,]\d{3}\b", s) else s.replace(",", ".")
    v = float(s)
    return v * 1000 if suffix and suffix.lower() in ("bin", "b", "k") else v


def sales_signals(text: str) -> dict:
    """Sayfa metnindeki sosyal kanıt: 'son 3 günde 500+ kişi aldı', '12 bin favori', 'X sepette'."""
    out: dict = {}
    t = (text or "").lower()
    m = re.search(r"son\s+(\d+)\s*(gün|saat)\w*\s*(?:içinde|de|da)?\s*" + _NUM + r"\+?\s*(?:kişi|adet|ürün)?\s*(?:satın\s*)?(?:aldı|satıldı|sipariş)", t)
    if m:
        days = int(m.group(1)) / (24 if m.group(2) == "saat" else 1)
        out["recent_buyers"] = {"count": _num(m.group(3), m.group(4)), "days": max(days, 1 / 24), "text": m.group(0)[:80]}
    m = re.search(_NUM + r"\+?\s*(?:kişi\s*)?favori", t) or re.search(r"(\d+(?:[.,]\d+)?)\s*(b)\b\s*kişi\s*favoriledi", t)
    if m:
        out["favorites"] = _num(m.group(1), m.group(2))
    m = re.search(_NUM + r"\+?\s*kişi(?:nin)?\s*sepet", t)
    if m:
        out["in_carts"] = _num(m.group(1), m.group(2))
    return out


_TR_MONTHS = ["ocak", "şubat", "mart", "nisan", "mayıs", "haziran", "temmuz", "ağustos", "eylül", "ekim", "kasım", "aralık"]


def _parse_date(s) -> datetime | None:
    """Yorum tarihleri serbest metin: 2026-11-20, 20.11.2026, 20 Kasım 2026."""
    if not s:
        return None
    s = str(s).strip().lower()
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        y, mo, d = map(int, m.groups())
    else:
        m = re.search(r"(\d{1,2})[./](\d{1,2})[./](\d{4})", s)
        if m:
            d, mo, y = map(int, m.groups())
        else:
            m = re.search(r"(\d{1,2})\s+(" + "|".join(_TR_MONTHS) + r")\s+(\d{4})", s)
            if not m:
                return None
            d, mo, y = int(m.group(1)), _TR_MONTHS.index(m.group(2)) + 1, int(m.group(3))
    try:
        return datetime(y, mo, d)
    except ValueError:
        return None


def estimate_sales(review_count: float | None, reviews: list[dict], signals: dict, source: str | None = None,
                   confidence: str | None = None) -> dict:
    """Aylık satış adedi aralığı ve varsayımlar. Hiç sinyal yoksa None aralık döner."""
    assumptions, basis = [], None
    lo = hi = None
    if signals.get("recent_buyers"):
        rb = signals["recent_buyers"]
        per_day = rb["count"] / rb["days"]
        lo, hi = per_day * 30 * 0.7, per_day * 30 * 1.2
        basis = "sayfadaki satın alma sinyali"
        assumptions.append(f"Sayfada \"{rb['text']}\" yazıyor; günlük hız 30 güne ölçeklendi (±).")
    else:
        now = datetime.now()
        dated = [d for d in (_parse_date(r.get("date")) for r in reviews if r.get("source_role") in ("origin", "reviews")) if d]
        recent = [d for d in dated if d >= now - timedelta(days=30)]
        if len(dated) >= 5 and recent:
            per_month_reviews = len(recent)
            # örneklem: çektiğimiz yorumlar toplamın bir kısmı -> toplam yorum sayısına oranla büyüt
            scale = (review_count / len(dated)) if review_count and review_count > len(dated) else 1
            monthly_reviews = per_month_reviews * scale
            basis = "son 30 gün yorum hızı"
            assumptions.append(f"Örnek {len(dated)} yorumun {len(recent)} tanesi son 30 günde; toplam {int(review_count or len(dated))} yoruma ölçeklendi.")
        elif review_count:
            monthly_reviews = review_count / LIFETIME_MONTHS
            basis = f"toplam yorum sayısı · {source}" if source else "toplam yorum sayısı"
            assumptions.append(f"Toplam {int(review_count)} değerlendirmenin{(' (' + source + ')') if source else ''} {LIFETIME_MONTHS} aya eşit yayıldığı varsayıldı "
                               f"(yorum tarihleri yetersiz; ürün daha yeniyse satış daha yüksektir).")
        else:
            return {"monthly_units": None, "basis": None, "assumptions": ["Yorum sayısı ya da satış sinyali bulunamadı."],
                    "signals": signals}
        lo, hi = monthly_reviews / REVIEW_RATE[1], monthly_reviews / REVIEW_RATE[0]
        assumptions.append(f"Alıcıların %{int(REVIEW_RATE[0]*100)}–%{int(REVIEW_RATE[1]*100)}'inin yorum bıraktığı varsayıldı.")
    assumptions.append("Kalibre edilmemiş sezgisel tahmindir; gerçek satış verisi yerine geçmez.")
    if confidence is None:
        confidence = "orta" if basis == "sayfadaki satın alma sinyali" or basis == "son 30 gün yorum hızı" else "düşük"
    return {"monthly_units": [round(lo), round(hi)], "basis": basis, "assumptions": assumptions, "signals": signals,
            "confidence": confidence}


# ---------- fiyat ve ciro ----------
def platform_of(url: str) -> str | None:
    h = (urlparse(url).hostname or "").removeprefix("www.")
    return next((p for d, p in HOST_TO_PLATFORM.items() if h.endswith(d)), None)


def build_table(base_platform: str | None, base_price: float | None, rates: list[dict],
                market_low: float | None, market_high: float | None, units: list[int] | None) -> list[dict]:
    by = {r["platform"]: r for r in rates}
    if base_platform:
        base = by.get(base_platform) or {}
        c_a, f_a = base.get("rate_pct"), base.get("fixed_fee_try") or 0
    else:
        c_a, f_a = 0.0, 0  # kendi sitesi / komisyonsuz mağaza: fiyatın tamamı satıcıda
    net = base_price * (1 - c_a / 100) - f_a if base_price and c_a is not None else None
    rows = []
    for p in PLATFORMS:
        r = by.get(p, {"platform": p})
        c = r.get("rate_pct")
        fee = r.get("fixed_fee_try") or 0
        price = None
        if net is not None and c is not None:
            price = round((net + fee) / (1 - c / 100), 2)
        elif p == base_platform:
            price = base_price
        warn = None
        if price and market_high and price > market_high * 1.05:
            warn = "piyasanın üstünde"
        elif price and market_low and price < market_low * 0.95:
            warn = "piyasanın altında"
        row = {"platform": p, "rate_pct": c, "fixed_fee_try": r.get("fixed_fee_try"), "source_url": r.get("source_url"),
               "category_matched": r.get("category_matched"), "note": r.get("note"), "is_base": p == base_platform,
               "price": price, "net_per_unit": round(net, 2) if net is not None and c is not None else None, "warn": warn}
        if units and price:
            row["revenue"] = [round(units[0] * price), round(units[1] * price)]
            if c is not None:
                row["net_revenue"] = [round(units[0] * (price * (1 - c / 100) - fee)), round(units[1] * (price * (1 - c / 100) - fee))]
        rows.append(row)
    return rows


REVIEWS_SYSTEM = """Türkiye pazaryerlerini araştırıyorsun. Web'de ara.
Verilen ürünün (aynı model) Trendyol, Hepsiburada, Amazon Türkiye ve n11'deki ürün sayfalarında görünen
değerlendirme/yorum sayısını ve ortalama puanını bul. Ayrıca aynı kategorideki benzer ürünlerin tipik
değerlendirme sayısını (medyan) tahmin et. Görmediğin sayıyı yazma; bilmiyorsan null.
Sadece JSON: {"listings": [{"platform": "Trendyol", "review_count": 1234, "rating": 4.5, "url": "https://..."}],
 "category_typical_review_count": 300}"""


async def resolve_review_count(wiro: WiroClient, kit: dict, model: str) -> tuple[float | None, str | None, str, list]:
    """Satış tahmini için değerlendirme sayısı: 5 kademeli yedek senaryo.
    Döner: (sayı, kaynak açıklaması, güven, kaynak linkleri)."""
    p = kit.get("product") or {}
    market = kit.get("market") or []
    origin = next((m for m in market if m.get("origin")), {})
    # 1) bu sayfa
    own = max([x for x in (origin.get("review_count"), p.get("review_count"), p.get("rating_count")) if x] or [0])
    if own:
        return own, None, "orta", []
    # 2) aynı ürünün diğer satıcıları (site başına en büyük, toplam)
    by_site: dict[str, float] = {}
    for m in market:
        if not m.get("origin") and m.get("review_count") and m.get("same_product") != "no":
            by_site[m.get("site") or "?"] = max(by_site.get(m.get("site") or "?", 0), m["review_count"])
    if by_site:
        return sum(by_site.values()), f"diğer satıcılar: {', '.join(by_site)}", "düşük", []
    # 3) pazaryeri arama taraması (Arama & Rekabet)
    ref_counts, all_counts = [], []
    for srch in ((kit.get("ranking") or {}).get("searches") or []):
        for it in srch.get("items") or []:
            if it.get("review_count"):
                all_counts.append(it["review_count"])
                if it.get("is_reference") == "yes":
                    ref_counts.append(it["review_count"])
    if ref_counts:
        return max(ref_counts), "pazaryeri aramasında aynı ürün", "düşük", []
    # 4) Wiro web araması: pazaryerlerindeki değerlendirme sayıları
    typical = None
    if wiro.enabled:
        try:
            res = await wiro.llm(model, f"Ürün: {p.get('name')} (marka: {p.get('brand') or '?'})\nKategori: {kit.get('category') or ''}",
                                 system=REVIEWS_SYSTEM, web_search=True, thinking="low", timeout=120)
            d = res.json() if isinstance(res.json(), dict) else {}
            per: dict[str, float] = {}
            links = []
            for li in d.get("listings") or []:
                n = li.get("review_count") if isinstance(li, dict) else None
                if isinstance(n, (int, float)) and 0 < n < 5_000_000:
                    per[str(li.get("platform"))] = max(per.get(str(li.get("platform")), 0), n)
                    if isinstance(li.get("url"), str) and li["url"].startswith("http"):
                        links.append(li["url"])
            if per:
                return sum(per.values()), f"web araması: {', '.join(per)}", "düşük", links
            t = d.get("category_typical_review_count")
            typical = t if isinstance(t, (int, float)) and 0 < t < 1_000_000 else None
        except WiroError:
            pass
    # 5) kategori medyanı (arama sonuçları ya da web tahmini)
    if all_counts:
        all_counts.sort()
        return all_counts[len(all_counts) // 2], "kategori medyanı (arama sonuçları)", "çok düşük", []
    if typical:
        return typical, "kategori tipik değeri (web tahmini)", "çok düşük", []
    return None, None, "yok", []


async def compute(wiro: WiroClient, kit: dict, origin_text: str = "", model: str = "google/gemini-3-8-flash") -> dict:
    p = kit.get("product") or {}
    pos = kit.get("price_position") or {}
    category = kit.get("category") or p.get("name")
    rates, err = await lookup_rates(wiro, category, p.get("name") or "", model=model)
    origin = next((m for m in kit.get("market") or [] if m.get("origin")), {})
    base_platform = platform_of(origin.get("url") or "") or platform_of(kit.get("url") or "")
    base_price = origin.get("price") or pos.get("this") or p.get("price")
    signals = kit.get("sales_signals") or sales_signals(origin_text)
    review_count, rc_source, rc_conf, rc_links = (None, None, None, [])
    if not signals.get("recent_buyers"):
        review_count, rc_source, rc_conf, rc_links = await resolve_review_count(wiro, kit, model)
    sales = estimate_sales(review_count, kit.get("reviews") or [], signals, source=rc_source,
                           confidence=rc_conf if rc_source else None)
    sales["sources"] = rc_links
    table = build_table(base_platform, base_price, rates, pos.get("low"), pos.get("high"), sales.get("monthly_units"))
    return {"category": category, "base_platform": base_platform, "base_price": base_price,
            "review_count": review_count, "sales": sales, "rows": table, "error": err, "computed_at": time.time()}
