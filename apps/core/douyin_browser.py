"""抖音 Playwright 解析通道（免 Cookie 优先）。

思路：用真实浏览器打开抖音分享页/视频页，让页面自己完成签名与风控，
再拦截它的 `aweme/v1/web/aweme/detail` 接口 JSON，取出标题/作者/时长/封面/播放地址，
最后由本模块直接下载媒体。相比 yt-dlp 的 Douyin extractor（当前普遍卡在
"Fresh cookies needed"），这条通道更稳，且多数视频**无需手动准备 Cookie**。

依赖：playwright（可选）。浏览器优先用本机 Chrome，其次用 playwright 自带 chromium。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlparse

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36")

# Playwright 临时目录探测结果缓存（进程内只探一次）
_TEMP_STATE: dict = {}


def playwright_available() -> bool:
    try:
        import playwright  # noqa: F401
        return True
    except Exception:
        return False


def _temp_writable(path: str, timeout: float = 1.5) -> bool:
    """探测目录是否可写。

    受限环境（如服务跑在沙箱里）下，写 %TEMP% 是被**无限挂起**而不是报错，
    而 os.access 仍返回 True —— 所以必须用线程 + 超时来试写。
    """
    import tempfile
    import threading

    state: dict = {}

    def _w() -> None:
        try:
            with tempfile.NamedTemporaryFile(dir=path, prefix="probe_"):
                state["ok"] = True
        except Exception:
            state["ok"] = False

    t = threading.Thread(target=_w, daemon=True)
    t.start()
    t.join(timeout)
    return bool(state.get("ok"))


def ensure_playwright_temp() -> str | None:
    """确保 Playwright 有可写的临时目录。

    Playwright 会在 mkdtemp('...playwright-artifacts-XXXXXX') 建目录，
    %TEMP% 不可写时直接失败（受限环境里表现为挂起）。这里把 TEMP/TMP
    改指向项目内 .tmp/pwtmp（driver 继承环境变量），保证浏览器通道可用。
    """
    if "dir" in _TEMP_STATE:
        return _TEMP_STATE["dir"]
    for key in ("TEMP", "TMP"):
        d = os.environ.get(key)
        if d and os.path.isdir(d) and _temp_writable(d):
            _TEMP_STATE["dir"] = None
            return None
    root = Path(__file__).resolve().parents[2] / ".tmp" / "pwtmp"
    try:
        root.mkdir(parents=True, exist_ok=True)
        os.environ["TEMP"] = str(root)
        os.environ["TMP"] = str(root)
        _TEMP_STATE["dir"] = str(root)
        return str(root)
    except OSError:
        _TEMP_STATE["dir"] = None
        return None


def find_chrome() -> str | None:
    """自动探测本机 Chrome/Edge 可执行文件。

    优先 Chrome，其次 Edge；每个品牌都先把所有安装位置扫完再换品牌。
    （用户级安装的 Chrome 在 LOCALAPPDATA 下，不能因为 Program Files 里有 Edge 就提前返回。）
    """
    if os.environ.get("VIDLEARN_DOUYIN_BROWSER"):
        p = os.environ["VIDLEARN_DOUYIN_BROWSER"]
        return p if Path(p).exists() else None

    chrome: list[Path] = []
    edge: list[Path] = []
    if sys.platform == "win32":
        for base in (os.environ.get("ProgramFiles", r"C:\Program Files"),
                     os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                     os.environ.get("LOCALAPPDATA", "")):
            if not base:
                continue
            chrome.append(Path(base) / "Google/Chrome/Application/chrome.exe")
            edge.append(Path(base) / "Microsoft/Edge/Application/msedge.exe")
    elif sys.platform == "darwin":
        chrome.append(Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
        edge.append(Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"))
        chrome.append(Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    else:
        chrome += [Path("/usr/bin/google-chrome"), Path("/usr/bin/google-chrome-stable"),
                   Path("/usr/bin/chromium"), Path("/usr/bin/chromium-browser")]
        edge.append(Path("/usr/bin/microsoft-edge"))

    for c in chrome + edge:
        if c.exists():
            return str(c)
    return None


class DouyinResolveError(Exception):
    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind          # need_login / blocked / not_found / internal
        self.message = message


def _pick_play_urls(video: dict) -> list[str]:
    """从 video 节点里收集播放地址（优先无水印 H264）。"""
    urls: list[str] = []
    for key in ("play_addr_h264", "play_addr", "download_addr", "play_addr_265"):
        pa = video.get(key) or {}
        for u in (pa.get("url_list") or []):
            if u and u not in urls:
                urls.append(u)
    for br in (video.get("bit_rate") or []):
        pa = br.get("play_addr") or {}
        for u in (pa.get("url_list") or []):
            if u and u not in urls:
                urls.append(u)
    return urls


async def _launch_browser_context(p, launch_options: dict, ctx_options: dict, *,
                                  profile_dir: str | None = None,
                                  cookies: dict[str, str] | None = None):
    """启动浏览器上下文，返回 ``(browser, ctx)``。

    有 Cookie 时优先用干净的临时上下文（经 add_cookies 注入登录态）：
    持久 profile 会带上历史风控指纹，实测容易被抖音导到验证码中间页。
    仅在没有 Cookie 时才回退到持久 profile；持久上下文没有独立 browser，
    返回的 browser 为 None。
    """
    if cookies:
        browser = await p.chromium.launch(**launch_options)
        ctx = await browser.new_context(**ctx_options)
        return browser, ctx
    if profile_dir:
        Path(profile_dir).mkdir(parents=True, exist_ok=True)
        ctx = await p.chromium.launch_persistent_context(
            str(profile_dir), **launch_options, **ctx_options)
        return None, ctx
    browser = await p.chromium.launch(**launch_options)
    ctx = await browser.new_context(**ctx_options)
    return browser, ctx


async def _capture_aweme_detail(url: str, *, browser_path: str | None = None,
                                timeout_ms: int = 30000, profile_dir: str | None = None,
                                cookies: dict[str, str] | None = None) -> dict:
    """打开页面并拦截 `aweme/detail` 响应里的 `aweme_detail` 节点。

    用干净的 headless context 解析（实测最稳）；cookies 非空时注入登录态
    （来自 CredentialProvider，经 CDP 采集）。视频页与文章页共用此通道。
    """
    if not playwright_available():
        raise DouyinResolveError("internal", "未安装 playwright")
    ensure_playwright_temp()
    from playwright.async_api import async_playwright

    captured: dict = {}
    async with async_playwright() as p:
        launch_options = {"headless": True,
                          "args": ["--disable-blink-features=AutomationControlled",
                                   "--disable-dev-shm-usage"]}
        ctx_options = {"user_agent": UA, "viewport": {"width": 1280, "height": 900},
                       "locale": "zh-CN"}
        bp = browser_path or find_chrome()
        if bp:
            launch_options["executable_path"] = bp
        browser = None
        try:
            browser, ctx = await _launch_browser_context(
                p, launch_options, ctx_options,
                profile_dir=profile_dir, cookies=cookies)
        except Exception as e:
            raise DouyinResolveError("internal", f"启动浏览器失败：{str(e)[:120]}")
        # 注入已保存的抖音 Cookie（若有）
        if cookies:
            try:
                await ctx.add_cookies([
                    {"name": k, "value": v, "domain": ".douyin.com", "path": "/"}
                    for k, v in cookies.items() if k and v
                ])
            except Exception:
                pass
        page = await ctx.new_page() if not ctx.pages else ctx.pages[0]

        async def on_resp(resp):
            u = resp.url
            if "aweme/detail" in u or "aweme/v1/web/aweme/detail" in u:
                try:
                    if "json" not in (resp.headers.get("content-type", "") or ""):
                        return
                    txt = await resp.text()
                    if not txt or len(txt) < 300:
                        return
                    data = json.loads(txt)
                    d = data.get("aweme_detail")
                    if d and "detail" not in captured:
                        captured["detail"] = d
                except Exception:
                    pass

        page.on("response", on_resp)
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
        except Exception:
            pass
        # 等待 detail 响应；未拿到则刷新一次再等（抖音首屏偶发不触发接口）
        steps = max(1, timeout_ms // 300)
        for attempt in range(2):
            for _ in range(steps):
                if "detail" in captured:
                    break
                await asyncio.sleep(0.3)
            if "detail" in captured:
                break
            if attempt == 0:
                try:
                    await page.reload(wait_until="domcontentloaded", timeout=timeout_ms)
                except Exception:
                    pass
        try:
            await ctx.close()
            if browser is not None:
                await browser.close()
        except Exception:
            pass

    d = captured.get("detail")
    if not d:
        raise DouyinResolveError("blocked", "未获取到视频信息（可能需要登录/被风控/链接失效）")
    return d


async def resolve(url: str, *, browser_path: str | None = None,
                  timeout_ms: int = 30000, profile_dir: str | None = None,
                  cookies: dict[str, str] | None = None) -> dict:
    """解析抖音视频页，返回 {id,title,author,duration_ms,cover,play_urls}。"""
    d = await _capture_aweme_detail(url, browser_path=browser_path, timeout_ms=timeout_ms,
                                    profile_dir=profile_dir, cookies=cookies)
    v = d.get("video") or {}
    play_urls = _pick_play_urls(v)
    if not play_urls:
        raise DouyinResolveError("blocked", "未解析到播放地址（可能需要登录）")
    cover = (((v.get("cover") or {}).get("url_list")) or [None])[0]
    return {
        "id": str(d.get("aweme_id") or d.get("id") or ""),
        "title": (d.get("desc") or "抖音视频").strip() or "抖音视频",
        "author": ((d.get("author") or {}).get("nickname")),
        "duration_ms": int(d.get("duration") or 0),
        "cover": cover,
        "play_urls": play_urls,
    }


def _parse_article(d: dict) -> dict:
    """把 aweme_detail 解析成抖音文章（图文/长文）结构。"""
    ai = d.get("article_info")
    if not isinstance(ai, dict) or not ai.get("article_content"):
        raise DouyinResolveError("not_article", "该链接不是抖音文章（可能是视频或其它类型）")
    try:
        content = json.loads(ai["article_content"])
    except Exception:
        content = {}
    if not isinstance(content, dict):
        content = {}
    markdown = (content.get("markdown") or content.get("long_article_abstract") or "").strip()
    read_time_sec = 0
    try:
        fe = json.loads(ai.get("fe_data") or "{}")
        if isinstance(fe, dict):
            read_time_sec = int(fe.get("read_time_second") or 0)
    except Exception:
        pass
    v = d.get("video") or {}
    cover = None
    if isinstance(v.get("cover"), dict):
        cover = (v["cover"].get("url_list") or [None])[0]
    return {
        "id": str(d.get("aweme_id") or ai.get("article_id") or ""),
        "title": (ai.get("article_title") or d.get("desc") or "抖音文章").strip() or "抖音文章",
        "author": ((d.get("author") or {}).get("nickname")),
        "markdown": markdown,
        "read_time_sec": read_time_sec,
        "cover": cover or "",
        "media_type": d.get("media_type"),
    }


async def resolve_article(url: str, *, browser_path: str | None = None,
                          timeout_ms: int = 30000, profile_dir: str | None = None,
                          cookies: dict[str, str] | None = None) -> dict:
    """解析抖音文章（图文/长文）页面，返回 {id,title,author,markdown,cover,...}。"""
    d = await _capture_aweme_detail(url, browser_path=browser_path, timeout_ms=timeout_ms,
                                    profile_dir=profile_dir, cookies=cookies)
    return _parse_article(d)


# ---------------- 收藏夹（收藏）读取通道 ----------------
#
# 抖音 web 接口（collects/list、collects/video/list）需要 a_bogus 运行时签名，
# 裸 HTTP 必被 403。这里复用浏览器通道：打开「我的收藏」页面，让真实浏览器
# 完成签名与风控，再拦截页面自己发出的这两个接口 JSON。
COLLECT_PAGE_URL = ("https://www.douyin.com/user/self?showTab=favorite_collection"
                    "&showSubTab=favorite_folder")
_COLLECTS_LIST_API = "collects/list"
_COLLECTS_VIDEO_API = "collects/video/list"
# 页码游标的合理上限：超过它的 cursor 视为认不出的游标（如历史 max_cursor 时间戳），
# 直接返回空页收口，绝不回退到第 0 页重复首屏
_MAX_PAGE_INDEX = 1000


def _first(d: dict, *keys, default=None):
    """按顺序取第一个非空字段（兼容抖音不同版本字段名）。"""
    for k in keys:
        v = d.get(k)
        if v not in (None, "", [], {}):
            return v
    return default


def _parse_collect_folders(payload: dict) -> list[dict]:
    """解析收藏夹（收藏合集/收藏夹）列表响应。"""
    infos = _first(payload or {}, "collects_list", "collects_infos", "collects", "data")
    if isinstance(infos, dict):          # 少数版本包在 data 下
        infos = _first(infos, "collects_list", "collects_infos", "collects", default=[])
    folders: list[dict] = []
    for f in (infos or []):
        if not isinstance(f, dict):
            continue
        cid = _first(f, "collects_id", "collect_id", "id")
        if cid in (None, ""):
            continue
        folders.append({
            "id": str(cid),
            "title": _first(f, "collects_name", "name", "title", default="未命名收藏夹"),
            "count": int(_first(f, "total_number", "count", "video_count", default=0) or 0),
            "cover": _first(f, "cover_url", "cover", default=""),
        })
    return folders


def _folder_title_for(payload: dict | None, collects_id: str | None) -> str | None:
    """按 collects_id 从 collects/list 响应里查收藏夹标题；找不到返回 None。"""
    target = str(collects_id).strip() if collects_id is not None else ""
    if not target or not isinstance(payload, dict):
        return None
    for folder in _parse_collect_folders(payload):
        if folder["id"] == target:
            return folder["title"]
    return None


def _parse_collect_videos(payload: dict) -> dict:
    """解析收藏夹内视频列表响应，返回 {items, has_more, cursor}。

    丢弃已失效（无 aweme_id）或非视频项；避免产生半成品数据。
    """
    awemes = _first(payload or {}, "aweme_list", "awemes", "data", default=[]) or []
    items: list[dict] = []
    for a in awemes:
        if not isinstance(a, dict):
            continue
        aid = _first(a, "aweme_id", "id")
        if aid in (None, ""):
            continue
        video = a.get("video") or {}
        duration_ms = int(_first(a, "duration", default=0) or 0) or int(
            _first(video, "duration", default=0) or 0)
        cover = None
        if isinstance(video.get("cover"), dict):
            cover = (video["cover"].get("url_list") or [None])[0]
        items.append({
            "aweme_id": str(aid),
            "title": (_first(a, "desc", "title", default="") or "").strip() or "抖音视频",
            "author": ((a.get("author") or {}).get("nickname")) or "",
            "duration_ms": duration_ms,
            "cover": cover or "",
            "url": f"https://www.douyin.com/video/{aid}",
        })
    has_more = bool(_first(payload or {}, "has_more", default=False))
    cursor = _first(payload or {}, "cursor", "max_cursor", default=0)
    return {"items": items, "has_more": has_more, "cursor": int(cursor or 0)}


async def fetch_collect_folders(*, browser_path: str | None = None,
                                profile_dir: str | None = None,
                                cookies: dict[str, str] | None = None,
                                timeout_ms: int = 30000) -> dict:
    """打开「我的收藏」页面，拦截 collects/list 响应，返回 {folders, user}。

    需要登录态（profile_dir 或 cookies）；未登录/风控时抛 DouyinResolveError。
    """
    captured: dict = {}
    await _open_collect_page(
        _COLLECTS_LIST_API, COLLECT_PAGE_URL, captured,
        browser_path=browser_path, profile_dir=profile_dir,
        cookies=cookies, timeout_ms=timeout_ms)
    payload = captured.get("folders")
    if payload is None:
        raise DouyinResolveError(
            "need_login", "未读取到收藏夹列表：请先登录抖音，或稍后重试（可能被风控）")
    folders = _parse_collect_folders(payload)
    user = ""
    try:
        user = (((payload or {}).get("user") or {}).get("nickname")) or ""
    except Exception:
        user = ""
    return {"user": user, "folders": folders}


async def fetch_collect_videos(collects_id: str, *, cursor: int = 0, count: int = 20,
                               browser_path: str | None = None,
                               profile_dir: str | None = None,
                               cookies: dict[str, str] | None = None,
                               timeout_ms: int = 30000) -> dict:
    """打开收藏夹页并滚动触发分页，返回**第 cursor 页**，形如 {items, has_more, cursor}。

    为什么不直接请求接口：``collects/video/list`` 需要 a_bogus 运行时签名，裸 HTTP
    既不能指定 cursor 也会被 403。这里复用真实浏览器——打开收藏夹页面，让页面自己
    完成签名，在滚动到底部时由页面触发下一页请求，再拦截对应的 JSON。

    游标语义（对外契约不变，cursor 始终是 int）：
    - ``cursor`` 是**页码**（0 起），不是抖音原始的 max_cursor 时间戳；
      「加载更多」时把上次返回的 cursor 原样回传即可，调用方不必理解它；
    - 返回的 ``cursor`` 指向下一页；目标页不存在（已到末尾/页码越界）时返回
      空 items + has_more=False，绝不重复返回首屏，避免前端重复追加；
    - 认不出的游标（负数、超大值、历史 max_cursor 时间戳、非数字）同样返回
      空页 + has_more=False，**不回退第 0 页**——回退等于把首屏当成"下一页"再追加一遍。

    ``count`` **不生效**：该接口页大小由抖音服务端决定，客户端无法控制，
    这里仅保留参数以兼容既有调用；返回条数以实际截获到的该页为准。

    代价：抖音只暴露「滚动加载」，所以取第 N 页要从首屏滚 N 屏，页数越深越慢
    （前端每次只前进一页，实际点击感知不明显）；另有总时长预算兜底，避免异常
    游标长时间占用浏览器。
    """
    page_index = _cursor_page_index(cursor)
    if page_index is None:
        # 认不出的游标不能"猜"成首屏：给空页收口，让前端停止翻页
        return {"items": [], "has_more": False, "cursor": 0}
    url = f"{COLLECT_PAGE_URL}&collects_id={collects_id}"
    pages = await _open_collect_videos_pages(
        url, page_index,
        browser_path=browser_path, profile_dir=profile_dir,
        cookies=cookies, timeout_ms=timeout_ms, collects_id=collects_id)
    if not pages:
        raise DouyinResolveError(
            "need_login", "未读取到收藏夹内容：请先登录抖音，或稍后重试（可能被风控）")
    if page_index >= len(pages):
        # 目标页没被截获到：要么已经到底，要么页码跳太远。返回空页并收口。
        return {"items": [], "has_more": False, "cursor": page_index}
    result = _parse_collect_videos(pages[page_index])
    items = result.get("items") or []
    next_index = page_index + 1
    # 只有**确认截获到下一页、且下一页确实有内容**时才允许 has_more=True：
    # 页面自报的 has_more 只是服务端提示，不能当作"已截到下一页"的证据，
    # 否则前端会一直拿不到新内容却继续请求。本页无有效条目时同样收口。
    next_items: list[dict] = []
    if next_index < len(pages):
        next_items = _parse_collect_videos(pages[next_index]).get("items") or []
    has_more = bool(items) and bool(next_items)
    result["has_more"] = has_more
    result["cursor"] = next_index
    return result


def _cursor_page_index(cursor) -> int | None:
    """把对外 cursor 归一成页码（0 起）；认不出时返回 None。

    只接受 ``0 <= cursor <= _MAX_PAGE_INDEX`` 的整数（或数字字符串）。负数、
    越界值、历史 max_cursor 时间戳（毫秒量级）、非数字一律视为认不出的游标，
    由调用方返回空页 + has_more=False，绝不回退第 0 页重复首屏。
    """
    if cursor is None or isinstance(cursor, bool):
        return None
    try:
        v = int(cursor)
    except (TypeError, ValueError):
        return None
    if v < 0 or v > _MAX_PAGE_INDEX:
        return None
    return v


def _cursor_key(value) -> str | None:
    """把页游标值归一成字符串键（响应里是 int，请求参数里是字符串）。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        return str(int(value))
    except (TypeError, ValueError):
        s = str(value).strip()
        return s or None


