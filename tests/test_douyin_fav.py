"""抖音收藏夹读取（登录态批量导入）离线单元测试。

不依赖真实浏览器/网络：解析函数、适配器错误映射、接口层都用 mock。
"""
import json
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from apps.adapters.base import AcquireError, ErrorCode
from apps.adapters.douyin import DouyinAdapter
from apps.core import douyin_browser


# ---------------- 解析层 ----------------
def test_parse_collect_folders_shape():
    payload = {
        "status_code": 0,
        "collects_infos": [
            {"collects_id": "701", "collects_name": "默认收藏", "total_number": 12,
             "cover_url": "http://c.jpg"},
            {"collects_id": "", "collects_name": "无ID应跳过", "total_number": 1},
            {"collects_id": "702", "collects_name": "教程", "total_number": 3},
        ],
    }
    folders = douyin_browser._parse_collect_folders(payload)
    assert [f["id"] for f in folders] == ["701", "702"]
    assert folders[0]["title"] == "默认收藏" and folders[0]["count"] == 12


def test_parse_collect_folders_collects_list():
    """2026-12 实测响应：收藏夹列表在 collects_list 字段。"""
    payload = {
        "status_code": 0,
        "collects_list": [
            {"collects_id": "801", "collects_name": "我的收藏夹", "total_number": 7,
             "cover_url": "http://cover.jpg"},
            {"collects_id": "", "collects_name": "无ID应跳过", "total_number": 1},
        ],
        "has_more": 0,
        "cursor": 0,
    }
    folders = douyin_browser._parse_collect_folders(payload)
    assert folders == [{"id": "801", "title": "我的收藏夹", "count": 7,
                        "cover": "http://cover.jpg"}]


def test_parse_collect_folders_collects_list_null():
    """空收藏夹时 collects_list 为 null，返回空列表且不报错。"""
    assert douyin_browser._parse_collect_folders({"collects_list": None}) == []


def test_parse_collect_folders_alternate_fields():
    # 兼容不同版本字段名
    payload = {"data": {"collects": [
        {"collect_id": "9", "name": "另一个", "count": 4},
    ]}}
    folders = douyin_browser._parse_collect_folders(payload)
    assert folders == [{"id": "9", "title": "另一个", "count": 4, "cover": ""}]


def test_parse_collect_videos_skips_invalid():
    payload = {
        "has_more": True,
        "cursor": 20,
        "aweme_list": [
            {"aweme_id": "111", "desc": "视频一", "author": {"nickname": "作者A"},
             "video": {"duration": 61000, "cover": {"url_list": ["http://c1.jpg"]}}},
            {"desc": "无 id 跳过"},
            {"aweme_id": "222", "desc": "", "author": {"nickname": "作者B"},
             "video": {"duration": 120000}},
        ],
    }
    r = douyin_browser._parse_collect_videos(payload)
    assert r["has_more"] is True and r["cursor"] == 20
    assert [it["aweme_id"] for it in r["items"]] == ["111", "222"]
    assert r["items"][0]["title"] == "视频一"
    assert r["items"][0]["duration_ms"] == 61000
    assert r["items"][0]["author"] == "作者A"
    assert r["items"][0]["url"] == "https://www.douyin.com/video/111"
    assert r["items"][1]["title"] == "抖音视频"  # 空 desc 兜底


def test_parse_collect_videos_empty():
    r = douyin_browser._parse_collect_videos({})
    assert r["items"] == [] and r["has_more"] is False


# ---------------- 分页（fetch_collect_videos 真正翻页） ----------------
def _vpage(*ids, has_more=True, cursor=0):
    """构造一页 collects/video/list 响应。"""
    return {
        "has_more": has_more,
        "cursor": cursor,
        "aweme_list": [
            {"aweme_id": i, "desc": f"视频{i}", "author": {"nickname": "A"},
             "video": {"duration": 1000}}
            for i in ids
        ],
    }


@pytest.mark.asyncio
async def test_fetch_collect_folders_uses_favorites_folder_tab(monkeypatch):
    """收藏夹页必须用 favorite_collection/favorite_folder 参数，旧的 showTab=collect 不再触发接口。"""
    seen = {}

    async def fake_open(api_keyword, page_url, captured, **kw):
        seen["api"] = api_keyword
        seen["url"] = page_url
        captured["folders"] = {
            "status_code": 0,
            "collects_list": [
                {"collects_id": "701", "collects_name": "默认收藏", "total_number": 2},
            ],
        }

    monkeypatch.setattr(douyin_browser, "_open_collect_page", fake_open)
    r = await douyin_browser.fetch_collect_folders()
    assert seen["api"] == douyin_browser._COLLECTS_LIST_API
    assert "showTab=favorite_collection" in seen["url"]
    assert "showSubTab=favorite_folder" in seen["url"]
    assert r["folders"] == [{"id": "701", "title": "默认收藏", "count": 2, "cover": ""}]


@pytest.mark.asyncio
async def test_fetch_collect_videos_uses_favorites_folder_tab(monkeypatch):
    """收藏夹内视频页同样用新 tab 参数，并保留 collects_id。"""
    monkeypatch.setattr(douyin_browser, "playwright_available", lambda: True)
    seen = {}

    async def fake_pages(url, need_index, **kw):
        seen["url"] = url
        return [_vpage("1", has_more=False)]

    monkeypatch.setattr(douyin_browser, "_open_collect_videos_pages", fake_pages)
    r = await douyin_browser.fetch_collect_videos("999", cursor=0)
    assert "showTab=favorite_collection" in seen["url"]
    assert "showSubTab=favorite_folder" in seen["url"]
    assert "collects_id=999" in seen["url"]
    assert [it["aweme_id"] for it in r["items"]] == ["1"]


