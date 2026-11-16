"""B站传输层（transport）测试。

覆盖：
- transport 选择与 auto 降级逻辑
- 412 归类为 blocked（而非 internal），且可触发降级
- ApiTransport：BV 解析、qn 映射、轨选择、HTML 拦截识别、API code 映射
- 降级合并错误信息（保留各通道原始输出）
- 公开接口兼容性（probe/fetch_media/fetch_subtitles 签名不变）
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from apps.adapters.base import AcquireError, ErrorCode, FetchOpts, MediaResult, VideoMeta
from apps.adapters.bili_api import ApiTransport
from apps.adapters.bili_transport import FALLBACK_CODES, should_fallback
from apps.adapters.bili_ytdlp import YtDlpTransport
from apps.adapters.bilibili import BilibiliAdapter


# ---------- transport 选择 ----------
def test_transport_selection_auto():
    a = BilibiliAdapter(transport="auto")
    assert [t.name for t in a._transports()] == ["ytdlp", "api"]


def test_transport_selection_api_only():
    a = BilibiliAdapter(transport="api")
    assert [t.name for t in a._transports()] == ["api"]


def test_transport_selection_ytdlp_only():
    a = BilibiliAdapter(transport="ytdlp")
    assert [t.name for t in a._transports()] == ["ytdlp"]


def test_transport_unknown_falls_back_to_auto():
    a = BilibiliAdapter(transport="nonsense")
    assert [t.name for t in a._transports()] == ["ytdlp", "api"]


# ---------- 降级判定 ----------
def test_fallback_codes_include_blocked():
    """412/风控必须能触发降级，否则 auto 模式形同虚设。"""
    assert ErrorCode.BLOCKED in FALLBACK_CODES
    assert ErrorCode.FORMAT_CHANGED in FALLBACK_CODES


def test_should_fallback_yes():
    for code in (ErrorCode.BLOCKED, ErrorCode.FORMAT_CHANGED, ErrorCode.MEDIA_INVALID):
        assert should_fallback(AcquireError(code, "x")) is True


def test_should_fallback_no():
    """登录/授权类错误换通道也没用，不应无谓重试。"""
    for code in (ErrorCode.NEED_LOGIN, ErrorCode.NOT_AUTHORIZED,
                 ErrorCode.UNSUPPORTED_URL, ErrorCode.QUOTA):
        assert should_fallback(AcquireError(code, "x")) is False


# ---------- 412 分类（核心回归） ----------
def test_412_classified_as_blocked():
    t = YtDlpTransport()
    e = t._classify(
        "ERROR: [BiliBili] 1eyNR6bE5N: Unable to download webpage: "
        "HTTP Error 412: Precondition Failed", "")
    assert e.code == ErrorCode.BLOCKED
    assert "412" in e.message or "风控" in e.message
    assert e.retryable is False
    assert e.detail and "412" in e.detail


def test_412_keeps_raw_detail():
    t = YtDlpTransport()
    e = t._classify("HTTP Error 412: Precondition Failed", "")
    assert e.detail


# ---------- ApiTransport: BV 解析 ----------
@pytest.mark.parametrize("url,expect", [
    ("https://www.bilibili.com/video/BV1eyNR6bE5N/", "BV1eyNR6bE5N"),
    ("https://www.bilibili.com/video/BV1eyNR6bE5N/?spm_id_from=333", "BV1eyNR6bE5N"),
    ("BV1eyNR6bE5N", "BV1eyNR6bE5N"),
    ("https://www.bilibili.com/list/watchlater?bvid=BV1eyNR6bE5N", "BV1eyNR6bE5N"),
])
def test_extract_bvid(url, expect):
    from apps.adapters.bili_api import _extract_bvid
    assert _extract_bvid(url) == expect


def test_extract_bvid_invalid():
    from apps.adapters.bili_api import _extract_bvid
    assert _extract_bvid("https://www.bilibili.com/") is None
    assert _extract_bvid("") is None


# ---------- ApiTransport: qn 映射 ----------
@pytest.mark.parametrize("height,qn", [
    (1080, 80), (1440, 80), (720, 64), (480, 32), (360, 16), (240, 16),
])
def test_qn_mapping(height, qn):
    t = ApiTransport()
    assert t._qn_for_height(height) == qn


# ---------- ApiTransport: 轨选择 ----------
def _dash():
    return {
        "video": [
            {"height": 1080, "codecs": "av01.0.08M", "bandwidth": 333000, "baseUrl": "v-av01-1080"},
            {"height": 1080, "codecs": "avc1.640033", "bandwidth": 760000, "baseUrl": "v-avc1-1080"},
            {"height": 360, "codecs": "avc1.640033", "bandwidth": 100000, "baseUrl": "v-avc1-360"},
        ],
        "audio": [
            {"codecs": "mp4a.40.2", "bandwidth": 92000, "baseUrl": "a-92"},
            {"codecs": "mp4a.40.2", "bandwidth": 132000, "baseUrl": "a-132"},
        ],
    }


def test_pick_video_prefers_avc1():
    """优先 H.264：av01/hevc 浏览器兼容差（与 yt-dlp 通道策略一致）。"""
    t = ApiTransport()
    assert t._pick_video(_dash(), None) == "v-avc1-1080"


def test_pick_video_respects_max_height():
    t = ApiTransport()
    assert t._pick_video(_dash(), 480) == "v-avc1-360"


def test_pick_video_empty():
    t = ApiTransport()
    assert t._pick_video({}, None) is None


def test_pick_audio_highest_bandwidth():
    t = ApiTransport()
    assert t._pick_audio(_dash()) == "a-132"


def test_pick_audio_empty():
    t = ApiTransport()
    assert t._pick_audio({}) is None


# ---------- ApiTransport: 风控识别 ----------
class _FakeResp:
    def __init__(self, body: str):
        self._b = body.encode("utf-8")

    def read(self):
        return self._b


def _patch_urlopen(monkeypatch, body: str):
    def fake(req, timeout=0):
        return _FakeResp(body)
    monkeypatch.setattr("urllib.request.urlopen", fake)


def test_api_html_interception_raises_blocked(monkeypatch):
    """风控把 JSON 换成 HTML 时必须识别为 blocked，而不是 JSON 解析错。"""
    _patch_urlopen(monkeypatch, "<!DOCTYPE html><html><body>blocked</body></html>")
    t = ApiTransport()
    with pytest.raises(AcquireError) as ei:
        t._api_get("https://api.bilibili.com/x/web-interface/view?bvid=BV1eyNR6bE5N")
    assert ei.value.code == ErrorCode.BLOCKED
    assert "风控" in ei.value.message


def test_api_412_code_raises_blocked(monkeypatch):
    _patch_urlopen(monkeypatch, '{"code": -412, "message": "请求被拦截"}')
    t = ApiTransport()
    with pytest.raises(AcquireError) as ei:
        t._api_get("https://api.bilibili.com/x/web-interface/view?bvid=BV1eyNR6bE5N")
    assert ei.value.code == ErrorCode.BLOCKED


def test_api_need_login_code(monkeypatch):
    _patch_urlopen(monkeypatch, '{"code": -101, "message": "账号未登录"}')
    t = ApiTransport()
    with pytest.raises(AcquireError) as ei:
        t._api_get("https://api.bilibili.com/x/web-interface/view?bvid=BV1eyNR6bE5N")
    assert ei.value.code == ErrorCode.NEED_LOGIN


def test_api_not_authorized_code(monkeypatch):
    _patch_urlopen(monkeypatch, '{"code": 62002, "message": "稿件不可见"}')
    t = ApiTransport()
    with pytest.raises(AcquireError) as ei:
        t._api_get("https://api.bilibili.com/x/web-interface/view?bvid=BV1eyNR6bE5N")
    assert ei.value.code == ErrorCode.NOT_AUTHORIZED


def test_api_ok_returns_data(monkeypatch):
    _patch_urlopen(monkeypatch, '{"code": 0, "data": {"bvid": "BV1eyNR6bE5N", "cid": 123}}')
    t = ApiTransport()
    d = t._api_get("https://api.bilibili.com/x/web-interface/view?bvid=BV1eyNR6bE5N")
    assert d["cid"] == 123


def test_api_non_json_raises_format_changed(monkeypatch):
    _patch_urlopen(monkeypatch, "not a json at all")
    t = ApiTransport()
    with pytest.raises(AcquireError) as ei:
        t._api_get("https://api.bilibili.com/x/web-interface/view?bvid=BV1eyNR6bE5N")
    assert ei.value.code == ErrorCode.FORMAT_CHANGED


# ---------- ApiTransport: probe ----------
def test_api_probe_builds_meta(monkeypatch):
    t = ApiTransport()
    view = {
        "bvid": "BV1eyNR6bE5N", "aid": 116935417137950, "cid": 40043351973,
        "title": "测试标题", "duration": 597, "pic": "http://x/cover.jpg",
        "owner": {"name": "作者A"}, "pages": [{"cid": 40043351973}],
    }
    playurl = {"dash": {"video": [{"height": 1080}, {"height": 720}]}}

    calls = []

    def fake_get(url):
        calls.append(url)
        return view if "web-interface/view" in url else playurl

    monkeypatch.setattr(t, "_api_get", fake_get)
    meta = __import__("asyncio").run(t.probe("https://www.bilibili.com/video/BV1eyNR6bE5N/"))
    assert isinstance(meta, VideoMeta)
    assert meta.platform == "bilibili"
    assert meta.platform_video_id == "BV1eyNR6bE5N"
    assert meta.title == "测试标题"
    assert meta.author == "作者A"
    assert meta.duration_ms == 597000
    assert meta.available_heights == [1080, 720]
    assert meta.extra["cid"] == 40043351973


def test_api_probe_invalid_url():
    t = ApiTransport()
    with pytest.raises(AcquireError) as ei:
        __import__("asyncio").run(t.probe("https://example.com/xxx"))
    assert ei.value.code == ErrorCode.UNSUPPORTED_URL


# ---------- auto 降级（核心行为） ----------
def test_auto_falls_back_on_blocked():
    """yt-dlp 遇到 412 时必须自动切到 API 通道并成功。"""
    a = BilibiliAdapter(transport="auto")

    async def ytdlp_blocked(url):
        raise AcquireError(ErrorCode.BLOCKED, "HTTP 412", detail="yt-dlp raw")

    async def api_ok(url):
        return VideoMeta(platform="bilibili", platform_video_id="BV1eyNR6bE5N",
                         title="来自API", duration_ms=1000)

    a._ytdlp_t.probe = ytdlp_blocked
    a._api_t.probe = api_ok
    meta = __import__("asyncio").run(a.probe("https://www.bilibili.com/video/BV1eyNR6bE5N/"))
    assert meta.title == "来自API"


def test_auto_no_fallback_on_need_login():
    """登录类错误不应降级（换通道也没用）。"""
    a = BilibiliAdapter(transport="auto")
    called = {"api": False}

    async def ytdlp_login(url):
        raise AcquireError(ErrorCode.NEED_LOGIN, "需要登录")

    async def api_probe(url):
        called["api"] = True
        return VideoMeta(platform="bilibili", platform_video_id="x", title="t")

    a._ytdlp_t.probe = ytdlp_login
    a._api_t.probe = api_probe
    with pytest.raises(AcquireError) as ei:
        __import__("asyncio").run(a.probe("https://www.bilibili.com/video/BV1eyNR6bE5N/"))
    assert ei.value.code == ErrorCode.NEED_LOGIN
    assert called["api"] is False


def test_auto_merges_errors_when_all_fail():
    """两条通道都失败时，错误里要能看到各自原因（便于前端排障）。"""
    a = BilibiliAdapter(transport="auto")

    async def ytdlp_blocked(url):
        raise AcquireError(ErrorCode.BLOCKED, "HTTP 412", detail="ytdlp-stderr")

    async def api_blocked(url):
        raise AcquireError(ErrorCode.BLOCKED, "API 也被拦", detail="api-html")

    a._ytdlp_t.probe = ytdlp_blocked
    a._api_t.probe = api_blocked
    with pytest.raises(AcquireError) as ei:
        __import__("asyncio").run(a.probe("https://www.bilibili.com/video/BV1eyNR6bE5N/"))
    msg = ei.value.message
    assert "所有获取通道均失败" in msg
    assert "HTTP 412" in msg and "API 也被拦" in msg
    assert "ytdlp-stderr" in ei.value.detail
    assert "api-html" in ei.value.detail


def test_auto_falls_back_on_non_acquire_exception():
    """通道自身抛非 AcquireError 异常时也要能降级，不能整条链路崩掉。"""
    a = BilibiliAdapter(transport="auto")

    async def ytdlp_boom(url):
        raise RuntimeError("进程崩溃")

    async def api_ok(url):
        return VideoMeta(platform="bilibili", platform_video_id="BV1", title="兜底成功")

    a._ytdlp_t.probe = ytdlp_boom
    a._api_t.probe = api_ok
    meta = __import__("asyncio").run(a.probe("https://www.bilibili.com/video/BV1eyNR6bE5N/"))
    assert meta.title == "兜底成功"


def test_forced_api_does_not_try_ytdlp():
    a = BilibiliAdapter(transport="api")
    touched = {"ytdlp": False}

    async def ytdlp_probe(url):
        touched["ytdlp"] = True
        return VideoMeta(platform="bilibili", platform_video_id="x", title="ytdlp")

    async def api_probe(url):
        return VideoMeta(platform="bilibili", platform_video_id="x", title="api")

    a._ytdlp_t.probe = ytdlp_probe
    a._api_t.probe = api_probe
    meta = __import__("asyncio").run(a.probe("https://www.bilibili.com/video/BV1eyNR6bE5N/"))
    assert meta.title == "api"
    assert touched["ytdlp"] is False


# ---------- 公开接口兼容性 ----------
def test_public_api_surface_unchanged():
    """重构后对外接口必须保持一致（api_s2/api_s3 依赖这些）。"""
    a = BilibiliAdapter()
    for m in ("probe", "fetch_media", "fetch_subtitles", "verify_login",
              "fetch_fav_folders", "fetch_fav_items", "can_handle"):
        assert hasattr(a, m), m
    assert a.name == "bilibili"


def test_can_handle():
    import asyncio
    a = BilibiliAdapter()
    assert asyncio.run(a.can_handle("https://www.bilibili.com/video/BV1eyNR6bE5N/"))
    assert asyncio.run(a.can_handle("BV1eyNR6bE5N"))
    assert not asyncio.run(a.can_handle("https://www.douyin.com/x"))


# ---------- 字幕分片选择（B站 随机返回不同分片） ----------
def test_subtitle_picks_most_complete_fragment():
    """B站 每次返回的字幕分片不同：不能拿到第一个就返回，要挑覆盖最完整的。

    实测现象：同一视频可能拿到 0~597s(99.8%)、33~3275s(越界542%)、
    或只有 0~179s(30%) 的分片。
    """
    import asyncio

    a = BilibiliAdapter(refetch_attempts=3)
    duration = 598000

    # 依次返回：越界污染版 → 残缺片段 → 完整版
    seq = [
        {"cues": [{"from": 33.3, "to": 3275.7, "content": "污染"}]},
        {"cues": [{"from": 0.0, "to": 179.3, "content": "片段"}]},
        {"cues": [{"from": 0.0, "to": 597.0, "content": "完整"}]},
    ]
    idx = {"i": 0}

    async def fake_api_get(url, cookie):
        if "web-interface/view" in url:
            return {"code": 0, "data": {"aid": 1, "cid": 2, "duration": 598}}
        if "player/v2" in url:
            return {"code": 0, "data": {"subtitle": {"subtitles": [
                {"lan": "ai-zh", "ai_type": 0, "subtitle_url": "//sub"}]}}}
        # 字幕内容：按序返回
        i = min(idx["i"], len(seq) - 1)
        idx["i"] += 1
        return {"body": seq[i]["cues"]}

    a._api_get = fake_api_get
    r = asyncio.run(a.fetch_subtitles("https://www.bilibili.com/video/BV1eyNR6bE5N/"))
    assert r["chosen"] is not None
    assert r["chosen"]["coverage_ratio"] >= 0.95
    assert r["chosen"]["cues"][0]["text"] == "完整"


def test_subtitle_returns_best_partial_if_no_complete():
    """全都不是完整版时，返回覆盖最好的那个，而不是直接判失败。"""
    import asyncio

    a = BilibiliAdapter(refetch_attempts=2)

    async def fake_api_get(url, cookie):
        if "web-interface/view" in url:
            return {"code": 0, "data": {"aid": 1, "cid": 2, "duration": 598}}
        if "player/v2" in url:
            return {"code": 0, "data": {"subtitle": {"subtitles": [
                {"lan": "ai-zh", "ai_type": 0, "subtitle_url": "//sub"}]}}}
        return {"body": [{"from": 0.0, "to": 300.0, "content": "半段"}]}

    a._api_get = fake_api_get
    r = asyncio.run(a.fetch_subtitles("https://www.bilibili.com/video/BV1eyNR6bE5N/"))
    assert r["chosen"] is not None
    assert 0.4 < r["chosen"]["coverage_ratio"] < 0.95