def _request_cursor(url: str) -> str:
    """从响应对应的**请求 URL** 里取本页请求使用的 cursor 键。

    抖音页面拉下一页时，会把上一页响应里的 cursor 原样放进 query
    （``cursor=``，个别版本叫 ``max_cursor=``）；首屏请求可能不带该参数，按 0 处理。
    """
    try:
        q = parse_qs(urlparse(url or "").query)
    except Exception:
        return "0"
    for name in ("cursor", "max_cursor"):
        for raw in (q.get(name) or []):
            k = _cursor_key(raw)
            if k is not None:
                return k
    return "0"


def _request_collects_id(url: str) -> str | None:
    """从请求 URL 的 query 里取收藏夹 id（collects_id，兼容 collect_id）。"""
    try:
        q = parse_qs(urlparse(url or "").query)
    except Exception:
        return None
    for name in ("collects_id", "collect_id"):
        for raw in (q.get(name) or []):
            s = str(raw).strip()
            if s:
                return s
    return None


def _next_cursor(payload: dict) -> str | None:
    """从响应里取「下一页请求要用的 cursor」；页面自报没有更多时返回 None。"""
    if not bool(_first(payload or {}, "has_more", default=False)):
        return None
    return _cursor_key(_first(payload or {}, "cursor", "max_cursor", default=None))