@pytest.mark.asyncio
async def test_fetch_collect_videos_page0(monkeypatch):
    """第 0 页：返回首屏，游标前进到第 1 页。"""
    monkeypatch.setattr(douyin_browser, "playwright_available", lambda: True)

    async def fake_pages(url, need_index, **kw):
        assert need_index == 0
        return [_vpage("1", "2", has_more=True), _vpage("3", "4", has_more=False)]

    monkeypatch.setattr(douyin_browser, "_open_collect_videos_pages", fake_pages)
    r = await douyin_browser.fetch_collect_videos("999", cursor=0)
    assert [it["aweme_id"] for it in r["items"]] == ["1", "2"]
    assert r["cursor"] == 1
    assert r["has_more"] is True


@pytest.mark.asyncio
async def test_fetch_collect_videos_page1(monkeypatch):
    """第 1 页：返回第二屏（不是首屏），并正确收口。"""
    monkeypatch.setattr(douyin_browser, "playwright_available", lambda: True)

    async def fake_pages(url, need_index, **kw):
        assert need_index == 1
        return [_vpage("1", "2", has_more=True), _vpage("3", "4", has_more=False)]

    monkeypatch.setattr(douyin_browser, "_open_collect_videos_pages", fake_pages)
    r = await douyin_browser.fetch_collect_videos("999", cursor=1)
    assert [it["aweme_id"] for it in r["items"]] == ["3", "4"]
    assert r["cursor"] == 2
    assert r["has_more"] is False


@pytest.mark.asyncio
async def test_fetch_collect_videos_out_of_range_returns_empty(monkeypatch):
    """越界页：空 items + has_more=False，绝不重复返回首屏。"""
    monkeypatch.setattr(douyin_browser, "playwright_available", lambda: True)

    async def fake_pages(url, need_index, **kw):
        return [_vpage("1", has_more=False)]

    monkeypatch.setattr(douyin_browser, "_open_collect_videos_pages", fake_pages)
    r = await douyin_browser.fetch_collect_videos("999", cursor=5)
    assert r["items"] == []
    assert r["has_more"] is False
    assert isinstance(r["cursor"], int)


@pytest.mark.asyncio
async def test_load_more_loop_never_repeats_first_screen(monkeypatch):
    """模拟前端「加载更多」点击循环：不重复追加首屏，到底后自动收口。"""
    monkeypatch.setattr(douyin_browser, "playwright_available", lambda: True)
    pages = [_vpage("1", "2", has_more=True), _vpage("3", "4", has_more=False)]

    async def fake_pages(url, need_index, **kw):
        return pages

    monkeypatch.setattr(douyin_browser, "_open_collect_videos_pages", fake_pages)
    cursor, seen, rounds = 0, [], 0
    while True:
        r = await douyin_browser.fetch_collect_videos("999", cursor=cursor)
        rounds += 1
        assert isinstance(r["cursor"], int)
        seen.extend(it["aweme_id"] for it in r["items"])
        assert len(seen) == len(set(seen))          # 任何一轮都不重复
        if not r["has_more"] or rounds > 5:
            break
        cursor = r["cursor"]
    assert seen == ["1", "2", "3", "4"]
    assert rounds == 2


@pytest.mark.asyncio
async def test_fetch_collect_videos_has_more_via_next_page(monkeypatch):
    """本页缺 has_more 字段、但已截获后续页时仍应报告 has_more=True。"""
    monkeypatch.setattr(douyin_browser, "playwright_available", lambda: True)

    async def fake_pages(url, need_index, **kw):
        return [{"aweme_list": [{"aweme_id": "1"}]},      # 无 has_more 字段
                {"aweme_list": [{"aweme_id": "2"}]}]

    monkeypatch.setattr(douyin_browser, "_open_collect_videos_pages", fake_pages)
    r = await douyin_browser.fetch_collect_videos("999", cursor=0)
    assert r["has_more"] is True
    assert r["cursor"] == 1


@pytest.mark.asyncio
async def test_fetch_collect_videos_empty_page_no_spin(monkeypatch):
    """页存在但没有任何有效条目：has_more 必须为 False，避免前端原地打转。"""
    monkeypatch.setattr(douyin_browser, "playwright_available", lambda: True)

    async def fake_pages(url, need_index, **kw):
        return [_vpage(has_more=True), _vpage(has_more=True)]   # 全是空列表

    monkeypatch.setattr(douyin_browser, "_open_collect_videos_pages", fake_pages)
    r = await douyin_browser.fetch_collect_videos("999", cursor=0)
    assert r["items"] == []
    assert r["has_more"] is False
    assert r["cursor"] == 1


@pytest.mark.asyncio
async def test_fetch_collect_videos_requires_confirmed_next_page(monkeypatch):
    """只截到本页时，哪怕页面自报 has_more=True 也不能报 True（P0）。

    has_more 必须由「真的截到下一页」证明，否则前端会一直请求却拿不到新内容。
    """
    monkeypatch.setattr(douyin_browser, "playwright_available", lambda: True)

    async def fake_pages(url, need_index, **kw):
        return [_vpage("1", has_more=True)]

    monkeypatch.setattr(douyin_browser, "_open_collect_videos_pages", fake_pages)
    r = await douyin_browser.fetch_collect_videos("999", cursor=0)
    assert r["has_more"] is False and r["cursor"] == 1


