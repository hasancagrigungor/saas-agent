import json

import httpx

from app import influencers as inf
from app.fetch.apify_pool import ApifyPool
from app.wiro.client import WiroClient


def wiro_seq(answers, calls):
    def handler(req):
        body = json.loads(req.content)
        calls.append(body)
        text = json.dumps(answers[min(len(calls) - 1, len(answers) - 1)])
        return httpx.Response(200, json={"result": True, "tasklist": [{"id": "1", "status": "task_postprocess_end",
                                                                       "pexit": "0", "debugoutput": text}]})
    return WiroClient("K", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


DISCOVERED = {
    "brands": [{"brand": "Stanley", "handle": "@stanley_brand", "evidence_url": "https://instagram.com/stanley_brand"},
               {"brand": "Thermos", "handle": "thermostr", "evidence_url": None}],
    "influencers": [{"handle": "kampci.ayse", "niche": "kamp", "worked_with": ["Stanley"],
                     "evidence_url": "https://www.instagram.com/p/abc/", "approx_followers": "48K"},
                    {"handle": "bad handle!!", "niche": "x"}],
}
PLAN = {
    "insights": ["Rakipler kamp içerik üreticileriyle çalışıyor."],
    "recommendations": [{"handle": "kampci.ayse", "tier": "micro", "why_fit": "Kamp kitlesi", "past_collabs": ["Stanley"], "format": "reels"},
                        {"handle": "uydurma.hesap", "tier": "macro", "why_fit": "-", "past_collabs": [], "format": "story"}],
    "campaigns": [{"name": "Sabah kahvesi testi", "idea": "12 saat sonra sıcaklık ölçümü", "format": "reels",
                   "hook": "12 saat önce doldurdum…", "hashtags": ["kamp", "#termos"], "kpi": "tıklama", "budget_band": "düşük"}],
}


def test_collabs_only_from_ad_posts():
    posts = [
        {"caption": "Yeni sezon #reklam @kampci.ayse ile", "taggedUsers": [{"username": "kampci.ayse"}], "url": "u1"},
        {"caption": "Ürün tanıtımı", "taggedUsers": [{"username": "rastgele.kisi"}], "url": "u2"},
        {"caption": "Ortak gönderi", "coauthorProducers": [{"username": "outdoor.mehmet"}], "url": "u3"},
    ]
    got = {c["handle"] for c in inf.collabs_from_posts("stanley_brand", posts)}
    assert got == {"kampci.ayse", "outdoor.mehmet"}


async def test_build_without_apify_filters_invented_handles_and_forces_reklam_tag():
    calls = []
    w = wiro_seq([DISCOVERED, PLAN], calls)
    out = await inf.build(w, ApifyPool([]), {"product": {"name": "Stanley Termos", "brand": "Stanley"},
                                              "competitors": [{"brand": "Thermos"}], "insights": {}}, "m")
    assert calls[0]["webSearch"] == "true"
    assert [b["handle"] for b in out["brands"]] == ["stanley_brand", "thermostr"]
    assert [i["handle"] for i in out["influencers"]] == ["kampci.ayse"]  # geçersiz kullanıcı adı atıldı
    recs = out["plan"]["recommendations"]
    assert [r["handle"] for r in recs] == ["kampci.ayse"]  # model listede olmayan hesap uyduramaz
    assert recs[0]["evidence_url"] == "https://www.instagram.com/p/abc/"
    assert out["plan"]["campaigns"][0]["hashtags"][0] == "#reklam"
    assert out["apify_used"] is False and out["errors"]["apify"] == "no_apify_tokens"


async def test_apify_enrichment_resolves_brand_finds_creators_and_drops_private():
    def apify_handler(req):
        path, body = req.url.path, json.loads(req.content)
        if "instagram-search-scraper" in path:
            return httpx.Response(201, json=[
                {"username": "stanley_brand_fake", "error": "not_found"},
                {"username": "stanleyturkiye", "followersCount": 85000, "isBusinessAccount": True, "private": False},
                {"username": "stanleyfan", "followersCount": 120, "private": False}])
        if "instagram-hashtag-scraper" in path:
            return httpx.Response(201, json=[
                {"ownerUsername": "dag.ali", "caption": "Stanley ile kamp #işbirliği", "url": "https://instagram.com/p/a"},
                {"ownerUsername": "gizli.kisi", "caption": "#reklam stanley", "url": "https://instagram.com/p/b"},
                {"ownerUsername": "normal.kisi", "caption": "Termosum çok iyi", "url": "https://instagram.com/p/c"}])
        users = body["usernames"]
        if users == ["stanleyturkiye"]:
            return httpx.Response(201, json=[{"username": "stanleyturkiye", "followersCount": 85000, "latestPosts": [
                {"caption": "#reklam @kamp.ayse", "url": "https://instagram.com/p/d", "likesCount": 900}]}])
        return httpx.Response(201, json=[
            {"username": "dag.ali", "followersCount": 20000, "latestPosts": [{"likesCount": 800}, {"likesCount": 1200}]},
            {"username": "gizli.kisi", "followersCount": 50000, "private": True},
            {"username": "kamp.ayse", "followersCount": 4000, "isBusinessAccount": True, "latestPosts": [{"likesCount": 200}]}])
    pool = ApifyPool(["T"], client=httpx.AsyncClient(transport=httpx.MockTransport(apify_handler)))
    data = {"brands": [{"brand": "Stanley", "handle": "stanley_brand_fake", "source": "web"}], "influencers": [],
            "category": "Termos"}
    out, err = await inf.enrich_with_apify(pool, data)
    assert err is None
    assert [b["handle"] for b in out["brands"]] == ["stanleyturkiye"] and out["brands"][0]["followers"] == 85000
    got = {p["handle"]: p for p in out["influencers"]}
    assert set(got) == {"dag.ali", "kamp.ayse"}  # gizli hesap ve reklamsız gönderi sahibi atıldı
    assert got["dag.ali"]["engagement_pct"] == 5.0 and got["dag.ali"]["evidence_url"] == "https://instagram.com/p/a"
    assert got["kamp.ayse"]["worked_with"] == ["Stanley"]

def test_commercial_only_drops_accounts_without_evidence():
    people = [{"handle": "kanitli", "evidence_url": "https://instagram.com/p/1"},
              {"handle": "isletme", "is_business": True},
              {"handle": "kisisel.hesap", "evidence_url": None, "bio": "özel bilgi"}]
    kept = inf.commercial_only(people)
    assert [p["handle"] for p in kept] == ["kanitli", "isletme"]
    assert "bio" not in kept[0]  # fazladan alan taşınmaz


def test_influencer_people_never_persisted(tmp_path):
    import time as _t
    from fastapi.testclient import TestClient
    from app.jobs import Job
    from app.main import app

    calls = []
    w = wiro_seq([DISCOVERED, PLAN], calls)
    with TestClient(app) as c:
        store = app.state.jobs
        job = Job(id="infkit", url="https://hb.com/p", status="done",
                  result={"ok": True, "product": {"name": "Stanley", "brand": "Stanley"}, "competitors": [], "insights": {}})
        store.jobs[job.id] = job
        store._save(job)
        app.state.services.wiro = w
        r = c.post("/api/kits/infkit/influencers")
        assert r.status_code == 200 and r.json()["people"]["recommendations"][0]["handle"] == "kampci.ayse"
        # kalıcı kayıtta ve herkese açık iş API'sinde kullanıcı adı yok
        import sqlite3
        raw = sqlite3.connect(store.db).execute("SELECT result FROM kits WHERE id='infkit'").fetchone()[0]
        assert "kampci.ayse" not in raw and "Sabah kahvesi testi" in raw
        assert "kampci.ayse" not in c.get("/api/jobs/infkit").text
        # bellekte varken sekmede görünür, süre dolunca görünmez
        assert "@kampci.ayse" in c.get("/kit/infkit/panes").text
        until, people = inf._EPHEMERAL["infkit"]
        inf._EPHEMERAL["infkit"] = (_t.time() - 1, people)
        panes = c.get("/kit/infkit/panes").text
        assert "@kampci.ayse" not in panes and "saklama süresi doldu" in panes and "Sabah kahvesi testi" in panes


def test_purge_old_stored_people(tmp_path):
    from app.jobs import Job, JobStore
    store = JobStore(tmp_path / "k.db")
    store._save(Job(id="old", url="u", status="done", result={"ok": True, "influencers": {
        "influencers": [{"handle": "x.y"}], "plan": {"recommendations": [{"handle": "x.y"}], "campaigns": [{"name": "C"}]}}}))
    assert store.purge_influencer_people() == 1
    r = JobStore(tmp_path / "k.db").get("old").result["influencers"]
    assert "influencers" not in r and "recommendations" not in r["plan"] and r["plan"]["campaigns"][0]["name"] == "C"



def test_suspicious_engagement_flagged():
    assert inf.is_suspicious(1598, 88.38) is True       # gerçek dışı yüksek
    assert inf.is_suspicious(1_228_616, 0.01) is True    # büyük hesap, sıfıra yakın etkileşim
    assert inf.is_suspicious(20000, 5.0) is False
    assert inf.is_suspicious(None, None) is False
    assert inf._profile_summary({"followersCount": 1000, "latestPosts": [{"likesCount": 900}]})["suspicious"] is True


def test_pick_posts_prefers_ad_posts_then_likes():
    posts = [{"url": "u1", "displayUrl": "i1", "caption": "güzel gün", "likesCount": 900},
             {"url": "u2", "displayUrl": "i2", "caption": "Termos #işbirliği", "likesCount": 50, "type": "Video", "videoViewCount": 12000},
             {"url": "u3", "displayUrl": "i3", "caption": "kahve", "likesCount": 300},
             {"url": "u4", "caption": "görselsiz", "likesCount": 5000}]
    got = inf.pick_posts(posts, "dag.ali")
    assert [p["url"] for p in got] == ["u2", "u1", "u3"]  # reklam önce, görselsiz atlanır
    assert got[0]["type"] == "video" and got[0]["views"] == 12000 and got[0]["is_ad"]


def test_feed_cards_render_in_tab():
    from app.main import templates
    k = {"ok": True, "influencers": {"brands": [], "plan": {"insights": [], "campaigns": []},
                                      "counts": {"influencers": 1, "recommendations": 1}, "apify_used": True, "errors": {}}}
    people = {"influencers": [], "recommendations": [{"handle": "dag.ali", "tier": "micro", "why_fit": "x", "past_collabs": ["Stanley"],
              "format": "reels", "followers": 20000, "engagement_pct": 5.0,
              "posts": [{"url": "https://instagram.com/p/a", "image": "https://cdn/x.jpg", "type": "video", "likes": 1234,
                         "comments": 56, "views": 12000, "caption": "Kampta termos #işbirliği", "timestamp": "2026-11-20T10:00", "is_ad": True}]}]}
    html = templates.get_template("_panes.html").render(k=k, media=None, inf_people=people)
    assert "İşbirliği paylaşımları" in html and "1.234 beğenme" in html and "12.000 görüntülenme" in html
    assert "Ücretli ortaklık · Stanley" in html and 'referrerpolicy="no-referrer"' in html
