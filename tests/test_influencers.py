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


async def test_apify_enrichment_adds_collabs_and_followers():
    def apify_handler(req):
        body = json.loads(req.content)
        if "stanley_brand" in body["usernames"]:
            return httpx.Response(201, json=[{"username": "stanley_brand", "followersCount": 900000, "latestPosts": [
                {"caption": "#işbirliği @dag.ali", "likesCount": 5000, "url": "https://instagram.com/p/x"}]}])
        return httpx.Response(201, json=[{"username": "dag.ali", "followersCount": 20000,
                                          "latestPosts": [{"likesCount": 800}, {"likesCount": 1200}]}])
    pool = ApifyPool(["T"], client=httpx.AsyncClient(transport=httpx.MockTransport(apify_handler)))
    data = {"brands": [{"brand": "Stanley", "handle": "stanley_brand"}], "influencers": []}
    out, err = await inf.enrich_with_apify(pool, data)
    assert err is None and out["brands"][0]["followers"] == 900000
    ali = out["influencers"][0]
    assert ali["handle"] == "dag.ali" and ali["followers"] == 20000 and ali["engagement_pct"] == 5.0
    assert ali["worked_with"] == ["Stanley"] and ali["source"] == "instagram"