@pytest.mark.asyncio
async def test_fetch_collect_videos_deep_page_maps_correctly(monkeypatch):
    """深层页取第 N 页（不能退回首屏），页序来自游标链。"""
    monkeypatch.setattr(douyin_browser, "playwright_available", lambda: True)
    chain = [_vpage("1", "2", has_more=True, cursor=20),
             _vpage("3", "4", has_more=True, cursor=40),
             _vpage("5", "6", has_more=False, cursor=0)]
    seen = {}

    async def fake_pages(url, need_index, **kw):
        seen["need"] = need_index
        return chain

    monkeypatch.setattr(douyin_browser, "_open_collect_videos_pages", fake_pages)
    r = await douyin_browser.fetch_collect_videos("999", cursor=2)
    assert seen["need"] == 2
    assert [it["aweme_id"] for it in r["items"]] == ["5", "6"]
    assert r["cursor"] == 3 and r["has_more"] is False


@pytest.mark.asyncio
async def test_fetch_collect_videos_need_login(monkeypatch):
    """未登录/被风控（一页都没截到）走 need_login，而不是返回空页。"""
    monkeypatch.setattr(douyin_browser, "playwright_available", lambda: True)

    async def fake_pages(url, need_index, **kw):
        return []

    monkeypatch.setattr(douyin_browser, "_open_collect_videos_pages", fake_pages)
    with pytest.raises(douyin_browser.DouyinResolveError) as ei:
        await douyin_browser.fetch_collect_videos("999")
    assert ei.value.kind == "need_login"


def test_cursor_page_index_normalizes():
    """cursor 对外是页码；认不出的游标返回 None（不回退首屏）。"""
    assert douyin_browser._cursor_page_index(0) == 0
    assert douyin_browser._cursor_page_index(3) == 3
    assert douyin_browser._cursor_page_index("2") == 2
    assert douyin_browser._cursor_page_index(-1) is None
    assert douyin_browser._cursor_page_index(1699999999999) is None   # 旧 max_cursor 时间戳
    assert douyin_browser._cursor_page_index(1001) is None
    assert douyin_browser._cursor_page_index(None) is None
    assert douyin_browser._cursor_page_index("bad") is None
    assert douyin_browser._cursor_page_index(True) is None


def test_page_signature_includes_all_ids_and_body_hash():
    """指纹要覆盖整页 id 与 body 哈希：前 3 条相同也可能是不同页（P2）。"""
    a = _vpage("1", "2", "3", "4", has_more=True, cursor=10)
    b = _vpage("1", "2", "3", "5", has_more=True, cursor=10)
    assert a["aweme_list"][:3] == b["aweme_list"][:3]      # 前 3 条一模一样
    assert douyin_browser._page_signature(a) != douyin_browser._page_signature(b)
    # 同一页重复返回（含无 cursor 的响应）指纹一致
    c = _vpage("1", "2", has_more=True, cursor=10)
    d = _vpage("1", "2", has_more=True, cursor=10)
    assert douyin_browser._page_signature(c) == douyin_browser._page_signature(d)
    no_cursor = {"aweme_list": [{"aweme_id": "7"}], "has_more": True}
    assert douyin_browser._page_signature(no_cursor) == \
        douyin_browser._page_signature(dict(no_cursor))


def _entry(req_cursor, payload):
    return {"key": str(req_cursor), "payload": payload}


def test_pages_from_entries_orders_by_cursor_not_arrival():
    """响应乱序到达时，页序仍按 cursor 链（P0）。"""
    p0 = _vpage("1", "2", has_more=True, cursor=20)
    p1 = _vpage("3", "4", has_more=True, cursor=40)
    p2 = _vpage("5", "6", has_more=False, cursor=0)
    pages = douyin_browser._pages_from_entries(
        [_entry(40, p2), _entry(0, p0), _entry(20, p1)])
    assert [p["aweme_list"][0]["aweme_id"] for p in pages] == ["1", "3", "5"]


def test_pages_from_entries_dedupes_duplicate_response():
    """同一页重复返回（网络重试/视图重绘）只算一页（P0）。"""
    p0 = _vpage("1", "2", has_more=True, cursor=20)
    p1 = _vpage("3", "4", has_more=False, cursor=0)
    pages = douyin_browser._pages_from_entries(
        [_entry(0, p0), _entry(0, p0), _entry(20, p1)])
    assert [p["aweme_list"][0]["aweme_id"] for p in pages] == ["1", "3"]


def test_pages_from_entries_ignores_unlinked_response():
    """孤立响应（请求游标不在链上）不能插进页序。"""
    p0 = _vpage("1", "2", has_more=False, cursor=0)
    stray = _vpage("9", "9", has_more=True, cursor=999)
    pages = douyin_browser._pages_from_entries([_entry(0, p0), _entry(999, stray)])
    assert len(pages) == 1


def test_pages_from_entries_fallback_when_cursor_stalls():
    """响应给不出可推进的 cursor 时按到达顺序兜底，功能不至于整体失效。"""
    p0 = _vpage("1", "2", has_more=True, cursor=0)      # cursor 指回自己 = 不推进
    p1 = _vpage("3", "4", has_more=False, cursor=0)
    pages = douyin_browser._pages_from_entries([_entry(0, p0), _entry(20, p1)])
    assert [p["aweme_list"][0]["aweme_id"] for p in pages] == ["1", "3"]


