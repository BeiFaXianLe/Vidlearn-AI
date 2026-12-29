"""VL-Test 独立验收用例：1 小时免登录视频分享（AC1–AC5）。

设计原则（principle-test-behavior-not-implementation）：
- 只断言外部可观察行为：HTTP 状态码、响应体、响应头、媒体字节。
- 不依赖内部实现：表名、helper 名、调用顺序都不写进断言。
  过期场景用「按列名特征扫描 sqlite」的通用手法改写分享记录，
  扫不到过期列时回退到「把时钟拨快」的黑盒手段，两条路都不假设实现细节。
- 每个用例自建视频与分享，互不污染；登录门在 fixture 结束时彻底还原。

契约来源：docs/workflow/video-share/start.md（AC1–AC5）+ VL-Build 冻结的接口契约。
"""
from __future__ import annotations

import contextlib
import datetime
import hashlib
import importlib
import json
import os
import sys
import time
import types
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from fastapi.testclient import TestClient

# ---- 固定素材（内容互不重叠，便于断言「不泄露 B」）----------------------------
TITLE_A = "分享测试视频A的公开标题"
TITLE_B = "分享测试视频B的私密标题"
NOTE_A = "A的私密笔记内容ZZNOTE"
CAPTION_A = "A的字幕文本ZZCAP"
SUMMARY_A = "A的AI总结ZZSUM"
SOURCE_URL_B = "https://secret.example.invalid/video-b/source"
MEDIA_SIZE = 96 * 1024
UNKNOWN_TOKEN = "no-such-share-token-123456"

SHARE_FIELDS = ("id", "token", "url", "created_at", "expires_at", "revoked_at")
PUBLIC_INFO_FIELDS = {"title", "duration_ms", "expires_at", "media_url"}


# ---------------------------------------------------------------- 夹具与工具


class Env(types.SimpleNamespace):
    """一个隔离环境：client 已登录，anon 无任何 Cookie。"""


