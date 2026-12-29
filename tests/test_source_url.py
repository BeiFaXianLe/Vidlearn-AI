"""分享文案 / 分享链接规范化回归测试（纯函数 + mock，不访问网络）。"""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from apps.adapters import resolve_adapter
from apps.adapters.base import VideoMeta
from apps.adapters.bilibili import BilibiliAdapter
from apps.adapters.douyin import DouyinAdapter, is_douyin_article_url, normalize_douyin_url
from apps.adapters.source_url import (
    extract_url,
    normalize_source,
)

BILI_SHARE = (
    "【【GPT-6.3 Astra】我没见过太阳】 "
    "https://www.bilibili.com/video/BV171C1zHE45/"
    "?share_source=copy_web&vd_source=5b262b8367ec3238002f6af58c68fc8c"
)
BILI_CLEAN = "https://www.bilibili.com/video/BV171C1zHE45"

DOUYIN_SHARE = "7.99 xyz:/ 复制打开抖音，看看作品 https://v.douyin.com/iRxAbcDe/ 好看"
DOUYIN_SHARE_PUNCT = (
    "7.99 xyz:/ 复制打开抖音，看看作品 https://v.douyin.com/iRxAbcDe/，复制此链接"
)
DOUYIN_CLEAN = "https://v.douyin.com/iRxAbcDe/"


def test_bilibili_share_text_normalized_to_canonical_url():
    assert normalize_source(BILI_SHARE) == BILI_CLEAN


def test_douyin_share_text_space_separated():
    assert normalize_source(DOUYIN_SHARE) == DOUYIN_CLEAN


def test_douyin_share_text_trailing_chinese_punctuation():
    assert normalize_source(DOUYIN_SHARE_PUNCT) == DOUYIN_CLEAN
    assert normalize_douyin_url(DOUYIN_SHARE_PUNCT) == DOUYIN_CLEAN


def test_extract_url_strips_trailing_sentence_punctuation():
    assert extract_url("看这里 https://v.douyin.com/iRxAbcDe/。") == DOUYIN_CLEAN
    assert extract_url("(https://v.douyin.com/iRxAbcDe/),") == DOUYIN_CLEAN
    assert extract_url("没有链接，只有文字") is None


def test_bilibili_query_stripped_but_multipart_kept():
    url = ("https://www.bilibili.com/video/BV1xx411c7mD/?p=2"
           "&share_source=copy_web&vd_source=abc")
    assert normalize_source(url) == "https://www.bilibili.com/video/BV1xx411c7mD?p=2"
    plain = "https://www.bilibili.com/video/BV1xx411c7mD?share_source=copy_web"
    assert normalize_source(plain) == "https://www.bilibili.com/video/BV1xx411c7mD"


def test_bilibili_short_links_kept_clean():
    assert normalize_source("https://b23.tv/oodi484") == "https://b23.tv/oodi484"
    assert normalize_source("看这个 https://b23.tv/oodi484?share_source=copy_web 好看") == (
        "https://b23.tv/oodi484")
    assert normalize_source("https://bili2233.cn/abc123") == "https://bili2233.cn/abc123"


def test_bv_only_and_local_path_unchanged():
    assert normalize_source("BV1xx411c7mD") == "BV1xx411c7mD"
    local = r"D:\AI-workspace\Vidlearn AI\my video.mp4"
    assert normalize_source(local) == local
    assert normalize_source("  BV1xx411c7mD  ") == "BV1xx411c7mD"


def test_douyin_note_url_canonicalized():
    url = "https://www.douyin.com/note/7512345678901234567?share_source=copy"
    assert normalize_source(url) == "https://www.douyin.com/note/7512345678901234567"


def test_normalize_source_is_idempotent():
    assert normalize_source(BILI_CLEAN) == BILI_CLEAN
    assert normalize_source(DOUYIN_CLEAN) == DOUYIN_CLEAN


def test_local_path_containing_bv_is_not_routed_to_bilibili():
    from apps.adapters.source_url import detect_platform
    path = r"D:\视频\第一课 BV171C1zHE45.mp4"
    assert normalize_source(path) == path
    assert detect_platform(path) is None


def test_acquire_normalizes_share_text_before_resume_hash(tmp_path, monkeypatch):
    from apps.adapters.base import MediaResult
    from apps.core import acquire as acquire_mod

    captured = {}

    async def fake_fetch(self, adapter, source, opts, work):
        captured["source"] = source
        captured["work"] = work.name
        f = work / "v.mp4"
        f.write_bytes(b"video-bytes")
        return MediaResult(file_path=f, container="mp4", sha256="a" * 64,
                           declared_duration_ms=0)

    monkeypatch.setattr(acquire_mod.AcquisitionManager, "_fetch_watched", fake_fetch)
    mgr = acquire_mod.AcquisitionManager(tmp_path / "tmp", tmp_path / "orig")
    res = asyncio.run(mgr.acquire(object(), BILI_SHARE))
    assert captured["source"] == BILI_CLEAN
    assert captured["work"] == f"dl_{acquire_mod.source_hash(BILI_CLEAN)}"
    assert res.file_path.exists()


def test_douyin_other_url_shapes():
    assert normalize_source(
        "https://www.douyin.com/video/7345678901234567890?modal_id=1") == (
        "https://www.douyin.com/video/7345678901234567890")
    assert normalize_source(
        "https://www.iesdouyin.com/share/video/7512345678901234567/?region=CN&mid=1，看") == (
        "https://www.iesdouyin.com/share/video/7512345678901234567/")
    article = "https://www.douyin.com/article/7512345678901234567?share_source=copy"
    assert normalize_source(article) == "https://www.douyin.com/article/7512345678901234567"
    assert is_douyin_article_url("看看 " + article + "，复制此链接") is True
    assert is_douyin_article_url("https://www.douyin.com/video/123") is False