def test_pages_from_entries_waits_for_cursor_page_not_out_of_order():
    """cursor 只是"还没到"时不要拿乱序响应占位（P0 关键回归）。"""
    p0 = _vpage("1", "2", has_more=True, cursor=20)
    stray = _vpage("9", "9", has_more=True, cursor=999)
    pages = douyin_browser._pages_from_entries([_entry(999, stray), _entry(0, p0)])
    assert [p["aweme_list"][0]["aweme_id"] for p in pages] == ["1"]


def test_request_cursor_parsing():
    base = "https://www.douyin.com/aweme/v1/web/collects/video/list/"
    assert douyin_browser._request_cursor(base + "?cursor=20&count=20") == "20"
    assert douyin_browser._request_cursor(base + "?max_cursor=40") == "40"
    assert douyin_browser._request_cursor(base) == "0"        # 首屏不带参数
    assert douyin_browser._request_cursor("") == "0"


def test_request_collects_id_parsing():
    """从请求 URL 取收藏夹 id：兼容 collects_id / collect_id，缺失或为空返回 None。"""
    base = "https://www.douyin.com/aweme/v1/web/collects/video/list/"
    assert douyin_browser._request_collects_id(
        base + "?collects_id=7721585191382374186&cursor=0") == "7721585191382374186"
    assert douyin_browser._request_collects_id(base + "?collect_id=701") == "701"
    assert douyin_browser._request_collects_id(base + "?cursor=20") is None
    assert douyin_browser._request_collects_id(base + "?collects_id=") is None
    assert douyin_browser._request_collects_id("") is None


def test_folder_title_for_lookup():
    """按 collects_id 从 collects/list 响应里找收藏夹标题。"""
    payload = {"status_code": 0, "collects_list": [
        {"collects_id": "701", "collects_name": "生活"},
        {"collects_id": "702", "collects_name": "科技"},
    ]}
    assert douyin_browser._folder_title_for(payload, "702") == "科技"
    assert douyin_browser._folder_title_for(payload, 702) == "科技"
    assert douyin_browser._folder_title_for(payload, "999") is None
    assert douyin_browser._folder_title_for(None, "702") is None
    assert douyin_browser._folder_title_for({"collects_list": None}, "702") is None


@pytest.mark.asyncio
async def test_fetch_collect_videos_legacy_timestamp_cursor(monkeypatch):
    """认不出的游标（旧 max_cursor 时间戳）返回空页，绝不回退首屏（P2）。"""
    monkeypatch.setattr(douyin_browser, "playwright_available", lambda: True)
    called = {}

    async def fake_pages(url, need_index, **kw):
        called["hit"] = True
        return [_vpage("1", has_more=False)]

    monkeypatch.setattr(douyin_browser, "_open_collect_videos_pages", fake_pages)
    r = await douyin_browser.fetch_collect_videos("999", cursor=1699999999999)
    assert r == {"items": [], "has_more": False, "cursor": 0}
    assert "hit" not in called        # 根本不该打开浏览器


# ---------------- 浏览器上下文选择（有 Cookie 时用干净上下文） ----------------
class _LaunchProbeBrowser:
    def __init__(self, ctx):
        self.ctx = ctx
        self.new_context_kw = None
        self.closed = False

    async def new_context(self, **kw):
        self.new_context_kw = kw
        return self.ctx

    async def close(self):
        self.closed = True


class _LaunchProbeChromium:
    def __init__(self, ctx):
        self.ctx = ctx
        self.launch_calls: list[dict] = []
        self.persistent_calls: list[tuple] = []
        self.browsers: list[_LaunchProbeBrowser] = []

    async def launch(self, **kw):
        self.launch_calls.append(kw)
        browser = _LaunchProbeBrowser(self.ctx)
        self.browsers.append(browser)
        return browser

    async def launch_persistent_context(self, path, **kw):
        self.persistent_calls.append((path, kw))
        return self.ctx


class _LaunchProbe:
    def __init__(self, ctx):
        self.chromium = _LaunchProbeChromium(ctx)


@pytest.mark.asyncio
async def test_launch_browser_context_cookies_use_fresh_context(tmp_path):
    """有 Cookie 时即使传了 profile_dir，也要用干净上下文（持久 profile 易进验证码页）。"""
    ctx = object()
    probe = _LaunchProbe(ctx)
    profile = tmp_path / "profile"
    browser, got_ctx = await douyin_browser._launch_browser_context(
        probe, {"headless": True}, {"locale": "zh-CN"},
        profile_dir=str(profile), cookies={"sessionid": "abc"})
    assert probe.chromium.launch_calls == [{"headless": True}]
    assert probe.chromium.persistent_calls == []
    assert probe.chromium.browsers == [browser]
    assert browser.new_context_kw == {"locale": "zh-CN"}
    assert got_ctx is ctx
    assert not profile.exists()


@pytest.mark.asyncio
async def test_launch_browser_context_profile_without_cookies(tmp_path):
    """没有 Cookie 时才回退到持久 profile。"""
    ctx = object()
    probe = _LaunchProbe(ctx)
    profile = tmp_path / "profile"
    browser, got_ctx = await douyin_browser._launch_browser_context(
        probe, {"headless": True}, {"locale": "zh-CN"},
        profile_dir=str(profile), cookies=None)
    assert probe.chromium.launch_calls == []
    assert browser is None
    assert got_ctx is ctx
    assert profile.is_dir()
    assert probe.chromium.persistent_calls == [
        (str(profile), {"headless": True, "locale": "zh-CN"})]


