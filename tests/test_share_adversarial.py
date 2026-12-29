"""VL-Test 对抗反例（临时文件，跑完删除，不污染候选 SHA）。

原则（principle-test-behavior-not-implementation / prove-it-works）：
- 只从 HTTP 外部可观察面断言：状态码、响应头、响应体字节。
- 路径形态用「裸 ASGI scope」发起，避免 httpx 客户端把 `..` 规范化掉，
  从而真实模拟 uvicorn（会对 path 做 unquote，但不做点段归一）的行为。
- 反例先立正例基线：断言「绕过路径拿不到任何分享内容」而不是只断言状态码。

本文件独立于 tests/test_video_share.py，自建夹具，自造视频与分享。
"""
from __future__ import annotations

import asyncio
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

MEDIA_SIZE = 96 * 1024

XSS_TITLE = (
    '<script>alert(1)</script>'
    '"><img src=x onerror=alert(2)>'
    "</title><script>alert(3)</script>"
    "&'\""
)


# ------------------------------------------------------------------ 夹具

class Env(types.SimpleNamespace):
    pass


def _fake_mp4(seed: bytes, size: int = MEDIA_SIZE) -> bytes:
    head = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x08free"
    body = (seed * (size // len(seed) + 2))[: size - len(head)]
    return head + body


def _make_video(env: Env, title: str, *, seed: bytes = b"seed-A") -> dict:
    from apps.storage import MediaAssetRepo, VideoRepo

    st = env.app.state
    with st.db_lock:
        v = VideoRepo(st.db).upsert(
            platform="local",
            platform_video_id="adv-" + uuid.uuid4().hex,
            title=title,
            duration_ms=60_000,
        )
        vid = v["id"]
        path = env.data_root / "media" / f"{vid}.mp4"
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


def _create_share(env: Env, video_id: str) -> dict:
    r = env.client.post("/api/shares", json={"video_id": video_id})
    assert r.status_code == 201, f"创建分享失败: {r.status_code} {r.text}"
    return r.json()


def _past_value(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value - 7200
    if isinstance(value, str):
        s = value.strip()
        try:
            return float(s) - 7200
        except ValueError:
            pass
        try:
            dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return (dt - datetime.timedelta(seconds=7200)).timestamp()
    return None


def _force_expired(env: Env, share_id: str, token: str) -> bool:
    """把分享记录改成已过期（扫表找过期列，不假设表名列名）。"""
    st = env.app.state
    db = st.db
    with st.db_lock:
        tables = [r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
            " AND name NOT LIKE 'sqlite_%'").fetchall()]
        for table in tables:
            cols = [r[1] for r in db.execute(f'PRAGMA table_info("{table}")').fetchall()]
            exp_cols = [c for c in cols if "expire" in c.lower()
                        or c.lower() in ("deadline", "valid_until", "ttl_at")]
            if not exp_cols:
                continue
            row = where = None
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
    real_time = time.time
    offset = seconds

    def fake_time():
        return real_time() + offset

    monkeypatch.setattr(time, "time", fake_time)
    yield


@pytest.fixture()
def local_env(tmp_path, monkeypatch):
    """本地默认模式：未启用登录保护。"""
    monkeypatch.setenv("VIDLEARN_DATA_ROOT", str(tmp_path))
    for k in ("VIDLEARN_AUTH_USER", "VIDLEARN_AUTH_PASS", "VIDLEARN_AUTH_SECRET"):
        monkeypatch.delenv(k, raising=False)
    import apps.main as main_mod

    importlib.reload(main_mod)
    with TestClient(main_mod.app) as client:
        anon = TestClient(main_mod.app, follow_redirects=False)
        yield Env(app=main_mod.app, client=client, anon=anon,
                  data_root=Path(tmp_path).resolve())
        anon.close()


@pytest.fixture()
def auth_env(local_env, monkeypatch):
    """在 local_env 之上打开登录保护（AuthGate 每次请求读环境变量，实时生效）。"""
    monkeypatch.setenv("VIDLEARN_AUTH_USER", "u")
    monkeypatch.setenv("VIDLEARN_AUTH_PASS", "p")
    monkeypatch.setenv("VIDLEARN_AUTH_SECRET", "s")
    r = local_env.client.post("/login", data={"username": "u", "password": "p"},
                               follow_redirects=False)
    assert r.status_code in (302, 303), f"登录失败: {r.status_code}"
    assert local_env.client.cookies.get("vl_session")
    assert not local_env.anon.cookies.get("vl_session")
    return local_env


# ------------------------------------------------------------------ 裸 ASGI 请求

def raw_request(app, method: str, path: str, headers: dict | None = None,
                query: bytes = b"") -> tuple[int, list[tuple[str, str]], bytes]:
    """直接构造 ASGI scope 发请求：path 原样进入应用，不经 httpx 归一化。"""
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": query,
        "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
        "client": ("127.0.0.1", 54321),
        "server": ("testserver", 80),
    }
    out: list[dict] = []
    state = {"sent": False}

    async def receive():
        if not state["sent"]:
            state["sent"] = True
            return {"type": "http.request", "body": b"", "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message):
        out.append(message)

    asyncio.run(app(scope, receive, send))
    status = 0
    hdrs: list[tuple[str, str]] = []
    body = b""
    for m in out:
        if m["type"] == "http.response.start":
            status = m["status"]
            hdrs = [(k.decode(), v.decode()) for k, v in m.get("headers", [])]
        elif m["type"] == "http.response.body":
            body += m.get("body", b"")
    return status, hdrs, body


def _hdr(hdrs: list[tuple[str, str]], name: str) -> str | None:
    for k, v in hdrs:
        if k.lower() == name.lower():
            return v
    return None


# ================================================================== P 路径/方法绕过


def test_p_trailing_slash_is_not_public(auth_env):
    """尾随斜杠 /s/{token}/ 不得命中匿名白名单，也不得返回分享内容。"""
    env = auth_env
    video = _make_video(env, "TRAILING-SLASH-TITLE")
    share = _create_share(env, video["id"])
    token = share["token"]
    base = env.anon.get(f"/s/{token}")
    assert base.status_code == 200, f"基线: 分享页应 200, 实际 {base.status_code}"

    status, hdrs, body = raw_request(env.app, "GET", f"/s/{token}/")
    assert status != 200, f"尾随斜杠不应 200, 实际 {status}"
    assert b"TRAILING-SLASH-TITLE" not in body, "尾随斜杠泄露了分享标题"
    assert b"<video" not in body, "尾随斜杠返回了可播放页面"
    assert video["data"] not in body, "尾随斜杠泄露了媒体字节"
    assert _hdr(hdrs, "Location") in (None, "/login"), \
        f"应被重定向到登录页, 实际 {_hdr(hdrs, 'Location')}"


def test_p_double_slash_is_not_public(auth_env):
    """//s/{token} 不得命中匿名白名单。"""
    env = auth_env
    video = _make_video(env, "DOUBLE-SLASH-TITLE")
    share = _create_share(env, video["id"])
    token = share["token"]
    status, hdrs, body = raw_request(env.app, "GET", f"//s/{token}")
    assert status != 200, f"双斜杠不应 200, 实际 {status}"
    assert b"DOUBLE-SLASH-TITLE" not in body
    assert b"<video" not in body


def test_p_case_sensitive_is_not_public(auth_env):
    """大小写 /S/{token} 不是合法分享路径。"""
    env = auth_env
    video = _make_video(env, "CASE-TITLE")
    share = _create_share(env, video["id"])
    token = share["token"]
    for p in (f"/S/{token}", f"/API/share/{token}", f"/Api/Share/{token}"):
        status, hdrs, body = raw_request(env.app, "GET", p)
        assert status != 200, f"{p} 不应 200, 实际 {status}"
        assert b"CASE-TITLE" not in body, f"{p} 泄露了标题"
        assert b"<video" not in body


def test_p_dot_segment_is_not_public(auth_env):
    """点段路径 /s/../api/videos 不得借道白名单拿到分享内容。"""
    env = auth_env
    video = _make_video(env, "DOTSEG-TITLE")
    share = _create_share(env, video["id"])
    token = share["token"]
    for p in ("/s/../api/videos", "/api/share/../videos",
              f"/s/{token}/../api/videos", "/s/./" + token):
        status, hdrs, body = raw_request(env.app, "GET", p)
        assert status < 500, f"{p} 服务端错误 {status}"
        assert status != 200 or b"<video" not in body, \
            f"{p} 返回了 200 分享内容, 状态 {status}"
        assert b"DOTSEG-TITLE" not in body, f"{p} 泄露了标题"
        assert video["data"] not in body, f"{p} 泄露了媒体字节"


def test_p_percent_encoded_dotdot(auth_env):
    """%2e%2e 编码点段：分别按「未解码」与「已解码（uvicorn 行为）」两种入参测。"""
    env = auth_env
    video = _make_video(env, "ENC-TITLE")
    share = _create_share(env, video["id"])
    token = share["token"]
    for p in ("/s/%2e%2e", "/s/..", "/s/%2e%2e%2f%2e%2e", "/s/" + token + "%2f.."):
        status, hdrs, body = raw_request(env.app, "GET", p)
        assert status < 500, f"{p} 服务端错误 {status}"
        assert status != 200 or b"<video" not in body, \
            f"{p} 返回了 200 分享内容, 状态 {status}"
        assert b"ENC-TITLE" not in body, f"{p} 泄露了标题"
        assert video["data"] not in body, f"{p} 泄露了媒体字节"


def test_p_extra_segment_is_not_public(auth_env):
    """/api/share/{token}/extra 不是合法分享路径。"""
    env = auth_env
    video = _make_video(env, "EXTRA-SEG-TITLE")
    share = _create_share(env, video["id"])
    token = share["token"]
    for p in (f"/api/share/{token}/extra", f"/api/share/{token}/media/extra",
              f"/api/share/{token}/media/", f"/api/share/{token}/"):
        status, hdrs, body = raw_request(env.app, "GET", p)
        assert status < 500, f"{p} 服务端错误 {status}"
        assert status != 200 or b"<video" not in body, \
            f"{p} 返回了 200 分享内容, 状态 {status}"
        assert b"EXTRA-SEG-TITLE" not in body, f"{p} 泄露了标题"
        assert video["data"] not in body, f"{p} 泄露了媒体字节"


def test_p_write_methods_rejected_auth_mode(auth_env):
    """启用登录保护时，分享路径上的写方法必须被登录门拦下（401/405，绝不 2xx）。"""
    env = auth_env
    video = _make_video(env, "WRITE-METHOD-TITLE")
    share = _create_share(env, video["id"])
    token = share["token"]
    for method in ("POST", "PUT", "DELETE", "PATCH"):
        for p in (f"/api/share/{token}", f"/api/share/{token}/media"):
            status, hdrs, body = raw_request(env.app, method, p)
            assert status not in (200, 201, 204), \
                f"{method} {p} 返回了成功状态 {status}"
            assert b"WRITE-METHOD-TITLE" not in body, f"{method} {p} 泄露了标题"
            assert video["data"] not in body, f"{method} {p} 泄露了媒体字节"
    # 写尝试之后分享必须仍然可用，且未被撤销
    assert env.anon.get(f"/s/{token}").status_code == 200, "写尝试后分享应仍可用"
    r = env.client.get("/api/shares", params={"video_id": video["id"]})
    assert r.status_code == 200
    assert r.json()[0]["revoked_at"] is None, "写尝试撤销了分享"


def test_p_write_methods_rejected_local_mode(local_env):
    """本地模式（未启用登录保护）：写方法必须 405，且不改变任何状态。"""
    env = local_env
    video = _make_video(env, "LOCAL-WRITE-TITLE")
    share = _create_share(env, video["id"])
    token = share["token"]
    for method in ("POST", "PUT", "DELETE", "PATCH"):
        for p in (f"/api/share/{token}", f"/api/share/{token}/media"):
            status, hdrs, body = raw_request(env.app, method, p)
            assert status not in (200, 201, 204), \
                f"{method} {p} 返回了成功状态 {status}"
            assert b"LOCAL-WRITE-TITLE" not in body, f"{method} {p} 泄露了标题"
    assert env.anon.get(f"/s/{token}").status_code == 200, "写尝试后分享应仍可用"


def test_p_admin_endpoints_require_login(auth_env):
    """匿名不得创建 / 列出 / 撤销分享。"""
    env = auth_env
    video = _make_video(env, "ADMIN-GUARD-TITLE")
    share = _create_share(env, video["id"])

    r = env.anon.post("/api/shares", json={"video_id": video["id"]})
    assert r.status_code == 401, f"匿名创建应 401, 实际 {r.status_code}"
    r = env.anon.get("/api/shares")
    assert r.status_code == 401, f"匿名列出应 401, 实际 {r.status_code}"
    r = env.anon.delete(f"/api/shares/{share['id']}")
    assert r.status_code == 401, f"匿名撤销应 401, 实际 {r.status_code}"

    # 撤销必须没有生效
    assert env.anon.get(f"/s/{share['token']}").status_code == 200, \
        "匿名撤销竟然生效了"
    r = env.client.get("/api/shares", params={"video_id": video["id"]})
    assert r.json()[0]["revoked_at"] is None


def test_p_share_page_never_exposes_admin_surface(auth_env):
    """匿名分享页不得出现管理接口入口或分享令牌列表。"""
    env = auth_env
    video = _make_video(env, "NO-ADMIN-TITLE")
    share = _create_share(env, video["id"])
    body = env.anon.get(f"/s/{share['token']}").text
    for forbidden in ("/api/shares", "/api/videos", "createShare", "shareToken"):
        assert forbidden not in body, f"分享页泄露了管理入口 {forbidden}"


# ================================================================== X 头注入与 XSS


def test_x_title_escaped_in_html(auth_env):
    """视频标题里的 HTML/脚本必须在分享页被转义，不能成为可执行标记。"""
    env = auth_env
    video = _make_video(env, XSS_TITLE)
    share = _create_share(env, video["id"])
    token = share["token"]
    r = env.anon.get(f"/s/{token}")
    assert r.status_code == 200, r.text[:200]
    body = r.text

    assert "<script>alert(1)</script>" not in body, "原始 <script> 未被转义"
    assert "<script>alert(3)</script>" not in body, "原始 </title><script> 未被转义"
    assert "<img src=x onerror=alert(2)>" not in body, "原始 img/onerror 未被转义"
    assert "&lt;script&gt;" in body, "标题未按 HTML 实体转义"
    assert "&lt;img src=x onerror=alert(2)&gt;" in body, "onerror 未被转义"
    # 标题元素与 h1 都不得被提前闭合
    assert body.count("</title>") == 1, "标题元素被提前闭合"

    ctype = r.headers.get("content-type", "")
    assert ctype.startswith("text/html"), f"Content-Type 异常: {ctype}"
    assert "charset=utf-8" in ctype.lower(), f"缺少 charset: {ctype}"
    assert r.headers.get("x-content-type-options") == "nosniff", "缺少 nosniff"
    assert "default-src 'none'" in r.headers.get("content-security-policy", ""), \
        "缺少 CSP"
    assert r.headers.get("cache-control") == "no-store"
    assert r.headers.get("referrer-policy") == "no-referrer"


def test_x_json_endpoint_is_valid_json_with_json_content_type(auth_env):
    """分享 JSON 接口：合法 JSON + application/json + nosniff，标题按数据原样返回。"""
    env = auth_env
    video = _make_video(env, XSS_TITLE)
    share = _create_share(env, video["id"])
    r = env.anon.get(f"/api/share/{share['token']}")
    assert r.status_code == 200, r.text[:200]
    ctype = r.headers.get("content-type", "")
    assert ctype.startswith("application/json"), f"Content-Type 异常: {ctype}"
    assert r.headers.get("x-content-type-options") == "nosniff"
    data = json.loads(r.text)  # 必须是合法 JSON
    assert data["title"] == XSS_TITLE, "JSON 里的标题被改写了"
    assert data["media_url"] == f"/api/share/{share['token']}/media"
    assert set(data.keys()) == {"title", "duration_ms", "expires_at", "media_url"}


def test_x_no_response_header_injection(auth_env):
    """标题里的 CRLF / 伪头不得出现在响应头里。"""
    env = auth_env
    video = _make_video(env, "CRLF-TITLE\r\nSet-Cookie: pwn=1\r\nX-Evil: 1")
    share = _create_share(env, video["id"])
    r = env.anon.get(f"/s/{share['token']}")
    assert r.status_code == 200
    assert "pwn" not in r.headers.get("set-cookie", ""), "响应头被注入了 Set-Cookie"
    assert "X-Evil" not in r.headers, "响应头被注入了自定义头"
    for k, v in r.headers.items():
        assert "\n" not in k and "\r" not in k, f"响应头名含控制字符: {k!r}"
        assert "\n" not in v and "\r" not in v, f"响应头值含控制字符: {k}={v!r}"


def test_x_media_response_headers_are_safe(auth_env):
    """媒体响应带 nosniff 与正确 MIME，不因文件名猜错类型。"""
    env = auth_env
    video = _make_video(env, "MEDIA-CT-TITLE")
    share = _create_share(env, video["id"])
    r = env.anon.get(f"/api/share/{share['token']}/media")
    assert r.status_code == 200
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert r.headers.get("content-type", "").startswith("video/mp4")
    assert r.headers.get("referrer-policy") == "no-referrer"


def test_x_head_share_page_has_no_body(auth_env):
    """HEAD /s/{token}：状态与头正确，body 为空（不重复吐标题）。"""
    env = auth_env
    video = _make_video(env, "HEAD-PAGE-TITLE")
    share = _create_share(env, video["id"])
    r = env.anon.head(f"/s/{share['token']}")
    assert r.status_code == 200, f"期望 200, 实际 {r.status_code}"
    assert r.content == b"", f"HEAD 分享页返回了 {len(r.content)} 字节"
    assert r.headers.get("content-type", "").startswith("text/html")
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert b"HEAD-PAGE-TITLE" not in r.content


def test_x_query_params_cannot_switch_video(local_env):
    """分享接口忽略 query 里的 video_id / asset_id，不能借参数换视频。"""
    env = local_env
    va = _make_video(env, "Q-A-TITLE", seed=b"AAAA")
    vb = _make_video(env, "Q-B-TITLE", seed=b"BBBB")
    sa = _create_share(env, va["id"])

    r = env.anon.get(f"/api/share/{sa['token']}",
                     params={"video_id": vb["id"], "asset_id": vb["id"]})
    assert r.status_code == 200
    assert r.json()["title"] == "Q-A-TITLE", "query 参数把分享换成了别的视频"

    r = env.anon.get(f"/api/share/{sa['token']}/media",
                     params={"video_id": vb["id"], "asset_id": vb["id"]})
    assert r.content == va["data"], "媒体接口被 query 参数换成了别的视频"
    assert b"Q-B-TITLE" not in r.content


# ================================================================== R Range 边界


def _range_case(env, token, header, expect_ok=False):
    return env.anon.get(f"/api/share/{token}/media", headers={"Range": header})


def test_r_malformed_ranges_not_server_error(auth_env):
    """畸形 Range：不得 5xx，且不得返回超出源文件范围的数据。

    记录实际解析口径：`bytes=0-abc` 这类前缀可解析的畸形头被宽松当成
    `bytes=0-`（206 整段），不构成越权（仍是同一份共享文件，且不超长）。
    """
    env = auth_env
    video = _make_video(env, "RANGE-TITLE")
    share = _create_share(env, video["id"])
    token = share["token"]
    size = len(video["data"])
    observed = {}
    for header in ("bytes=abc-def", "bytes=", "bytes=-", "bytes=x", "items=0-10",
                   "bytes=0-abc", "bytes= 0-10 "):
        r = _range_case(env, token, header)
        observed[header] = r.status_code
        assert r.status_code < 500, f"Range {header!r} 服务端错误 {r.status_code}"
        assert r.status_code in (200, 206, 416), \
            f"Range {header!r} 异常状态 {r.status_code}"
        if r.status_code == 416:
            assert len(r.content) == 0, f"Range {header!r} 416 却返回了内容"
            assert r.headers.get("content-range") == f"bytes */{size}"
            continue
        # 返回了内容：必须精确落在 Content-Range 声明的区间内，且不超出源文件
        cr = r.headers.get("content-range")
        assert cr, f"Range {header!r} 返回内容却没有 Content-Range"
        span = cr[len("bytes "):].split("/")[0]
        start, end = (int(x) for x in span.split("-"))
        assert 0 <= start <= end < size, f"Range {header!r} 区间越界 {cr}"
        assert r.content == video["data"][start:end + 1], \
            f"Range {header!r} 内容与声明区间不符"
    # 记录实测口径（报告用）
    assert observed["bytes=abc-def"] == 416
    assert observed["bytes=0-abc"] == 206  # 宽松解析为 bytes=0-


def test_r_out_of_bounds_range(auth_env):
    """超界 Range 返回 416 + Content-Range: bytes */size。"""
    env = auth_env
    video = _make_video(env, "RANGE-OOB-TITLE")
    share = _create_share(env, video["id"])
    token = share["token"]
    size = len(video["data"])
    for header in (f"bytes={size}-", f"bytes={size + 1000}-", f"bytes={size}-{size + 5}"):
        r = _range_case(env, token, header)
        assert r.status_code == 416, f"Range {header!r} 期望 416, 实际 {r.status_code}"
        assert r.headers.get("content-range") == f"bytes */{size}", \
            f"Range {header!r} Content-Range 异常: {r.headers.get('content-range')}"
        assert video["data"] not in r.content


def test_r_zero_suffix_range(auth_env):
    """bytes=-0：零长度后缀，不得返回内容。"""
    env = auth_env
    video = _make_video(env, "RANGE-ZERO-TITLE")
    share = _create_share(env, video["id"])
    token = share["token"]
    r = _range_case(env, token, "bytes=-0")
    assert r.status_code == 416, f"bytes=-0 期望 416, 实际 {r.status_code}"
    assert len(r.content) == 0, f"bytes=-0 返回了 {len(r.content)} 字节"


def test_r_inverted_range(auth_env):
    """bytes=10-5：起止倒置不得返回内容。"""
    env = auth_env
    video = _make_video(env, "RANGE-INV-TITLE")
    share = _create_share(env, video["id"])
    token = share["token"]
    r = _range_case(env, token, "bytes=10-5")
    assert r.status_code == 416, f"期望 416, 实际 {r.status_code}"
    assert len(r.content) == 0


def test_r_valid_range_returns_exact_bytes(auth_env):
    """正常 Range：206 + 精确字节 + 正确 Content-Range。"""
    env = auth_env
    video = _make_video(env, "RANGE-OK-TITLE")
    share = _create_share(env, video["id"])
    token = share["token"]
    size = len(video["data"])
    r = _range_case(env, token, "bytes=0-9")
    assert r.status_code == 206, f"期望 206, 实际 {r.status_code}"
    assert r.content == video["data"][0:10], "分段字节与源文件不一致"
    assert r.headers.get("content-range") == f"bytes 0-9/{size}"
    assert r.headers.get("content-length") == "10"

    r = _range_case(env, token, "bytes=-100")
    assert r.status_code == 206, f"期望 206, 实际 {r.status_code}"
    assert r.content == video["data"][-100:], "后缀分段字节与源文件不一致"
    assert r.headers.get("content-range") == f"bytes {size - 100}-{size - 1}/{size}"


def test_r_multi_range_does_not_leak(auth_env):
    """多段 Range：不得 5xx，也不得返回超出文件长度的内容。"""
    env = auth_env
    video = _make_video(env, "RANGE-MULTI-TITLE")
    share = _create_share(env, video["id"])
    token = share["token"]
    r = _range_case(env, token, "bytes=0-10,20-30")
    assert r.status_code < 500, f"多段 Range 服务端错误 {r.status_code}"
    assert r.status_code in (200, 206), f"多段 Range 异常状态 {r.status_code}"
    assert len(r.content) <= len(video["data"]), "多段 Range 返回了超长内容"
    if r.status_code == 206:
        # 服务端只应返回它声明的那一段，且内容必须来自源文件
        cr = r.headers.get("content-range", "")
        assert cr.startswith("bytes "), f"Content-Range 异常 {cr}"
        start, end = cr[len("bytes "):].split("/")[0].split("-")
        assert r.content == video["data"][int(start):int(end) + 1], \
            "多段 Range 返回的内容不在声明区间内"


def test_r_head_media_returns_headers_without_body(auth_env):
    """HEAD 媒体：状态与头正确，无 body 泄漏。"""
    env = auth_env
    video = _make_video(env, "HEAD-TITLE")
    share = _create_share(env, video["id"])
    token = share["token"]
    size = len(video["data"])
    r = env.anon.head(f"/api/share/{token}/media")
    assert r.status_code == 200, f"期望 200, 实际 {r.status_code}"
    assert r.headers.get("content-length") == str(size)
    assert r.headers.get("accept-ranges") == "bytes"
    assert r.headers.get("content-type", "").startswith("video/mp4")
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert r.content == b"", f"HEAD 泄露了 {len(r.content)} 字节"

    r = env.anon.head(f"/api/share/{token}/media", headers={"Range": "bytes=0-9"})
    assert r.status_code == 206, f"期望 206, 实际 {r.status_code}"
    assert r.headers.get("content-range") == f"bytes 0-9/{size}"
    assert r.content == b"", f"HEAD+Range 泄露了 {len(r.content)} 字节"


def test_r_after_revoke_head_and_range_become_410(auth_env):
    """撤销后：HEAD / Range / 整段全部 410，且不返回任何媒体字节。"""
    env = auth_env
    video = _make_video(env, "REVOKE-RANGE-TITLE")
    share = _create_share(env, video["id"])
    token = share["token"]
    assert env.anon.get(f"/api/share/{token}/media",
                         headers={"Range": "bytes=0-10"}).status_code == 206

    assert env.client.delete(f"/api/shares/{share['id']}").status_code == 200

    for method in ("GET", "HEAD"):
        r = env.anon.request(method, f"/api/share/{token}/media",
                             headers={"Range": "bytes=0-1023"})
        assert r.status_code == 410, f"撤销后 {method}+Range 应 410, 实际 {r.status_code}"
        assert video["data"] not in r.content
        if method == "HEAD":
            assert len(r.content) == 0, f"撤销后 HEAD 仍返回 {len(r.content)} 字节"
        else:
            # GET 返回的是错误 JSON，不是媒体
            assert "分享链接已撤销" in r.text, f"撤销后 GET 返回体异常: {r.text[:120]}"
            assert "<video" not in r.text
    r = env.anon.get(f"/s/{token}")
    assert r.status_code == 410
    assert b"<video" not in r.content


def test_r_after_expire_head_and_range_become_410(auth_env, monkeypatch):
    """过期后：HEAD / Range / 整段全部 410。"""
    env = auth_env
    video = _make_video(env, "EXPIRE-RANGE-TITLE")
    share = _create_share(env, video["id"])
    token = share["token"]
    assert env.anon.get(f"/api/share/{token}/media",
                         headers={"Range": "bytes=0-10"}).status_code == 206

    changed = _force_expired(env, share["id"], token)
    with contextlib.ExitStack() as stack:
        if not changed:
            stack.enter_context(_clock_ahead(monkeypatch))
        for method in ("GET", "HEAD"):
            r = env.anon.request(method, f"/api/share/{token}/media",
                                 headers={"Range": "bytes=0-1023"})
            assert r.status_code == 410, f"过期后 {method}+Range 应 410, 实际 {r.status_code}"
            assert video["data"] not in r.content


# ================================================================== I 多分享隔离


def test_i_two_shares_same_video_revoke_one(local_env):
    """同一视频两个分享：撤销 S1 后 S2 仍然可用。"""
    env = local_env
    video = _make_video(env, "TWO-SHARES-TITLE")
    s1 = _create_share(env, video["id"])
    s2 = _create_share(env, video["id"])
    assert s1["token"] != s2["token"]

    for s in (s1, s2):
        assert env.anon.get(f"/s/{s['token']}").status_code == 200

    assert env.client.delete(f"/api/shares/{s1['id']}").status_code == 200

    assert env.anon.get(f"/s/{s1['token']}").status_code == 410, "撤销的 S1 应 410"
    assert env.anon.get(f"/api/share/{s1['token']}").status_code == 410
    assert env.anon.get(f"/api/share/{s1['token']}/media").status_code == 410

    assert env.anon.get(f"/s/{s2['token']}").status_code == 200, "S2 应仍可用"
    r = env.anon.get(f"/api/share/{s2['token']}/media")
    assert r.status_code == 200
    assert r.content == video["data"], "S2 媒体内容不对"


def test_i_two_videos_no_crosstalk(local_env):
    """A 的分享与 B 的分享互不串台。"""
    env = local_env
    va = _make_video(env, "VIDEO-A-ONLY", seed=b"AAAA")
    vb = _make_video(env, "VIDEO-B-ONLY", seed=b"BBBB")
    sa = _create_share(env, va["id"])
    sb = _create_share(env, vb["id"])

    page_a = env.anon.get(f"/s/{sa['token']}").text
    page_b = env.anon.get(f"/s/{sb['token']}").text
    assert "VIDEO-A-ONLY" in page_a
    assert "VIDEO-B-ONLY" not in page_a, "A 的页面泄露了 B 的标题"
    assert "VIDEO-B-ONLY" in page_b
    assert "VIDEO-A-ONLY" not in page_b, "B 的页面泄露了 A 的标题"

    ma = env.anon.get(f"/api/share/{sa['token']}/media")
    mb = env.anon.get(f"/api/share/{sb['token']}/media")
    assert ma.content == va["data"], "A 的媒体串到了 B"
    assert mb.content == vb["data"], "B 的媒体串到了 A"
    assert ma.content != mb.content

    # 媒体接口忽略 query 里的其它 video_id
    r = env.anon.get(f"/api/share/{sa['token']}/media",
                     params={"video_id": vb["id"], "asset_id": vb["id"]})
    assert r.content == va["data"], "媒体接口被 query 参数串台"


def test_i_invalid_token_shapes(local_env):
    """无效 token：超长、空 token、非法字符，一律 404，且不得落到工作台首页。"""
    env = local_env
    video = _make_video(env, "INVALID-TOKEN-TITLE")
    share = _create_share(env, video["id"])

    long_129 = "a" * 129
    long_128 = "b" * 128
    for token in (long_129, long_128, "bad!token", "tok en", "tok/../x", "%2e%2e"):
        r = env.anon.get(f"/api/share/{token}")
        assert r.status_code == 404, f"token {token[:8]!r}… 期望 404, 实际 {r.status_code}"
        assert b"INVALID-TOKEN-TITLE" not in r.content
        assert video["data"] not in r.content

    for p in ("/s/", "/api/share/"):
        r = env.anon.get(p)
        assert r.status_code == 404, f"{p} 期望 404, 实际 {r.status_code}"
        assert video["data"] not in r.content
    assert env.anon.get(f"/s/{share['token']}").status_code == 200, "合法 token 仍应可用"


def test_i_empty_token_never_returns_workbench_index(local_env, tmp_path, monkeypatch):
    """空 token 路径不得返回工作台 index.html。

    用裸 ASGI scope 发请求：httpx 会把 `//s/` 当成 network-path reference
    解析成 http://s/（path 变成 /），那是客户端 artifact，不能用来测应用。
    """
    env = local_env
    dist = tmp_path / "web-dist"
    dist.mkdir()
    index_text = '<!doctype html><div id="root">workbench-fixture</div>'
    (dist / "index.html").write_text(index_text, encoding="utf-8")
    monkeypatch.setenv("VIDLEARN_WEB_DIST", str(dist))
    index = env.client.get("/")
    assert index.status_code == 200, "基线: 首页应 200"
    assert index.text == index_text

    for p in ("/s/", "/s", "/api/share/", "//s/", "/s//", "/s/."):
        status, hdrs, body = raw_request(env.app, "GET", p)
        assert body.decode("utf-8", "replace") != index_text, \
            f"{p} 返回了工作台 index.html (status {status})"
        assert status != 200 or b"<div id=\"root\"" not in body, \
            f"{p} 返回了工作台根节点 (status {status})"
        assert b"<video" not in body, f"{p} 返回了可播放页面"


# ================================================================== L 本地模式


def test_l_local_mode_public_and_admin_behavior(local_env):
    """本地默认模式（未启用登录保护）：记录分享与管理接口的实际行为。"""
    env = local_env
    video = _make_video(env, "LOCAL-MODE-TITLE")
    share = _create_share(env, video["id"])
    token = share["token"]

    assert env.anon.get(f"/s/{token}").status_code == 200, "本地模式分享页应 200"
    assert env.anon.get(f"/api/share/{token}").status_code == 200, "本地模式分享信息应 200"
    r = env.anon.get(f"/api/share/{token}/media")
    assert r.status_code == 200
    assert r.content == video["data"]

    # 管理接口在本地模式（无登录门）可用 —— 与设计一致：本地免登录
    r = env.anon.get("/api/shares")
    assert r.status_code == 200, f"本地模式 /api/shares 应 200, 实际 {r.status_code}"
    assert isinstance(r.json(), list)

    r = env.anon.post("/api/shares", json={"video_id": video["id"]})
    assert r.status_code == 201, f"本地模式创建分享应 201, 实际 {r.status_code}"
    new_id = r.json()["id"]
    assert env.anon.delete(f"/api/shares/{new_id}").status_code == 200


def test_l_local_mode_expired_and_revoked_still_blocked(local_env):
    """本地模式下过期 / 撤销仍然生效（不受登录门影响）。"""
    env = local_env
    video = _make_video(env, "LOCAL-EXPIRE-TITLE")
    share = _create_share(env, video["id"])
    token = share["token"]
    assert env.anon.get(f"/s/{token}").status_code == 200

    changed = _force_expired(env, share["id"], token)
    assert changed, "未能把分享改成过期"
    r = env.anon.get(f"/s/{token}")
    assert r.status_code == 410, f"本地模式过期应 410, 实际 {r.status_code}"
    assert b"<video" not in r.content