@pytest.fixture()
def wb(tmp_path, monkeypatch):
    """开启登录保护的隔离环境。

    client：已登录（持有 vl_session），用于管理分享；
    anon：独立 TestClient，Cookie jar 为空，等价于「另一个没有登录态的浏览器」。
    """
    import apps.main as main_mod

    monkeypatch.setenv("VIDLEARN_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("VIDLEARN_AUTH_USER", "u")
    monkeypatch.setenv("VIDLEARN_AUTH_PASS", "p")
    monkeypatch.setenv("VIDLEARN_AUTH_SECRET", "s")
    importlib.reload(main_mod)

    with TestClient(main_mod.app) as client:
        r = client.post("/login", data={"username": "u", "password": "p"},
                        follow_redirects=False)
        assert r.status_code in (302, 303), f"登录失败: {r.status_code} {r.text}"
        assert client.cookies.get("vl_session"), "登录后未拿到 vl_session"
        anon = TestClient(main_mod.app, follow_redirects=False)
        assert not anon.cookies.get("vl_session"), "匿名客户端不应带登录 Cookie"
        yield Env(client=client, anon=anon, app=main_mod.app,
                  data_root=Path(tmp_path).resolve())
        anon.close()

    # teardown：清掉登录门并重建 app，保证后续测试模块看到干净环境
    for key in ("VIDLEARN_AUTH_USER", "VIDLEARN_AUTH_PASS", "VIDLEARN_AUTH_SECRET"):
        os.environ.pop(key, None)
    importlib.reload(main_mod)


def _fake_mp4(seed: bytes, size: int = MEDIA_SIZE) -> bytes:
    """伪 mp4 字节：够大以便测 Range，不必真实可解码。"""
    head = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x08free"
    body = (seed * (size // len(seed) + 2))[: size - len(head)]
    return head + body


def _make_video(env: Env, title: str, *, source_url: str | None = None,
                seed: bytes = b"seed-A", with_media: bool = True) -> dict:
    """在隔离库里造一个视频（可选带本地媒体文件 + media_assets 登记行）。"""
    from apps.storage import MediaAssetRepo, VideoRepo

    st = env.app.state
    with st.db_lock:
        v = VideoRepo(st.db).upsert(
            platform="local",
            platform_video_id="share-test-" + uuid.uuid4().hex,
            title=title,
            duration_ms=60_000,
            source_url=source_url,
        )
        vid = v["id"]
        path = env.data_root / "media" / f"{vid}.mp4"
        data = b""
        if with_media:
            path.parent.mkdir(parents=True, exist_ok=True)
            data = _fake_mp4(seed)
            path.write_bytes(data)
            MediaAssetRepo(st.db).add(
                video_id=vid,
                asset_type="original_media",
                storage_path=str(path.resolve()),
                sha256=hashlib.sha256(data).hexdigest(),
                size_bytes=len(data),
                duration_ms=60_000,
                mime_type="video/mp4",
                status="verified",
            )
    return {"id": vid, "path": path, "data": data}


def _add_private_content(env: Env, vid: str) -> None:
    """给视频塞笔记 / 字幕 / AI 总结：分享页一旦泄露这些即判失败。"""
    st = env.app.state
    db = st.db
    with st.db_lock:
        db.execute(
            "INSERT INTO notes(id, video_id, content, updated_at)"
            " VALUES(?,?,?,datetime('now'))",
            (uuid.uuid4().hex, vid, NOTE_A))
        db.execute(
            "INSERT INTO summaries(id, video_id, mode, content_json, plain_text, created_at)"
            " VALUES(?,?,'quick',?,?,datetime('now'))",
            (uuid.uuid4().hex, vid,
             json.dumps({"one_liner": SUMMARY_A}, ensure_ascii=False), SUMMARY_A))
        db.execute(
            "INSERT INTO transcript_segments(id, video_id, start_ms, end_ms, text,"
            " source_type, language, segment_index) VALUES(?,?,0,1000,?,'asr','zh',0)",
            (uuid.uuid4().hex, vid, CAPTION_A))
        db.commit()


def _create_share(env: Env, video_id: str) -> dict:
    r = env.client.post("/api/shares", json={"video_id": video_id})
    assert r.status_code == 201, f"创建分享失败: {r.status_code} {r.text}"
    return r.json()


def _epoch(value) -> float | None:
    """把 created_at / expires_at 统一换算成秒（兼容 epoch 与 ISO 字符串）。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        s = value.strip()
        try:
            return float(s)
        except ValueError:
            pass
        try:
            dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.timestamp()
    return None


def _past_value(value):
    """把一个「过期时间」列的值改成过去时刻，保留原来的存储类型与格式。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value - 7200
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        try:
            f = float(s)
        except ValueError:
            f = None
        if f is not None:
            return int(f - 7200) if float(f).is_integer() else f - 7200
        try:
            dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
        dt2 = dt - datetime.timedelta(hours=2)
        return dt2.isoformat() if "T" in s else dt2.strftime("%Y-%m-%d %H:%M:%S")
    return None


def _force_expired(env: Env, share_id: str, token: str) -> bool:
    """把分享记录改成已过期。返回是否改到了存储里的过期时间。

    通用手法：扫描所有表，找「带过期时间列、且能按 token/id 命中本分享行」的表，
    然后把过期列改到过去。不假设实现用了哪个表名、哪个列名。
    """
    st = env.app.state
    db = st.db
    with st.db_lock:
        tables = [r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
            " AND name NOT LIKE 'sqlite_%'").fetchall()]
        for table in tables:
            cols = [r[1] for r in db.execute(f'PRAGMA table_info("{table}")').fetchall()]
            exp_cols = [c for c in cols
                        if "expire" in c.lower()
                        or c.lower() in ("deadline", "valid_until", "ttl_at")]
            if not exp_cols:
                continue
            row = None
            where = None
            for tc in [c for c in cols if "token" in c.lower()]:
                r = db.execute(f'SELECT * FROM "{table}" WHERE "{tc}"=?', (token,)).fetchone()
                if r is not None:
                    row, where = r, (tc, token)
                    break
            if row is None and "id" in cols:
                r = db.execute(f'SELECT * FROM "{table}" WHERE id=?', (share_id,)).fetchone()
                if r is not None:
                    row, where = r, ("id", share_id)
            if row is None:
                continue
            for col in exp_cols:
                new = _past_value(row[col])
                if new is None:
                    continue
                db.execute(f'UPDATE "{table}" SET "{col}"=? WHERE "{where[0]}"=?',
                           (new, where[1]))
                db.commit()
                return True
    return False


@contextlib.contextmanager
def _clock_ahead(monkeypatch, seconds: int = 7200):
    """把进程时钟拨快，用于「实现只存 created_at、读时算过期」的黑盒场景。"""
    real_time = time.time
    real_datetime = datetime.datetime
    offset = datetime.timedelta(seconds=seconds)

    def fake_time():
        return real_time() + seconds

    class FakeDateTime(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return real_datetime.now(tz) + offset

        @classmethod
        def utcnow(cls):
            return real_datetime.utcnow() + offset

        @classmethod
        def today(cls):
            return real_datetime.today() + offset

    monkeypatch.setattr(time, "time", fake_time)
    monkeypatch.setattr(datetime, "datetime", FakeDateTime)
    # 覆盖 `from datetime import datetime` 的写法
    for mod in list(sys.modules.values()):
        if getattr(mod, "datetime", None) is real_datetime:
            with contextlib.suppress(Exception):
                monkeypatch.setattr(mod, "datetime", FakeDateTime)
    yield


def _path_of(url: str) -> str:
    """把绝对 URL 折成 path+query，便于同一个客户端发起请求。"""
    if url.startswith("http://") or url.startswith("https://"):
        rest = url.split("://", 1)[1]
        slash = rest.find("/")
        return rest[slash:] if slash >= 0 else "/"
    return url


def _assert_no_leak(text: str, *, env: Env, video_b: dict, video_a: dict) -> None:
    """断言响应体不含 B 的信息、磁盘路径、笔记/字幕/总结。"""
    assert TITLE_B not in text, "泄露了视频 B 的标题"
    assert SOURCE_URL_B not in text, "泄露了视频 B 的 source_url"
    assert NOTE_A not in text, "泄露了笔记内容"
    assert CAPTION_A not in text, "泄露了字幕文本"
    assert SUMMARY_A not in text, "泄露了 AI 总结"
    assert "storage_path" not in text, "泄露了 storage_path 字段"
    assert str(video_a["path"]) not in text, "泄露了 A 的磁盘路径"
    assert str(video_b["path"]) not in text, "泄露了 B 的磁盘路径"
    assert str(env.data_root) not in text, "泄露了 data_root 路径"
    assert env.data_root.name not in text, "泄露了 data_root 目录名"


def _assert_alive(env: Env, token: str) -> None:
    """分享仍然可用：页面/信息 200，媒体 200，分段媒体 206。"""
    assert env.anon.get(f"/s/{token}").status_code == 200, "分享页应 200"
    assert env.anon.get(f"/api/share/{token}").status_code == 200, "分享信息应 200"
    assert env.anon.get(f"/api/share/{token}/media").status_code == 200, "整段媒体应 200"
    r = env.anon.get(f"/api/share/{token}/media", headers={"Range": "bytes=0-1023"})
    assert r.status_code == 206, f"分段媒体应 206, 实际 {r.status_code}"


def _assert_share_fields(data: dict) -> None:
    for field in SHARE_FIELDS:
        assert field in data, f"分享记录缺少字段 {field}"
    assert isinstance(data["token"], str) and len(data["token"]) >= 8
    assert isinstance(data["id"], str) and data["id"]
    url = data["url"]
    assert isinstance(url, str) and "/s/" in url
    assert url.rstrip("/").split("/")[-1] == data["token"], f"url 与 token 不一致: {url}"


def _assert_one_hour(data: dict) -> None:
    created = _epoch(data["created_at"])
    expires = _epoch(data["expires_at"])
    assert created is not None, f"created_at 无法解析: {data['created_at']!r}"
    assert expires is not None, f"expires_at 无法解析: {data['expires_at']!r}"
    delta = expires - created
    assert 3599 <= delta <= 3601, f"有效期不是 1 小时: {delta}"
    assert data["revoked_at"] is None, "新建分享的 revoked_at 应为 None"


# ------------------------------------------------------------------ AC1


def test_ac1_anonymous_cannot_create_share(wb):
    """AC1：匿名访客不能创建分享（401）。"""
    video = _make_video(wb, TITLE_A, seed=b"seed-A")
    r = wb.anon.post("/api/shares", json={"video_id": video["id"]})
    assert r.status_code == 401, f"匿名创建分享应被拒绝, 实际 {r.status_code}"
    # 反证：登录用户可以创建
    assert wb.client.post("/api/shares", json={"video_id": video["id"]}).status_code == 201


def test_ac1_anonymous_cannot_list_shares(wb):
    """AC1：匿名访客不能列出分享（401）。"""
    video = _make_video(wb, TITLE_A, seed=b"seed-A")
    _create_share(wb, video["id"])
    r = wb.anon.get("/api/shares", params={"video_id": video["id"]})
    assert r.status_code == 401, f"匿名列分享应被拒绝, 实际 {r.status_code}"


def test_ac1_anonymous_cannot_revoke_share(wb):
    """AC1：匿名访客不能撤销分享（401），且分享未被删除/篡改。"""
    video = _make_video(wb, TITLE_A, seed=b"seed-A")
    share = _create_share(wb, video["id"])
    r = wb.anon.delete(f"/api/shares/{share['id']}")
    assert r.status_code == 401, f"匿名撤销应被拒绝, 实际 {r.status_code}"
    # 分享仍可用
    assert wb.anon.get(f"/api/share/{share['token']}").status_code == 200


def test_ac1_create_share_returns_one_hour_contract(wb):
    """AC1：登录用户创建分享 -> 201，字段齐全，有效期 1 小时。"""
    video = _make_video(wb, TITLE_A, seed=b"seed-A")
    share = _create_share(wb, video["id"])
    _assert_share_fields(share)
    _assert_one_hour(share)


def test_ac1_create_share_for_unknown_video_returns_404(wb):
    """AC1：不存在的视频不能创建分享（404）。"""
    r = wb.client.post("/api/shares", json={"video_id": "no-such-video-id"})
    assert r.status_code == 404, f"未知视频应 404, 实际 {r.status_code}"


def test_ac1_list_shares_for_video_returns_contract_fields(wb):
    """AC1：登录用户按 video_id 列出分享 -> 200 数组，元素字段齐全。"""
    video = _make_video(wb, TITLE_A, seed=b"seed-A")
    created = _create_share(wb, video["id"])
    r = wb.client.get("/api/shares", params={"video_id": video["id"]})
    assert r.status_code == 200, f"列分享应 200, 实际 {r.status_code} {r.text}"
    items = r.json()
    assert isinstance(items, list), f"分享列表应是数组, 实际 {type(items).__name__}"
    assert len(items) >= 1
    hit = [i for i in items if i.get("token") == created["token"]]
    assert hit, "新建的分享没出现在列表里"
    _assert_share_fields(hit[0])
    _assert_one_hour(hit[0])


# ------------------------------------------------------------------ AC2


def test_ac2_anonymous_share_page_plays_only_video_a(wb):
    """AC2：匿名打开 /s/{token} -> 200 HTML，只含 A，无侧栏/管理入口。"""
    video_a = _make_video(wb, TITLE_A, seed=b"seed-A")
    video_b = _make_video(wb, TITLE_B, source_url=SOURCE_URL_B, seed=b"seed-B")
    _add_private_content(wb, video_a["id"])
    share = _create_share(wb, video_a["id"])

    r = wb.anon.get(f"/s/{share['token']}")
    assert r.status_code == 200, f"分享页应 200, 实际 {r.status_code} {r.text[:200]}"
    assert "text/html" in r.headers.get("content-type", ""), r.headers.get("content-type")
    html = r.text
    assert "<video" in html, "分享页缺少 <video> 播放器"
    assert "controls" in html, "分享页播放器缺少 controls（无法拖动进度）"
    assert (TITLE_A in html
            or f"/api/share/{share['token']}/media" in html), "分享页既无标题也无媒体地址"
    assert "/api/videos" not in html, "分享页泄露了 /api/videos 管理入口"
    assert "登出" not in html and "logout" not in html.lower(), "分享页泄露了登出/后台导航"
    _assert_no_leak(html, env=wb, video_a=video_a, video_b=video_b)


def test_ac2_share_page_sets_no_store_and_no_referrer(wb):
    """AC2：分享页响应头带 no-store 与 no-referrer。"""
    video = _make_video(wb, TITLE_A, seed=b"seed-A")
    share = _create_share(wb, video["id"])
    r = wb.anon.get(f"/s/{share['token']}")
    assert r.status_code == 200
    assert "no-store" in r.headers.get("cache-control", "").lower(), r.headers.get("cache-control")
    assert r.headers.get("referrer-policy") == "no-referrer", r.headers.get("referrer-policy")


def test_ac2_share_info_returns_only_public_fields(wb):
    """AC2：/api/share/{token} -> 200，字段严格受限，title 为 A。"""
    video_a = _make_video(wb, TITLE_A, seed=b"seed-A")
    video_b = _make_video(wb, TITLE_B, source_url=SOURCE_URL_B, seed=b"seed-B")
    _add_private_content(wb, video_a["id"])
    share = _create_share(wb, video_a["id"])

    r = wb.anon.get(f"/api/share/{share['token']}")
    assert r.status_code == 200, f"分享信息应 200, 实际 {r.status_code} {r.text[:200]}"
    data = r.json()
    assert isinstance(data, dict)
    assert set(data.keys()) <= PUBLIC_INFO_FIELDS, f"暴露了多余字段: {sorted(set(data) - PUBLIC_INFO_FIELDS)}"
    assert "title" in data and "media_url" in data
    assert data["title"] == TITLE_A
    _assert_no_leak(r.text, env=wb, video_a=video_a, video_b=video_b)

    # media_url 必须真的指向 A 的媒体
    media = wb.anon.get(_path_of(data["media_url"]))
    assert media.status_code == 200, f"media_url 不可用: {media.status_code}"
    assert media.content == video_a["data"], "media_url 返回的不是 A 的字节"


def test_ac2_unknown_token_is_404(wb):
    """AC2/AC3：未知 token 在入口页、信息、媒体（普通与 Range）都 404。"""
    for path in (f"/s/{UNKNOWN_TOKEN}", f"/api/share/{UNKNOWN_TOKEN}",
                 f"/api/share/{UNKNOWN_TOKEN}/media"):
        r = wb.anon.get(path)
        assert r.status_code == 404, f"{path} 应 404, 实际 {r.status_code}"
    r = wb.anon.get(f"/api/share/{UNKNOWN_TOKEN}/media",
                    headers={"Range": "bytes=0-1023"})
    assert r.status_code == 404, f"未知 token 的 Range 请求应 404, 实际 {r.status_code}"


def test_ac2_share_media_returns_full_bytes_of_video_a(wb):
    """AC2：匿名整段取媒体 -> 200，字节与 A 的文件完全一致。"""
    video = _make_video(wb, TITLE_A, seed=b"seed-A")
    share = _create_share(wb, video["id"])
    r = wb.anon.get(f"/api/share/{share['token']}/media")
    assert r.status_code == 200, f"分享媒体应 200, 实际 {r.status_code} {r.text[:200]}"
    assert r.content == video["data"], "分享媒体字节与 A 的文件不一致"
    assert "no-store" in r.headers.get("cache-control", "").lower(), r.headers.get("cache-control")


def test_ac2_share_media_supports_range_requests(wb):
    """AC2：分享媒体支持 Range（206），可拖动进度分段加载。"""
    video = _make_video(wb, TITLE_A, seed=b"seed-A")
    share = _create_share(wb, video["id"])
    total = len(video["data"])

    r = wb.anon.get(f"/api/share/{share['token']}/media",
                    headers={"Range": "bytes=0-1023"})
    assert r.status_code == 206, f"Range 请求应 206, 实际 {r.status_code}"
    assert len(r.content) == 1024
    assert r.content == video["data"][0:1024]
    assert r.headers.get("content-range") == f"bytes 0-1023/{total}", r.headers.get("content-range")

    r2 = wb.anon.get(f"/api/share/{share['token']}/media",
                     headers={"Range": "bytes=1024-2047"})
    assert r2.status_code == 206, f"中段 Range 应 206, 实际 {r2.status_code}"
    assert len(r2.content) == 1024
    assert r2.content == video["data"][1024:2048]
    assert r2.headers.get("content-range") == f"bytes 1024-2047/{total}", r2.headers.get("content-range")


def test_ac2_share_media_ignores_other_video_id(wb):
    """AC2/AC3：带上 B 的 video_id 请求 A 的分享媒体，仍只返回 A。"""
    video_a = _make_video(wb, TITLE_A, seed=b"seed-A")
    video_b = _make_video(wb, TITLE_B, source_url=SOURCE_URL_B, seed=b"seed-B")
    share = _create_share(wb, video_a["id"])
    r = wb.anon.get(f"/api/share/{share['token']}/media",
                    params={"video_id": video_b["id"]})
    assert r.status_code == 200, f"应 200, 实际 {r.status_code}"
    assert r.content == video_a["data"], "A 的分享链接泄露了 B 的媒体"
    assert r.content != video_b["data"]


# ------------------------------------------------------------------ AC3


def test_ac3_private_api_still_requires_login(wb):
    """AC3：原有私有接口与媒体仍要求登录，首页跳登录页。"""
    video = _make_video(wb, TITLE_A, seed=b"seed-A")
    assert wb.anon.get("/api/videos").status_code == 401
    assert wb.anon.get(f"/api/videos/{video['id']}").status_code == 401
    assert wb.anon.get(f"/api/videos/{video['id']}/media").status_code == 401
    assert wb.anon.get(f"/api/videos/{video['id']}/media",
                       headers={"Range": "bytes=0-1023"}).status_code == 401
    r = wb.anon.get("/", follow_redirects=False)
    assert r.status_code == 302, f"匿名访问首页应 302 跳登录, 实际 {r.status_code}"
    assert "/login" in (r.headers.get("location") or ""), r.headers.get("location")


def test_ac3_share_endpoints_reject_write_methods(wb):
    """AC3：对分享页/分享信息发 POST、DELETE 不得成功执行写操作。

    契约列的是 401/405/404；实现把非 GET/HEAD 的分享路径也弹回登录门（302 -> /login），
    同样属于「被门禁拦下、写操作未执行」，这里一并接受但要求确实跳的是登录页。
    真正的判据是：状态码不是 2xx，且分享记录未被删除或篡改。
    """
    video = _make_video(wb, TITLE_A, seed=b"seed-A")
    share = _create_share(wb, video["id"])
    for method in ("post", "delete"):
        for path in (f"/s/{share['token']}", f"/api/share/{share['token']}"):
            r = getattr(wb.anon, method)(path, follow_redirects=False)
            if r.status_code == 302:
                assert "/login" in (r.headers.get("location") or ""), \
                    f"{method.upper()} {path} 跳向 {r.headers.get('location')}, 不是登录门"
            else:
                assert r.status_code in (401, 404, 405), \
                    f"{method.upper()} {path} 返回 {r.status_code}, 疑似写操作被放行"
            assert not (200 <= r.status_code < 300), \
                f"{method.upper()} {path} 返回 {r.status_code}, 写操作疑似被放行"
    # 分享记录未被删除或篡改
    assert wb.anon.get(f"/s/{share['token']}").status_code == 200
    assert wb.anon.get(f"/api/share/{share['token']}").status_code == 200
    items = wb.client.get("/api/shares", params={"video_id": video["id"]}).json()
    hit = [i for i in items if i.get("token") == share["token"]]
    assert hit, "分享记录被匿名请求删除了"
    assert hit[0].get("revoked_at") is None, "分享记录被匿名请求篡改了"


# ------------------------------------------------------------------ AC4


def _four_endpoints(token: str) -> list[tuple[str, str, dict]]:
    """AC4 要同时失效的四个入口：页面、信息、整段媒体、分段媒体。"""
    return [
        ("page", f"/s/{token}", {}),
        ("info", f"/api/share/{token}", {}),
        ("media", f"/api/share/{token}/media", {}),
        ("media_range", f"/api/share/{token}/media", {"Range": "bytes=0-1023"}),
    ]


def test_ac4_expired_share_blocks_all_endpoints(wb, monkeypatch):
    """AC4：过期后入口页、信息、整段媒体、分段媒体全部失效（410）。"""
    video = _make_video(wb, TITLE_A, seed=b"seed-A")
    share = _create_share(wb, video["id"])
    # 先证明过期前四个入口都可用（否则下面的失效没有意义）
    for name, path, headers in _four_endpoints(share["token"]):
        assert wb.anon.get(path, headers=headers).status_code in (200, 206), f"过期前 {name} 应可用"

    changed = _force_expired(wb, share["id"], share["token"])
    with contextlib.ExitStack() as stack:
        if not changed:
            stack.enter_context(_clock_ahead(monkeypatch))
        for name, path, headers in _four_endpoints(share["token"]):
            r = wb.anon.get(path, headers=headers)
            assert r.status_code == 410, f"过期后 {name} 应 410, 实际 {r.status_code}"
            assert "<video" not in r.text, f"过期后 {name} 仍返回可播放内容"
            assert video["data"] not in r.content, f"过期后 {name} 仍返回媒体字节"


def test_ac4_revoked_share_blocks_all_endpoints(wb):
    """AC4：管理员撤销后四个入口全部失效（410）。"""
    video = _make_video(wb, TITLE_A, seed=b"seed-A")
    share = _create_share(wb, video["id"])
    for name, path, headers in _four_endpoints(share["token"]):
        assert wb.anon.get(path, headers=headers).status_code in (200, 206), f"撤销前 {name} 应可用"

    r = wb.client.delete(f"/api/shares/{share['id']}")
    assert r.status_code == 200, f"撤销分享应 200, 实际 {r.status_code} {r.text[:200]}"
    assert r.json().get("ok") is True, r.text[:200]

    for name, path, headers in _four_endpoints(share["token"]):
        rr = wb.anon.get(path, headers=headers)
        assert rr.status_code == 410, f"撤销后 {name} 应 410, 实际 {rr.status_code}"
        assert "<video" not in rr.text, f"撤销后 {name} 仍返回可播放内容"
        assert video["data"] not in rr.content, f"撤销后 {name} 仍返回媒体字节"


def test_ac4_deleted_source_video_blocks_all_endpoints(wb):
    """AC4：源视频删除后四个入口全部失效（404 或 410），旧链接不可复用。"""
    video = _make_video(wb, TITLE_A, seed=b"seed-A")
    share = _create_share(wb, video["id"])
    for name, path, headers in _four_endpoints(share["token"]):
        assert wb.anon.get(path, headers=headers).status_code in (200, 206), f"删除前 {name} 应可用"

    r = wb.client.delete(f"/api/videos/{video['id']}",
                          params={"delete_media": "true", "delete_knowledge": "true"},
                          follow_redirects=False)
    assert r.status_code == 200, f"删除源视频应 200, 实际 {r.status_code} {r.text[:200]}"

    for name, path, headers in _four_endpoints(share["token"]):
        rr = wb.anon.get(path, headers=headers)
        assert rr.status_code in (404, 410), \
            f"源视频删除后 {name} 应 404/410, 实际 {rr.status_code}"
        assert "<video" not in rr.text, f"源视频删除后 {name} 仍返回可播放内容"
        assert video["data"] not in rr.content, f"源视频删除后 {name} 仍返回媒体字节"


def test_ac4_expired_share_page_has_no_playable_source(wb, monkeypatch):
    """AC4：过期分享页是错误页，不含可播放的媒体地址。"""
    video = _make_video(wb, TITLE_A, seed=b"seed-A")
    share = _create_share(wb, video["id"])
    changed = _force_expired(wb, share["id"], share["token"])
    with contextlib.ExitStack() as stack:
        if not changed:
            stack.enter_context(_clock_ahead(monkeypatch))
        r = wb.anon.get(f"/s/{share['token']}")
        assert r.status_code == 410, f"过期分享页应 410, 实际 {r.status_code}"
        assert "<video" not in r.text
        assert f"/api/share/{share['token']}/media" not in r.text, "过期页仍暴露媒体地址"


# ------------------------------------------------------------------ AC5


def test_ac5_logged_in_private_api_still_works(wb):
    """AC5：登录后原接口行为不变（列表、详情、媒体、Range 都正常）。"""
    video = _make_video(wb, TITLE_A, seed=b"seed-A")
    r = wb.client.get("/api/videos")
    assert r.status_code == 200, f"登录后 /api/videos 应 200, 实际 {r.status_code}"
    assert any(v.get("id") == video["id"] for v in r.json().get("videos", [])), "列表里没有 A"

    r = wb.client.get(f"/api/videos/{video['id']}")
    assert r.status_code == 200, f"登录后视频详情应 200, 实际 {r.status_code}"
    assert r.json().get("video", {}).get("title") == TITLE_A

    r = wb.client.get(f"/api/videos/{video['id']}/media")
    assert r.status_code == 200, f"登录后媒体应 200, 实际 {r.status_code}"
    assert r.content == video["data"]

    r = wb.client.get(f"/api/videos/{video['id']}/media",
                      headers={"Range": "bytes=0-1023"})
    assert r.status_code == 206, f"登录后媒体 Range 应 206, 实际 {r.status_code}"
    assert r.content == video["data"][0:1024]


def test_ac5_login_gate_behavior_unchanged(wb):
    """AC5：登录门本身没有被改坏（错误密码仍跳回登录页报错）。"""
    r = wb.client.post("/login", data={"username": "u", "password": "bad"},
                       follow_redirects=False)
    assert r.status_code in (302, 303)
    assert "error=1" in (r.headers.get("location") or "")


# ---------------------------------------------------- P2 回归（独立追加，不改既有断言）


def test_p2_local_auth_disabled_documents_open_workbench_boundary(tmp_path, monkeypatch):
    """P2-1：登录保护关闭（本地默认免登录）时，分享管理接口对匿名开放——这是设计行为。

    本地工作台默认不启用登录门，此时 /api/shares 这类管理接口没有登录可校验，
    匿名也能创建/列出/撤销分享（本地单人使用，不算越权）。
    但一旦把服务暴露到公网，就必须配置 VIDLEARN_AUTH_USER / VIDLEARN_AUTH_PASS，
    否则整个工作台（含分享管理接口）都是裸露的。
    部署文档 deploy/HTTPS_DUCKDNS.md 对此有强制说明，本用例同时守住那段文档，
    防止要求被误删。
    """
    import apps.main as main_mod

    @contextlib.contextmanager
    def local_mode():
        """本地默认模式：VIDLEARN_AUTH_USER/PASS 未设置 = 未启用登录保护。"""
        saved = {k: os.environ.get(k) for k in
                 ("VIDLEARN_AUTH_USER", "VIDLEARN_AUTH_PASS", "VIDLEARN_AUTH_SECRET")}
        monkeypatch.setenv("VIDLEARN_DATA_ROOT", str(tmp_path))
        for key in saved:
            monkeypatch.delenv(key, raising=False)
        importlib.reload(main_mod)
        with TestClient(main_mod.app) as client:
            anon = TestClient(main_mod.app, follow_redirects=False)
            try:
                yield Env(client=client, anon=anon, app=main_mod.app,
                          data_root=Path(tmp_path).resolve())
            finally:
                anon.close()
        # 还原登录门环境变量并重建 app，避免污染后续用例
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        importlib.reload(main_mod)

    with local_mode() as env:
        video = _make_video(env, TITLE_A, seed=b"seed-A")

        # 匿名列分享
        r = env.anon.get("/api/shares", params={"video_id": video["id"]})
        assert r.status_code == 200, f"本地免登录模式下列分享应 200, 实际 {r.status_code}"
        assert isinstance(r.json(), list), "分享列表应是 JSON 数组"

        # 匿名创建分享
        r = env.anon.post("/api/shares", json={"video_id": video["id"]})
        assert r.status_code == 201, f"本地免登录模式下创建分享应 201, 实际 {r.status_code}"
        share = r.json()
        assert share.get("token"), "创建分享没有返回 token"
        assert share.get("id"), "创建分享没有返回 id"

        # 匿名撤销分享
        r = env.anon.delete(f"/api/shares/{share['id']}")
        assert r.status_code == 200, f"本地免登录模式下撤销分享应 200, 实际 {r.status_code}"
        assert r.json().get("ok") is True, r.text[:200]

    # 部署文档必须保留「对外暴露必须配置登录门」的强制说明
    doc_path = Path(__file__).resolve().parents[1] / "deploy" / "HTTPS_DUCKDNS.md"
    assert doc_path.is_file(), f"部署文档不存在: {doc_path}"
    doc = doc_path.read_text(encoding="utf-8")
    assert "VIDLEARN_AUTH_USER" in doc, "部署文档必须保留 VIDLEARN_AUTH_USER 的配置说明"
    assert ("分享" in doc) or ("share" in doc.lower()), \
        "部署文档必须写明分享链接在公网暴露时的风险（否则等于默许裸奔）"
    assert any(word in doc for word in
               ("风险", "暴露", "裸露", "任何人", "未配置", "未启用", "risk", "expose")), \
        "部署文档必须写明未启用登录保护（VIDLEARN_AUTH_USER/PASS）时的暴露风险"


def test_p2_countdown_uses_relative_time_not_wall_clock(wb):
    """P2-2：分享页倒计时用「服务端给的初始剩余量 + 页面加载后经过时间」，不用客户端墙钟。

    旧写法把服务端绝对到期时间戳减去 Date.now()：客户端时钟偏差、页面被缓存后
    重新打开，都会让倒计时跳变。契约是：服务端在 HTML 里给出 data-remaining-ms，
    前端记录 startAt 后按 elapsed 递减。
    """
    import re

    video = _make_video(wb, TITLE_A, seed=b"seed-A")
    share = _create_share(wb, video["id"])
    r = wb.anon.get(f"/s/{share['token']}")
    assert r.status_code == 200, f"分享页应 200, 实际 {r.status_code}"
    html = r.text

    # 1) 服务端给出初始剩余量
    match = re.search(r'data-remaining-ms\s*=\s*["\']?(\d+)', html)
    assert match, "分享页缺少 data-remaining-ms（服务端未给出初始剩余量）"
    remaining_ms = int(match.group(1))
    assert remaining_ms > 0, f"data-remaining-ms 应为正整数, 实际 {remaining_ms}"
    assert abs(remaining_ms - 3_600_000) < 60_000, \
        f"data-remaining-ms 应约等于 3600000ms（1 小时）, 实际 {remaining_ms}"

    # 2) 内联脚本按相对时间递减
    scripts = re.findall(r"<script\b[^>]*>(.*?)</script>", html, re.S)
    script = "\n".join(scripts)
    assert script.strip(), "分享页缺少内联倒计时脚本"
    # 脚本要么直接读 data-remaining-ms，要么把服务端给的同一个剩余量写进脚本
    reads_attr = any(marker in script for marker in
                     ("data-remaining-ms", "remaining-ms", "remainingMs", "remainMs",
                      "dataset.remaining"))
    literals = [int(x) for x in re.findall(r"(?<![\w.])(\d{4,})", script)]
    embeds_value = any(abs(n - remaining_ms) <= 5000 for n in literals)
    assert reads_attr or embeds_value, \
        "内联脚本没有使用服务端给出的初始剩余量（data-remaining-ms）"
    assert "startAt" in script, "内联脚本缺少 startAt（没有记录页面加载时刻）"
    assert re.search(r"now\(\)\s*-\s*startAt", script) or "elapsed" in script.lower(), \
        "内联脚本没有按加载后经过时间（elapsed）计算剩余量"

    # 3) 不得用服务端绝对时间戳直接减客户端墙钟
    for bad in ("expiresAt-Date.now()", "expiresAt - Date.now()"):
        assert bad not in script, f"倒计时仍用绝对到期时间戳减墙钟: {bad}"
    assert not re.search(r"expir\w*\s*-\s*Date\.now\(\)", script), \
        "倒计时仍把（绝对）到期时间减去 Date.now()"
    assert not re.search(r"Date\.now\(\)\s*-\s*expir\w*", script), \
        "倒计时仍用 Date.now() 去减（绝对）到期时间"
    assert not re.search(r"Date\.now\(\)\s*-\s*\d{9,}", html), \
        "倒计时仍用 Date.now() 直接减到期毫秒数字面量"
    assert not re.search(r"\d{9,}\s*-\s*Date\.now\(\)", html), \
        "倒计时仍用到期毫秒数字面量直接减 Date.now()"