@pytest.mark.asyncio
async def test_launch_browser_context_fresh_without_profile_or_cookies():
    """既无 Cookie 也无 profile 时用全新的 launch + new_context。"""
    ctx = object()
    probe = _LaunchProbe(ctx)
    browser, got_ctx = await douyin_browser._launch_browser_context(
        probe, {"headless": True}, {"locale": "zh-CN"})
    assert len(probe.chromium.launch_calls) == 1
    assert probe.chromium.persistent_calls == []
    assert probe.chromium.browsers == [browser]
    assert browser.new_context_kw == {"locale": "zh-CN"}
    assert got_ctx is ctx


# ---------------- 回放式集成测试（假 Playwright，不启动真实浏览器） ----------------
class _FakeResp:
    """模拟 Playwright Response：url/request.url/headers/text()。"""

    def __init__(self, url, payload):
        self.url = url
        self.request = types.SimpleNamespace(url=url)
        self.headers = {"content-type": "application/json; charset=utf-8"}
        self._payload = payload

    async def text(self):
        return json.dumps(self._payload, ensure_ascii=False)


class _FakeMouse:
    def __init__(self):
        self.wheel_calls = 0

    async def wheel(self, x, y):
        self.wheel_calls += 1


class _FakePage:
    """按「阶段批次」回放响应：goto/reload 发第 0 批，每次滚动发下一批。"""

    def __init__(self, batches, *, fail_scroll=False, click_error=False):
        self.batches = list(batches)
        self.fail_scroll = fail_scroll
        self.click_error = click_error
        self.handlers: list = []
        self.scrolls = 0
        self.clicked_texts: list[str] = []
        self.mouse = _FakeMouse()

    def on(self, event, handler):
        assert event == "response"
        self.handlers.append(handler)

    async def goto(self, url, **kw):
        await self._emit(0)

    async def reload(self, **kw):
        await self._emit(0)

    async def evaluate(self, script, arg=None):
        if arg is not None:
            # 页面内点击收藏夹标题：记录点击文本，不滚动、不触发新批次
            if self.click_error:
                raise RuntimeError("点击失败")
            self.clicked_texts.append(arg)
            return True
        if self.fail_scroll:
            raise RuntimeError("滚动失败")
        self.scrolls += 1
        await self._emit(self.scrolls)

    async def _emit(self, idx):
        if idx >= len(self.batches):
            return
        for url, payload in self.batches[idx]:
            for handler in list(self.handlers):
                await handler(_FakeResp(url, payload))


class _FakeContext:
    def __init__(self, page, *, fail_new_page=False, close_error=False):
        self.pages: list = []
        self.page = page
        self.fail_new_page = fail_new_page
        self.close_error = close_error
        self.closed = False

    async def new_page(self):
        if self.fail_new_page:
            raise RuntimeError("new_page 失败")
        return self.page

    async def add_cookies(self, cookies):
        pass

    async def close(self):
        self.closed = True
        if self.close_error:
            raise RuntimeError("close 失败")


class _FakeBrowser:
    def __init__(self, ctx):
        self.ctx = ctx
        self.closed = False
        self.new_context_calls: list[dict] = []

    async def new_context(self, **kw):
        self.new_context_calls.append(kw)
        return self.ctx

    async def close(self):
        self.closed = True


def _install_fake_playwright(monkeypatch, *, batches, fail_new_page=False,
                             close_error=False, fail_scroll=False, click_error=False):
    """把 playwright.async_api 换成可回放的假实现，用于无浏览器集成测试。"""
    page = _FakePage(batches, fail_scroll=fail_scroll, click_error=click_error)
    ctx = _FakeContext(page, fail_new_page=fail_new_page, close_error=close_error)
    browser = _FakeBrowser(ctx)
    launches: list[dict] = []
    persistents: list[tuple] = []

    class _Chromium:
        async def launch(self, **kw):
            launches.append(kw)
            return browser

        async def launch_persistent_context(self, path, **kw):
            persistents.append((path, kw))
            return ctx

    class _PW:
        chromium = _Chromium()

    class _CM:
        async def __aenter__(self):
            return _PW()

        async def __aexit__(self, *exc):
            return False

    mod = types.ModuleType("playwright.async_api")
    mod.async_playwright = lambda: _CM()
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.async_api", mod)
    monkeypatch.setattr(douyin_browser, "playwright_available", lambda: True)
    monkeypatch.setattr(douyin_browser, "ensure_playwright_temp", lambda: None)
    return types.SimpleNamespace(page=page, ctx=ctx, browser=browser,
                                 launches=launches, persistents=persistents)


_API = "https://www.douyin.com/aweme/v1/web/collects/video/list/"
_COLLECTS_LIST_URL = "https://www.douyin.com/aweme/v1/web/collects/list/?count=20"


def _folders_payload(*folders):
    return {
        "status_code": 0,
        "collects_list": [
            {"collects_id": cid, "collects_name": name, "total_number": 2}
            for cid, name in folders
        ],
    }


@pytest.mark.asyncio
async def test_fetch_collect_folders_with_cookies_avoids_persistent_profile(
        monkeypatch, tmp_path):
    """收藏夹列表：有 Cookie 时走干净上下文，不启动持久 profile。"""
    folders = _folders_payload(("222", "科技"))
    fake = _install_fake_playwright(
        monkeypatch, batches=[[(_COLLECTS_LIST_URL, folders)]])
    r = await douyin_browser.fetch_collect_folders(
        profile_dir=str(tmp_path / "profile"),
        cookies={"sessionid": "abc"}, timeout_ms=300)
    assert [f["id"] for f in r["folders"]] == ["222"]
    assert len(fake.launches) == 1
    assert fake.persistents == []
    assert fake.browser.new_context_calls == [{
        "user_agent": douyin_browser.UA,
        "viewport": {"width": 1280, "height": 900}, "locale": "zh-CN",
    }]