def test_multiple_lines_extract_first_url():
    text = "第一行说明\nhttps://v.douyin.com/iRxAbcDe/\n第二行 https://b23.tv/abc"
    assert normalize_source(text) == DOUYIN_CLEAN


def test_resolve_adapter_routes_share_text():
    assert resolve_adapter(BILI_SHARE).name == "bilibili"
    assert resolve_adapter(DOUYIN_SHARE).name == "douyin"
    assert resolve_adapter(DOUYIN_SHARE_PUNCT).name == "douyin"
    assert resolve_adapter("BV1xx411c7mD").name == "bilibili"
    assert resolve_adapter("https://b23.tv/oodi484").name == "bilibili"
    assert resolve_adapter("https://www.iesdouyin.com/share/video/123/").name == "douyin"


def test_can_handle_accepts_share_text():
    bili = BilibiliAdapter()
    douyin = DouyinAdapter()
    assert asyncio.run(bili.can_handle(BILI_SHARE)) is True
    assert asyncio.run(douyin.can_handle(DOUYIN_SHARE_PUNCT)) is True
    assert asyncio.run(bili.can_handle(DOUYIN_SHARE)) is False
    assert asyncio.run(douyin.can_handle(BILI_SHARE)) is False


def test_bilibili_canonical_url_from_share_text():
    ad = BilibiliAdapter()
    assert asyncio.run(ad._canonical_url(BILI_SHARE)) == BILI_CLEAN


def test_bilibili_probe_receives_clean_url(monkeypatch):
    captured = {}

    async def fake_probe(url):
        captured["url"] = url
        return VideoMeta(platform="bilibili", platform_video_id="BV171C1zHE45",
                         title="t", source_url=url)

    ad = BilibiliAdapter(transport="ytdlp")
    ad._ytdlp_t.probe = fake_probe
    meta = asyncio.run(ad.probe(BILI_SHARE))
    assert captured["url"] == BILI_CLEAN
    assert meta.source_url == BILI_CLEAN


def test_douyin_probe_receives_clean_url(monkeypatch):
    captured = {}

    async def fake_run(args, timeout=0):
        captured["url"] = args[-1]
        return 0, json.dumps({"id": "1", "title": "t", "formats": []}), ""

    monkeypatch.setattr("apps.adapters.douyin.run_cmd", fake_run)
    ad = DouyinAdapter(use_browser=False)
    asyncio.run(ad.probe(DOUYIN_SHARE_PUNCT))
    assert captured["url"] == DOUYIN_CLEAN


def test_request_models_normalize_source():
    from apps.api_s2 import ImportIn, ProbeIn
    from apps.api_s3 import IntakeIn

    assert ProbeIn(source=BILI_SHARE).source == BILI_CLEAN
    assert ImportIn(source=DOUYIN_SHARE_PUNCT).source == DOUYIN_CLEAN
    assert IntakeIn(source=BILI_SHARE).source == BILI_CLEAN
    assert IntakeIn(source="BV1xx411c7mD").source == "BV1xx411c7mD"


@pytest.fixture()
def client():
    import importlib
    import apps.main as main_mod
    importlib.reload(main_mod)
    from fastapi.testclient import TestClient
    with TestClient(main_mod.app) as c:
        yield c


def _close_bg_tasks(monkeypatch):
    def no_task(coro):
        coro.close()
        return None
    monkeypatch.setattr(asyncio, "create_task", no_task)


def test_probe_endpoint_passes_normalized_source(client, monkeypatch):
    from apps import api_s2

    captured = {}

    class FakeAdapter:
        async def probe(self, source):
            captured["source"] = source
            return VideoMeta(platform="bilibili", platform_video_id="BV171C1zHE45",
                             title="t", source_url=source)

    monkeypatch.setattr(api_s2, "adapter_from_settings",
                        lambda source, *a, **kw: FakeAdapter())
    r = client.post("/api/probe", json={"source": BILI_SHARE})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert captured["source"] == BILI_CLEAN


def test_batch_endpoint_normalizes_payload(client, monkeypatch):
    from apps import api_v2_ext

    _close_bg_tasks(monkeypatch)
    monkeypatch.setattr(api_v2_ext, "get_storage",
                        lambda *a, **kw: {"used_pct": 1, "threshold": 85, "warn": False})
    r = client.post("/api/intake/batch", json={"sources": [BILI_SHARE, DOUYIN_SHARE_PUNCT]})
    assert r.status_code == 200
    ids = r.json()["task_ids"]
    payloads = [client.get(f"/api/tasks/{jid}").json()["payload"]["source"] for jid in ids]
    assert payloads == [BILI_CLEAN, DOUYIN_CLEAN]


def test_reimport_normalizes_legacy_source(client, monkeypatch):
    from apps.storage import VideoRepo

    _close_bg_tasks(monkeypatch)
    with client.app.state.db_lock:
        v = VideoRepo(client.app.state.db).upsert(
            platform="bilibili", platform_video_id="bv-old", title="旧视频",
            source_url=BILI_SHARE)
    r = client.post(f"/api/videos/{v['id']}/reimport")
    assert r.status_code == 200
    task = client.get(f"/api/tasks/{r.json()['task_id']}").json()
    assert task["payload"]["source"] == BILI_CLEAN