def _item_count(payload: dict) -> int:
    """一页响应里的原始条目数（不做有效性过滤，仅用于重复页取舍）。"""
    awemes = _first(payload or {}, "aweme_list", "awemes", "data", default=[]) or []
    return len(awemes) if isinstance(awemes, list) else 0


def _page_signature(payload: dict) -> tuple:
    """一页响应的指纹：页游标 + has_more + **整页** aweme_id + 响应体哈希。

    旧版只看前 3 条 aweme_id，两页前 3 条相同时会误判为同一页；现在带上全部
    id 与 body 的 sha256，重复返回（重试/重绘）才可能撞上，且无 cursor 的响应
    也有 body 哈希兜底。
    """
    awemes = _first(payload or {}, "aweme_list", "awemes", "data", default=[]) or []
    ids = tuple(str((a or {}).get("aweme_id"))
                for a in awemes if isinstance(a, dict))
    try:
        body = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    except (TypeError, ValueError):
        digest = ""
    return (_cursor_key((payload or {}).get("cursor"))
            or _cursor_key((payload or {}).get("max_cursor")),
            bool((payload or {}).get("has_more")), ids, digest)


def _pages_from_entries(entries: list[dict]) -> list[dict]:
    """把截获到的响应按**页游标链**排成 page_index -> 页响应的列表。

    每个条目形如 ``{"key": 请求本页时用的 cursor, "payload": 响应 JSON}``。
    页序不依赖响应到达顺序：从首屏（key="0"）出发，用响应里的 cursor 逐页串起来。
    这样响应乱序到达、同一页被重试/重绘重复返回都不会打乱页序；同一个 key 的
    多条响应只保留内容更全（条目更多）的那条。

    兜底：抖音部分版本响应里不带可推进的 cursor（字段缺失或与请求 cursor 相同），
    此时若页面自报 has_more 且仍有未串联的响应，按**首次出现顺序**补齐后面的页，
    保证功能不至于完全不可用；已由游标串联的部分仍然优先。
    """
    by_key: dict[str, dict] = {}
    for e in entries:
        key = e.get("key") or "0"
        payload = e.get("payload") or {}
        old = by_key.get(key)
        if old is None or _item_count(payload) > _item_count(old):
            by_key[key] = payload

    chain: list[dict] = []
    used: set[str] = set()
    key: str | None = "0"
    while key is not None and key in by_key and key not in used:
        used.add(key)
        payload = by_key[key]
        chain.append(payload)
        key = _next_cursor(payload)

    # 兜底：只有响应**完全给不出可推进的 cursor**（缺失，或指回已用过的页）时才退化为
    # 按到达顺序补齐；如果 cursor 只是"还没到"，继续等它，绝不能拿乱序响应占位。
    if chain:
        last = chain[-1] or {}
        nxt = _next_cursor(last)
        stalled = bool(_first(last, "has_more", default=False)) and (nxt is None or nxt in used)
        if stalled:
            for e in entries:
                k = e.get("key") or "0"
                if k in used:
                    continue
                used.add(k)
                payload = e.get("payload") or {}
                chain.append(payload)
                if not bool(_first(payload, "has_more", default=False)):
                    break
    return chain