@pytest.mark.asyncio
async def test_fetch_collect_videos_with_cookies_avoids_persistent_profile(
        monkeypatch, tmp_path):
    """收藏夹视频：有 Cookie 时走干净上下文，且仍点击目标收藏夹标题。"""
    folders = _folders_payload(("222", "科技"))
    p0 = _vpage("201", "202", has_more=False, cursor=0)
    fake = _install_fake_playwright(monkeypatch, batches=[
        [(_COLLECTS_LIST_URL, folders),
         (_API + "?collects_id=222&cursor=0", p0)],
    ])
    r = await douyin_browser.fetch_collect_videos(
        "222", cursor=0, profile_dir=str(tmp_path / "profile"),
        cookies={"sessionid": "abc"}, timeout_ms=300)
    assert [it["aweme_id"] for it in r["items"]] == ["201", "202"]
    assert len(fake.launches) == 1
    assert fake.persistents == []
    assert fake.page.clicked_texts == ["科技"]


@pytest.mark.asyncio
async def test_resolve_with_cookies_avoids_persistent_profile(monkeypatch, tmp_path):
    """单视频解析：有 Cookie 时走干净上下文，不启动持久 profile。"""
    detail = {"aweme_id": "7", "desc": "标题", "author": {"nickname": "A"},
              "duration": 1000, "padding": "x" * 400,
              "video": {"play_addr": {"url_list": ["http://v.mp4"]}}}
    fake = _install_fake_playwright(monkeypatch, batches=[
        [("https://www.douyin.com/aweme/v1/web/aweme/detail/?aweme_id=7",
          {"aweme_detail": detail})],
    ])
    r = await douyin_browser.resolve(
        "https://www.douyin.com/video/7",
        profile_dir=str(tmp_path / "profile"),
        cookies={"sessionid": "abc"}, timeout_ms=300)
    assert r["id"] == "7" and r["title"] == "标题"
    assert len(fake.launches) == 1
    assert fake.persistents == []


@pytest.mark.asyncio
async def test_replay_filters_target_folder_and_clicks_title(monkeypatch):
    """多收藏夹预取并存时只取目标收藏夹的响应，并点击目标收藏夹标题。"""
    folders = _folders_payload(("111", "生活"), ("222", "科技"))
    other_p0 = _vpage("9001", "9002", has_more=True, cursor=10)
    target_p0 = _vpage("201", "202", has_more=True, cursor=10)
    target_p1 = _vpage("203", has_more=False, cursor=0)
    fake = _install_fake_playwright(monkeypatch, batches=[
        [(_COLLECTS_LIST_URL, folders),
         (_API + "?collects_id=111&cursor=0", other_p0),       # 其它收藏夹先到
         (_API + "?collects_id=222&cursor=0", target_p0)],     # 目标收藏夹后到
        [(_API + "?collects_id=222&cursor=10", target_p1)],    # 点击后翻出的下一页
    ])
    r = await douyin_browser.fetch_collect_videos("222", cursor=0, timeout_ms=600)
    assert [it["aweme_id"] for it in r["items"]] == ["201", "202"]
    assert r["cursor"] == 1 and r["has_more"] is True
    assert fake.page.clicked_texts == ["科技"]
    assert fake.ctx.closed is True and fake.browser.closed is True


@pytest.mark.asyncio
async def test_open_collect_videos_pages_uses_kwarg_and_url_fallback(monkeypatch):
    """collects_id 可显式传入；直接调用方不传时从 page_url 的 query 兜底。"""
    folders = _folders_payload(("111", "生活"), ("222", "科技"))
    other_p0 = _vpage("9001", has_more=True, cursor=10)
    target_p0 = _vpage("201", has_more=False, cursor=0)
    batches = [
        [(_COLLECTS_LIST_URL, folders),
         (_API + "?collects_id=111&cursor=0", other_p0),
         (_API + "?collects_id=222&cursor=0", target_p0)],
    ]
    fake = _install_fake_playwright(monkeypatch, batches=batches)
    pages = await douyin_browser._open_collect_videos_pages(
        "https://www.douyin.com/user/self?showTab=favorite_collection&showSubTab=favorite_folder",
        0, browser_path=None, profile_dir=None, cookies=None, timeout_ms=300,
        collects_id="222")
    assert [p["aweme_list"][0]["aweme_id"] for p in pages] == ["201"]
    assert fake.page.clicked_texts == ["科技"]

    fake2 = _install_fake_playwright(monkeypatch, batches=batches)
    pages2 = await douyin_browser._open_collect_videos_pages(
        "https://www.douyin.com/user/self?showTab=favorite_collection&collects_id=222", 0,
        browser_path=None, profile_dir=None, cookies=None, timeout_ms=300)
    assert [p["aweme_list"][0]["aweme_id"] for p in pages2] == ["201"]
    assert fake2.page.clicked_texts == ["科技"]


