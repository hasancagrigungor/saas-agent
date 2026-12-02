import asyncio
import json

import httpx
import pytest

from app.config import Settings
from app.jobs import JobStore
from app.media.fal_client import FalClient, FalError
from app.media.generate import KEEP_PRODUCT, generate_media, product_image_url
from app.wiro.client import WiroClient

S = Settings(_env_file=None)


def fal_mock(calls, fail_video=False):
    state = {}

    def handler(req):
        url = str(req.url)
        calls.append((req.method, url, json.loads(req.content) if req.content else None))
        assert req.headers["authorization"] == "Key FK"
        if req.method == "POST":
            model = url.split("queue.fal.run/")[1]
            rid = "img" if "nano" in model else "vid"
            state[rid] = 0
            return httpx.Response(200, json={"request_id": rid, "status_url": f"https://queue.fal.run/x/requests/{rid}/status",
                                             "response_url": f"https://queue.fal.run/x/requests/{rid}"})
        rid = url.split("/requests/")[1].split("/")[0]
        if url.endswith("/status"):
            state[rid] += 1
            return httpx.Response(200, json={"status": "IN_QUEUE" if state[rid] == 1 else "COMPLETED", "queue_position": 0})
        if rid == "img":
            return httpx.Response(200, json={"images": [{"url": "https://fal.media/scene.jpg"}]})
        if fail_video:
            return httpx.Response(422, json={"detail": "bad"})
        return httpx.Response(200, json={"video": {"url": "https://fal.media/clip.mp4"}})
    return FalClient("FK", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), poll_interval=0)


def wiro_brief():
    brief = {"scene": "Kamp sabahı", "image_prompt": "Thermos on a camping table at dawn.",
             "video_prompt": "Slow push-in, steam rising.", "voiceover": "Sabahın kahvesi akşama kadar sıcak."}

    def handler(req):
        return httpx.Response(200, json={"result": True, "tasklist": [{"id": "1", "status": "task_postprocess_end",
                                                                       "pexit": "0", "debugoutput": json.dumps(brief)}]})
    return WiroClient("K", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize("img,expected", [
    ("https://productimages.hepsiburada.net/s/1/{size}/a.jpg", "https://productimages.hepsiburada.net/s/1/1500/a.jpg"),
    ("//cdn.x.com/a.jpg", "https://cdn.x.com/a.jpg"),
    ("/img/a.jpg", "https://shop.com/img/a.jpg"),
    ({"url": "https://a.com/b.png"}, "https://a.com/b.png"),
    (None, None),
])
def test_product_image_url(img, expected):
    assert product_image_url({"image": img}, "https://shop.com/p/1") == expected


async def test_generate_media_image_then_video_with_product_lock():
    calls, events = [], []
    out = await generate_media(fal_mock(calls), wiro_brief(), {"name": "Stanley", "image": "https://x.com/p.jpg"},
                               "https://shop.com/p", S, emit=lambda s, d: events.append(s))
    assert out["image"]["url"] == "https://fal.media/scene.jpg"
    assert out["video"]["url"] == "https://fal.media/clip.mp4" and out["video"]["cover_image"] == out["image"]["url"]
    posts = [c for c in calls if c[0] == "POST"]
    assert posts[0][1].endswith(S.fal_image_model) and posts[0][2]["image_urls"] == ["https://x.com/p.jpg"]
    assert posts[0][2]["prompt"].endswith(KEEP_PRODUCT)  # koruma talimatı kodda eklenir
    assert posts[1][1].endswith(S.fal_video_model) and posts[1][2]["duration"] == "5"
    assert posts[1][2]["image_url"] == "https://fal.media/scene.jpg"
    assert events[:2] == ["media_brief", "image_start"] and "video_ready" in events
    assert out["errors"] == {}


async def test_video_failure_keeps_image():
    out = await generate_media(fal_mock([], fail_video=True), wiro_brief(), {"image": "https://x.com/p.jpg"},
                               "https://shop.com/p", S)
    assert out["image"]["url"] and "video" not in out and out["errors"]["video"].startswith("result_http_422")


async def test_no_key_or_no_photo():
    out = await generate_media(FalClient(""), wiro_brief(), {"image": "https://x.com/p.jpg"}, "u", S)
    assert out["errors"] == {"fal": "no_fal_key"}
    out = await generate_media(fal_mock([]), wiro_brief(), {}, "u", S)
    assert "image" in out["errors"]


async def test_fal_unauthorized():
    fal = FalClient("FK", client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(401))))
    with pytest.raises(FalError, match="unauthorized"):
        await fal.run("m", {})


# ---------------- işler ----------------
async def test_job_lifecycle_and_persistence(tmp_path):
    store = JobStore(tmp_path / "kits.db")

    async def runner(svc, url, emit, on_text_ready):
        emit("origin_fetch", {"url": url})
        on_text_ready({"ok": True, "insights": {"copy": {"title": "T"}}})
        await asyncio.sleep(0)
        emit("video_ready", {"url": "v"})
        return {"ok": True, "insights": {"copy": {"title": "T"}}, "media": {"video": {"url": "v"}}}

    job = store.start(None, "https://shop.com/p", runner)
    await store.tasks[job.id]
    pub = job.public()
    assert pub["status"] == "done" and [e["stage"] for e in pub["events"]] == ["origin_fetch", "video_ready", "job_end"]
    assert job.public(since=2)["events"][0]["stage"] == "job_end"
    # bellekte yokken veritabanından okunur (paylaşılan link)
    store2 = JobStore(tmp_path / "kits.db")
    j2 = store2.get(job.id)
    assert j2.status == "done" and j2.result["media"]["video"]["url"] == "v"
    assert store2.recent()[0]["id"] == job.id
    u = store2.usage()
    assert u["total"] == 1 and u["done"] == 1 and u["kits"][0]["seconds"] is not None and u["kits"][0]["seconds"] < 5


async def test_job_failure_and_interrupted(tmp_path):
    store = JobStore(tmp_path / "kits.db")

    async def boom(svc, url, emit, on_text_ready):
        on_text_ready({"ok": True})
        raise RuntimeError("x")

    job = store.start(None, "u", boom)
    await store.tasks[job.id]
    assert job.status == "failed" and "RuntimeError" in job.error

    # iş sürerken sunucu kapanmış gibi: veritabanında running kalan iş
    store._save(type(job)(id="abc", url="u", status="running"))
    assert JobStore(tmp_path / "kits.db").get("abc").status == "failed"


def test_jobs_api_404():
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        assert c.get("/api/jobs/yok").status_code == 404