async def _scroll_to_bottom(page) -> None:
    """把收藏夹列表滚到底部，触发页面自己发起下一页请求。

    抖音收藏页可能用 window 滚动，也可能用内部滚动容器（虚拟列表），
    所以两种都试：先滚所有可滚动容器并派发 scroll 事件，再补一次鼠标滚轮
    （部分懒加载只监听 wheel）。失败不影响主流程。
    """
    try:
        await page.evaluate(
            """() => {
                const els = [document.scrollingElement, document.documentElement]
                    .filter(Boolean);
                for (const el of document.querySelectorAll('*')) {
                    if (el.clientHeight > 100 && el.scrollHeight > el.clientHeight + 40) {
                        els.push(el);
                    }
                }
                for (const el of els) {
                    try { el.scrollTop = el.scrollHeight; } catch (e) {}
                }
                window.scrollTo(0, (document.scrollingElement
                    || document.documentElement).scrollHeight);
                window.dispatchEvent(new Event('scroll'));
                document.dispatchEvent(new Event('scroll'));
            }"""
        )
    except Exception:
        pass
    try:
        await page.mouse.wheel(0, 3000)
    except Exception:
        pass


async def _open_collect_videos_pages(page_url: str, need_index: int, *,
                                     browser_path: str | None, profile_dir: str | None,
                                     cookies: dict[str, str] | None,
                                     timeout_ms: int,
                                     collects_id: str | None = None) -> list[dict]:
    """打开收藏夹页并滚动触发 collects/video/list，返回**按页游标排好序**的页列表。

    返回列表第 0 项是首屏；页序由 ``_pages_from_entries`` 按「响应 cursor 链」
    确定，**不依赖响应到达顺序**（乱序、重试重复返回都不会打乱页序）。截获到
    第 ``need_index + 1`` 页（多一页用于判定 has_more）或页面自报到底 / 滚动
    不再产生新响应时停止。未登录/被风控时返回空列表，由调用方转成 need_login。
    """
    if not playwright_available():
        raise DouyinResolveError("internal", "未安装 playwright")
    ensure_playwright_temp()
    from playwright.async_api import async_playwright

    target_id = str(collects_id).strip() if collects_id not in (None, "") else None
    if not target_id:
        target_id = _request_collects_id(page_url)

    entries: list[dict] = []
    seen: set[tuple] = set()
    folders_payload: dict | None = None

    def _capture(req_url: str, data: dict) -> None:
        """记录一次响应：键是「请求本页时用的 cursor」，并用指纹去重。"""
        if target_id:
            req_cid = _request_collects_id(req_url)
            if req_cid is not None and req_cid != target_id:
                return                  # 其它收藏夹的预取/残留响应：不属于目标收藏夹
        key = _request_cursor(req_url)
        sig = (key, _page_signature(data))
        if sig in seen:                 # 同一页被重试/视图重绘重复返回时只记一次
            return
        seen.add(sig)
        entries.append({"key": key, "payload": data})

    async with async_playwright() as p:
        launch_options = {"headless": True,
                          "args": ["--disable-blink-features=AutomationControlled",
                                   "--disable-dev-shm-usage"]}
        ctx_options = {"user_agent": UA, "viewport": {"width": 1280, "height": 900},
                       "locale": "zh-CN"}
        bp = browser_path or find_chrome()
        if bp:
            launch_options["executable_path"] = bp
        browser = None
        ctx = None
        try:
            try:
                browser, ctx = await _launch_browser_context(
                    p, launch_options, ctx_options,
                    profile_dir=profile_dir, cookies=cookies)
            except Exception as e:  # noqa: BLE001
                raise DouyinResolveError("internal", f"启动浏览器失败：{str(e)[:120]}")
            if cookies:
                try:
                    await ctx.add_cookies([
                        {"name": k, "value": v, "domain": ".douyin.com", "path": "/"}
                        for k, v in cookies.items() if k and v
                    ])
                except Exception:
                    pass
            page = await ctx.new_page() if not ctx.pages else ctx.pages[0]

            async def on_resp(resp):
                nonlocal folders_payload
                if _COLLECTS_LIST_API in resp.url and folders_payload is None:
                    try:
                        if "json" not in (resp.headers.get("content-type", "") or ""):
                            return
                        txt = await resp.text()
                        if not txt or len(txt) < 2:
                            return
                        data = json.loads(txt)
                        if isinstance(data, dict):
                            folders_payload = data
                    except Exception:
                        pass
                    return
                if _COLLECTS_VIDEO_API not in resp.url:
                    return
                try:
                    if "json" not in (resp.headers.get("content-type", "") or ""):
                        return
                    txt = await resp.text()
                    if not txt or len(txt) < 20:
                        return
                    data = json.loads(txt)
                    if not isinstance(data, dict):
                        return
                    try:
                        req_url = resp.request.url      # 用它区分「第几页的请求」
                    except Exception:
                        req_url = resp.url
                    _capture(req_url, data)
                except Exception:
                    pass

            page.on("response", on_resp)
            try:
                await page.goto(page_url, wait_until="domcontentloaded", timeout=timeout_ms)
            except Exception:
                pass

            steps = max(1, timeout_ms // 300)

            # 页面 URL 里的 collects_id 不会自动选中收藏夹：等 collects/list 响应
            # 拿到目标收藏夹标题，点击卡片进入详情才会触发 cursor=10/20 的翻页请求
            if target_id:
                for _ in range(steps):
                    if folders_payload is not None:
                        break
                    await asyncio.sleep(0.3)
                title = _folder_title_for(folders_payload, target_id)
                if title:
                    try:
                        await page.evaluate(
                            """async (title) => {
                                for (let i = 0; i < 40; i++) {
                                    const li = [...document.querySelectorAll('li')].find(li => {
                                        const p = li.querySelector('p');
                                        return p && p.textContent.trim() === title;
                                    });
                                    if (li) { const p = li.querySelector('p'); if (p) { p.click(); return true; } }
                                    await new Promise(r => setTimeout(r, 100));
                                }
                                return false;
                            }""",
                            title,
                        )
                    except Exception:
                        pass

            async def _wait_entries(before: int, ticks: int) -> None:
                """等待新响应，最多 ticks 个 0.3s（按响应用量而非页序判断）。"""
                for _ in range(max(1, ticks)):
                    if len(entries) > before:
                        return
                    await asyncio.sleep(0.3)

            # 等首屏；首屏偶发不触发接口，刷新一次再等（与单视频解析通道一致）
            for attempt in range(2):
                await _wait_entries(0, steps)
                if entries:
                    break
                if attempt == 0:
                    try:
                        await page.reload(wait_until="domcontentloaded", timeout=timeout_ms)
                    except Exception:
                        pass

            # 冷启动/慢响应时下一页可能晚于 3s 才到，等待窗口放宽到每 5 步给 1 tick
            wait_ticks = max(3, min(20, steps // 5))
            max_scrolls = max(need_index + 3, 3)
            # 总时长预算：逐屏滚动是 O(页数)，异常大的页码也不能把浏览器一直占着
            scroll_deadline = time.monotonic() + max(20.0, (timeout_ms / 1000.0) * 2)
            for _ in range(max_scrolls):
                if time.monotonic() > scroll_deadline:
                    break                            # 预算耗尽：当作没截到该页
                chain = _pages_from_entries(entries)
                if len(chain) > need_index:
                    if len(chain) > need_index + 1:  # 已多截一页，够判定 has_more 了
                        break
                    if not bool(_first(chain[-1] or {}, "has_more", default=False)):
                        break                        # 本页自报到底，不用再滚
                before = len(entries)
                await _scroll_to_bottom(page)
                await _wait_entries(before, wait_ticks)
                if len(entries) == before:           # 滚动后没有新响应：到底了
                    break
        except DouyinResolveError:
            raise
        except Exception as e:  # noqa: BLE001
            # 预期外的异常也收敛成 internal，避免泄漏到接口层变成 500
            raise DouyinResolveError("internal", f"读取收藏夹内容失败：{str(e)[:120]}")
        finally:
            # 无论正常返回还是异常退出都释放浏览器资源，避免泄漏 Chromium 进程
            if ctx is not None:
                try:
                    await ctx.close()
                except Exception:
                    pass
            if browser is not None:
                try:
                    await browser.close()
                except Exception:
                    pass
    return _pages_from_entries(entries)


async def _open_collect_page(api_keyword: str, page_url: str, captured: dict, *,
                             browser_path: str | None, profile_dir: str | None,
                             cookies: dict[str, str] | None, timeout_ms: int) -> None:
    """打开页面并拦截指定收藏接口（api_keyword）一次响应，写入 captured。"""
    if not playwright_available():
        raise DouyinResolveError("internal", "未安装 playwright")
    ensure_playwright_temp()
    from playwright.async_api import async_playwright

    slot = "folders" if api_keyword == _COLLECTS_LIST_API else "videos"
    async with async_playwright() as p:
        launch_options = {"headless": True,
                          "args": ["--disable-blink-features=AutomationControlled",
                                   "--disable-dev-shm-usage"]}
        ctx_options = {"user_agent": UA, "viewport": {"width": 1280, "height": 900},
                       "locale": "zh-CN"}
        bp = browser_path or find_chrome()
        if bp:
            launch_options["executable_path"] = bp
        browser = None
        ctx = None
        try:
            try:
                browser, ctx = await _launch_browser_context(
                    p, launch_options, ctx_options,
                    profile_dir=profile_dir, cookies=cookies)
            except Exception as e:  # noqa: BLE001
                raise DouyinResolveError("internal", f"启动浏览器失败：{str(e)[:120]}")
            if cookies:
                try:
                    await ctx.add_cookies([
                        {"name": k, "value": v, "domain": ".douyin.com", "path": "/"}
                        for k, v in cookies.items() if k and v
                    ])
                except Exception:
                    pass
            page = await ctx.new_page() if not ctx.pages else ctx.pages[0]

            async def on_resp(resp):
                u = resp.url
                if api_keyword in u and slot not in captured:
                    try:
                        if "json" not in (resp.headers.get("content-type", "") or ""):
                            return
                        txt = await resp.text()
                        if not txt or len(txt) < 20:
                            return
                        data = json.loads(txt)
                        if isinstance(data, dict):
                            captured[slot] = data
                    except Exception:
                        pass

            page.on("response", on_resp)
            try:
                await page.goto(page_url, wait_until="domcontentloaded",
                                timeout=timeout_ms)
            except Exception:
                pass
            # 等待目标接口响应；首屏偶发不触发，再刷新一次
            steps = max(1, timeout_ms // 300)
            for attempt in range(2):
                for _ in range(steps):
                    if slot in captured:
                        break
                    await asyncio.sleep(0.3)
                if slot in captured:
                    break
                if attempt == 0:
                    try:
                        await page.reload(wait_until="domcontentloaded",
                                          timeout=timeout_ms)
                    except Exception:
                        pass
        except DouyinResolveError:
            raise
        except Exception as e:  # noqa: BLE001
            # 预期外的异常也收敛成 internal，避免泄漏到接口层变成 500
            raise DouyinResolveError("internal", f"读取收藏夹页面失败：{str(e)[:120]}")
        finally:
            # 无论正常返回还是异常退出都释放浏览器资源，避免泄漏 Chromium 进程
            if ctx is not None:
                try:
                    await ctx.close()
                except Exception:
                    pass
            if browser is not None:
                try:
                    await browser.close()
                except Exception:
                    pass


def download(play_urls: list[str], out_path: Path, *, timeout: int = 120) -> Path:
    """按候选地址依次尝试，流式下载到 out_path。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    last_err = None
    for u in play_urls:
        try:
            req = urllib.request.Request(u, headers={"User-Agent": UA,
                                                     "Referer": "https://www.douyin.com/"})
            with urllib.request.urlopen(req, timeout=timeout) as r, open(out_path, "wb") as f:
                while True:
                    chunk = r.read(256 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
            if out_path.stat().st_size > 10 * 1024:
                return out_path
        except Exception as e:  # noqa: BLE001
            last_err = e
            try:
                if out_path.exists():
                    out_path.unlink()
            except OSError:
                pass
    raise DouyinResolveError("internal", f"下载播放地址失败：{str(last_err)[:120]}")