@pytest.mark.asyncio
async def test_open_collect_videos_pages_accepts_legacy_urls_without_collects_id(monkeypatch):
    """历史/回放夹具的请求 URL 不带 collects_id 时仍然接收。"""
    p0 = _vpage("1", "2", has_more=True, cursor=10)
    p1 = _vpage("3", has_more=False, cursor=0)
    fake = _install_fake_playwright(monkeypatch, batches=[
        [(_API + "?cursor=0", p0)],
        [(_API + "?cursor=10", p1)],
    ])
    pages = await douyin_browser._open_collect_videos_pages(
        "https://www.douyin.com/user/self?showTab=favorite_collection&collects_id=222", 0,
        browser_path=None, profile_dir=None, cookies=None, timeout_ms=300)
    assert [p["aweme_list"][0]["aweme_id"] for p in pages] == ["1", "3"]
    assert fake.ctx.closed is True and fake.browser.closed is True


@pytest.mark.asyncio
async def test_replay_click_error_is_swallowed(monkeypatch):
    """点击收藏夹失败不能中断读取（已预取的首屏仍可返回）。"""
    folders = _folders_payload(("222", "科技"))
    p0 = _vpage("201", "202", has_more=False, cursor=0)
    fake = _install_fake_playwright(
        monkeypatch, click_error=True,
        batches=[[(_COLLECTS_LIST_URL, folders),
                  (_API + "?collects_id=222&cursor=0", p0)]])
    pages = await douyin_browser._open_collect_videos_pages(
        "https://www.douyin.com/user/self?showTab=favorite_collection&collects_id=222", 0,
        browser_path=None, profile_dir=None, cookies=None, timeout_ms=300)
    assert [p["aweme_list"][0]["aweme_id"] for p in pages] == ["201"]
    assert fake.page.clicked_texts == []


@pytest.mark.asyncio
async def test_replay_out_of_order_and_duplicate_responses(monkeypatch):
    """响应乱序 + 重复返回时，页序仍正确，且浏览器资源被释放（P0/P1）。"""
    p0 = _vpage("1", "2", has_more=True, cursor=20)
    p1 = _vpage("3", "4", has_more=False, cursor=0)
    fake = _install_fake_playwright(monkeypatch, batches=[
        [],                                                      # goto：首屏没触发
        [(_API + "?cursor=20&count=20", p1)],                    # 先到的是"第 2 页"
        [(_API + "?cursor=0&count=20", p0),                      # 首屏姗姗来迟
         (_API + "?cursor=0&count=20", p0)],                     # 而且还重复了一次
    ])
    pages = await douyin_browser._open_collect_videos_pages(
        "https://www.douyin.com/user/self?showTab=collect&collects_id=1", 0,
        browser_path=None, profile_dir=None, cookies=None, timeout_ms=300)
    assert [p["aweme_list"][0]["aweme_id"] for p in pages] == ["1", "3"]
    assert fake.page.scrolls >= 2
    assert fake.ctx.closed is True and fake.browser.closed is True


@pytest.mark.asyncio
async def test_replay_releases_resources_on_unexpected_error(monkeypatch):
    """页面处理阶段抛非预期异常时也要关浏览器，并收敛成 internal（P1）。"""
    fake = _install_fake_playwright(monkeypatch, batches=[], fail_new_page=True)
    with pytest.raises(douyin_browser.DouyinResolveError) as ei:
        await douyin_browser._open_collect_videos_pages(
            "https://www.douyin.com/user/self?showTab=collect&collects_id=1", 0,
            browser_path=None, profile_dir=None, cookies=None, timeout_ms=300)
    assert ei.value.kind == "internal"
    assert fake.ctx.closed is True and fake.browser.closed is True


@pytest.mark.asyncio
async def test_replay_scroll_failure_still_releases(monkeypatch):
    """滚动异常（被吞掉）后仍正常收口并释放资源。"""
    fake = _install_fake_playwright(monkeypatch, batches=[], fail_scroll=True)
    pages = await douyin_browser._open_collect_videos_pages(
        "https://www.douyin.com/user/self?showTab=collect&collects_id=1", 0,
        browser_path=None, profile_dir=None, cookies=None, timeout_ms=300)
    assert pages == []
    assert fake.ctx.closed is True and fake.browser.closed is True


@pytest.mark.asyncio
async def test_replay_close_error_is_swallowed(monkeypatch):
    """关闭资源本身报错不能影响结果（P1：分别捕获并吞掉关闭异常）。"""
    p0 = _vpage("1", "2", has_more=False, cursor=0)
    fake = _install_fake_playwright(
        monkeypatch, batches=[[(_API + "?cursor=0", p0)]], close_error=True)
    pages = await douyin_browser._open_collect_videos_pages(
        "https://www.douyin.com/user/self?showTab=collect&collects_id=1", 0,
        browser_path=None, profile_dir=None, cookies=None, timeout_ms=300)
    assert [p["aweme_list"][0]["aweme_id"] for p in pages] == ["1"]
    assert fake.ctx.closed is True and fake.browser.closed is True


# ---------------- 适配器层 ----------------
class _FakeCookieProvider:
    def __init__(self, cookies):
        self._cookies = cookies

    def get(self, platform):
        return dict(self._cookies) if self._cookies else None


def _adapter(cookies=None, use_browser=True, profile_dir=""):
    return DouyinAdapter(cookie_provider=_FakeCookieProvider(cookies),
                         use_browser=use_browser, profile_dir=profile_dir)


@pytest.mark.asyncio
async def test_fetch_fav_folders_ok(monkeypatch):
    monkeypatch.setattr(douyin_browser, "playwright_available", lambda: True)

    async def fake_folders(**kw):
        return {"user": "抖音用户", "folders": [{"id": "1", "title": "默认", "count": 5}]}

    monkeypatch.setattr(douyin_browser, "fetch_collect_folders", fake_folders)
    a = _adapter({"ttwid": "x", "sessionid": "y"})
    r = await a.fetch_fav_folders()
    assert r["user"] == "抖音用户"
    assert r["folders"][0]["count"] == 5


@pytest.mark.asyncio
async def test_fetch_fav_folders_need_login(monkeypatch):
    monkeypatch.setattr(douyin_browser, "playwright_available", lambda: True)

    async def fake_folders(**kw):
        raise douyin_browser.DouyinResolveError("need_login", "未登录")

    monkeypatch.setattr(douyin_browser, "fetch_collect_folders", fake_folders)
    a = _adapter({"ttwid": "x"})
    with pytest.raises(AcquireError) as ei:
        await a.fetch_fav_folders()
    assert ei.value.code == ErrorCode.NEED_LOGIN


@pytest.mark.asyncio
async def test_fetch_fav_items_ok(monkeypatch):
    monkeypatch.setattr(douyin_browser, "playwright_available", lambda: True)
    seen = {}

    async def fake_videos(collects_id, *, cursor=0, count=20, **kw):
        seen["cid"] = collects_id
        seen["cursor"] = cursor
        return {"items": [{"aweme_id": "1", "title": "t", "duration_ms": 1000}],
                "has_more": True, "cursor": 20}

    monkeypatch.setattr(douyin_browser, "fetch_collect_videos", fake_videos)
    a = _adapter({"ttwid": "x"})
    r = await a.fetch_fav_items("999", cursor=0)
    assert seen["cid"] == "999"
    assert r["has_more"] is True and r["cursor"] == 20
    assert r["items"][0]["aweme_id"] == "1"


@pytest.mark.asyncio
async def test_fetch_fav_items_blocked(monkeypatch):
    monkeypatch.setattr(douyin_browser, "playwright_available", lambda: True)

    async def fake_videos(*a, **kw):
        raise douyin_browser.DouyinResolveError("blocked", "风控")

    monkeypatch.setattr(douyin_browser, "fetch_collect_videos", fake_videos)
    a = _adapter({"ttwid": "x"})
    with pytest.raises(AcquireError) as ei:
        await a.fetch_fav_items("1")
    assert ei.value.code == ErrorCode.BLOCKED


@pytest.mark.asyncio
async def test_browser_disabled_requires_browser(monkeypatch):
    monkeypatch.setattr(douyin_browser, "playwright_available", lambda: False)
    a = _adapter({"ttwid": "x"}, use_browser=False)
    with pytest.raises(AcquireError) as ei:
        await a.fetch_fav_folders()
    assert ei.value.code == ErrorCode.INTERNAL


# ---------------- 接口层 ----------------
@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("VIDLEARN_DATA_ROOT", str(tmp_path))
    import importlib
    import apps.main as main_mod
    importlib.reload(main_mod)
    from fastapi.testclient import TestClient
    with TestClient(main_mod.app) as c:
        yield c


def test_douyin_fav_folders_endpoint(client, monkeypatch):
    import apps.api_s2 as s2

    async def fake(self):
        return {"user": "u", "folders": [{"id": "1", "title": "默认", "count": 3}]}

    monkeypatch.setattr(s2.DouyinAdapter, "fetch_fav_folders", fake)
    r = client.get("/api/douyin/fav/folders")
    body = r.json()
    assert r.status_code == 200 and body["ok"] is True
    assert body["folders"][0]["title"] == "默认"


def test_douyin_fav_items_endpoint_error_passthrough(client, monkeypatch):
    import apps.api_s2 as s2

    async def fake(self, collects_id, **kw):
        raise AcquireError(ErrorCode.NEED_LOGIN, "未登录抖音，无法读取收藏夹")

    monkeypatch.setattr(s2.DouyinAdapter, "fetch_fav_items", fake)
    r = client.get("/api/douyin/fav/items?collects_id=1")
    body = r.json()
    assert body["ok"] is False
    assert body["error"]["code"] == "need_login"


def test_douyin_fav_items_endpoint_pagination_contract(client, monkeypatch):
    """接口契约不变：cursor/count 原样透传，返回 {ok, collects_id, cursor, has_more, items}。"""
    import apps.api_s2 as s2
    seen = {}

    async def fake(self, collects_id, *, cursor=0, count=20):
        seen.update(collects_id=collects_id, cursor=cursor, count=count)
        return {"collects_id": collects_id, "cursor": cursor + 1, "has_more": True,
                "items": [{"aweme_id": "1", "title": "t"}]}

    monkeypatch.setattr(s2.DouyinAdapter, "fetch_fav_items", fake)
    r = client.get("/api/douyin/fav/items?collects_id=701&cursor=2&count=10")
    body = r.json()
    assert r.status_code == 200
    assert body["ok"] is True
    assert set(body) >= {"ok", "collects_id", "cursor", "has_more", "items"}
    assert body["collects_id"] == "701" and body["cursor"] == 3
    assert seen == {"collects_id": "701", "cursor": 2, "count": 10}
    assert body["items"][0]["aweme_id"] == "1"


def test_douyin_fav_items_endpoint_blocked_passthrough(client, monkeypatch):
    """错误码 blocked 原样透传（不做二次包装）。"""
    import apps.api_s2 as s2

    async def fake(self, collects_id, **kw):
        raise AcquireError(ErrorCode.BLOCKED, "触发风控")

    monkeypatch.setattr(s2.DouyinAdapter, "fetch_fav_items", fake)
    body = client.get("/api/douyin/fav/items?collects_id=1&cursor=1").json()
    assert body["ok"] is False and body["error"]["code"] == "blocked"
