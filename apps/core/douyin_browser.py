"""抖音 Playwright 解析通道（免 Cookie 优先）。

思路：用真实浏览器打开抖音分享页/视频页，让页面自己完成签名与风控，
再拦截它的 `aweme/v1/web/aweme/detail` 接口 JSON，取出标题/作者/时长/封面/播放地址，
最后由本模块直接下载媒体。相比 yt-dlp 的 Douyin extractor（当前普遍卡在
"Fresh cookies needed"），这条通道更稳，且多数视频**无需手动准备 Cookie**。

依赖：playwright（可选）。浏览器优先用本机 Chrome，其次用 playwright 自带 chromium。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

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
            if profile_dir:
                Path(profile_dir).mkdir(parents=True, exist_ok=True)
                ctx = await p.chromium.launch_persistent_context(
                    str(profile_dir), **launch_options, **ctx_options)
            else:
                browser = await p.chromium.launch(**launch_options)
                ctx = await browser.new_context(**ctx_options)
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
COLLECT_PAGE_URL = "https://www.douyin.com/user/self?showTab=collect"
_COLLECTS_LIST_API = "collects/list"
_COLLECTS_VIDEO_API = "collects/video/list"
# 页码游标的合理上限：超过它的 cursor 视为非页码（如历史 max_cursor 时间戳），回退第 0 页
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
    infos = _first(payload or {}, "collects_infos", "collects", "data")
    if isinstance(infos, dict):          # 少数版本包在 data 下
        infos = _first(infos, "collects_infos", "collects", default=[])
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
      空 items + has_more=False，绝不重复返回首屏，避免前端重复追加。

    ``count`` **不生效**：该接口页大小由抖音服务端决定，客户端无法控制，
    这里仅保留参数以兼容既有调用；返回条数以实际截获到的该页为准。

    代价：抖音只暴露「滚动加载」，所以取第 N 页要从首屏滚 N 屏，页数越深越慢
    （前端每次只前进一页，实际点击感知不明显）；另有总时长预算兜底，避免异常
    游标长时间占用浏览器。
    """
    page_index = _cursor_page_index(cursor)
    url = (f"https://www.douyin.com/user/self?showTab=collect"
           f"&collects_id={collects_id}")
    pages = await _open_collect_videos_pages(
        url, page_index,
        browser_path=browser_path, profile_dir=profile_dir,
        cookies=cookies, timeout_ms=timeout_ms)
    if not pages:
        raise DouyinResolveError(
            "need_login", "未读取到收藏夹内容：请先登录抖音，或稍后重试（可能被风控）")
    if page_index >= len(pages):
        # 目标页没被截获到：要么已经到底，要么页码跳太远。返回空页并收口。
        return {"items": [], "has_more": False, "cursor": page_index}
    result = _parse_collect_videos(pages[page_index])
    items = result.get("items") or []
    next_index = page_index + 1
    # 是否还有下一页：已截获到更后面的页肯定有；否则信任本页的 has_more。
    # 本页没有有效条目时直接收口，否则前端会拿不到新数据却继续翻页（原地打转）。
    has_more = bool(items) and (len(pages) > next_index or bool(result.get("has_more")))
    result["has_more"] = has_more
    result["cursor"] = next_index
    return result


def _cursor_page_index(cursor) -> int:
    """把对外 cursor 归一成页码（0 起）。

    兼容两种历史输入：页码游标，以及老版本可能回传的抖音原始 max_cursor
    （毫秒时间戳量级）。超出合理范围的一律回退到第 0 页，避免把时间戳当成
    上千页去滚动。
    """
    try:
        v = int(cursor)
    except (TypeError, ValueError):
        return 0
    if v < 0 or v > _MAX_PAGE_INDEX:
        return 0
    return v


def _page_signature(payload: dict) -> tuple:
    """一页响应的指纹，用于过滤视图重绘造成的重复拦截。"""
    awemes = _first(payload or {}, "aweme_list", "awemes", "data", default=[]) or []
    ids = tuple(str((a or {}).get("aweme_id"))
                for a in awemes[:3] if isinstance(a, dict))
    return (str((payload or {}).get("cursor")),
            bool((payload or {}).get("has_more")), ids)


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
                                     timeout_ms: int) -> list[dict]:
    """打开收藏夹页并滚动触发 collects/video/list，按出现顺序返回各页 JSON。

    返回列表第 0 项是首屏。截获到第 ``need_index`` 页后会再多滚一屏，
    用「是否真的截到下一页」来判定 has_more；页面自报 has_more 为假或滚动
    不再产生新响应时停止。未登录/被风控时返回空列表，由调用方转成 need_login。
    """
    if not playwright_available():
        raise DouyinResolveError("internal", "未安装 playwright")
    ensure_playwright_temp()
    from playwright.async_api import async_playwright

    pages: list[dict] = []
    seen: set[tuple] = set()

    def _append(data: dict) -> None:
        sig = _page_signature(data)
        if sig in seen:                     # 同一页被重复触发（视图重绘）时只记一次
            return
        seen.add(sig)
        pages.append(data)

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
            if profile_dir:
                Path(profile_dir).mkdir(parents=True, exist_ok=True)
                ctx = await p.chromium.launch_persistent_context(
                    str(profile_dir), **launch_options, **ctx_options)
            else:
                browser = await p.chromium.launch(**launch_options)
                ctx = await browser.new_context(**ctx_options)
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
            if _COLLECTS_VIDEO_API not in resp.url:
                return
            try:
                if "json" not in (resp.headers.get("content-type", "") or ""):
                    return
                txt = await resp.text()
                if not txt or len(txt) < 20:
                    return
                data = json.loads(txt)
                if isinstance(data, dict):
                    _append(data)
            except Exception:
                pass

        page.on("response", on_resp)
        try:
            await page.goto(page_url, wait_until="domcontentloaded", timeout=timeout_ms)
        except Exception:
            pass

        steps = max(1, timeout_ms // 300)

        async def _wait_pages(before: int, ticks: int) -> None:
            """等待新页响应，最多 ticks 个 0.3s。"""
            for _ in range(max(1, ticks)):
                if len(pages) > before:
                    return
                await asyncio.sleep(0.3)

        # 等首屏；首屏偶发不触发接口，刷新一次再等（与单视频解析通道一致）
        for attempt in range(2):
            await _wait_pages(0, steps)
            if pages:
                break
            if attempt == 0:
                try:
                    await page.reload(wait_until="domcontentloaded", timeout=timeout_ms)
                except Exception:
                    pass

        wait_ticks = max(3, min(10, steps // 10))
        max_scrolls = max(need_index + 3, 3)
        # 总时长预算：逐屏滚动是 O(页数)，异常大的页码也不能把浏览器一直占着
        scroll_deadline = time.monotonic() + max(20.0, (timeout_ms / 1000.0) * 2)
        for _ in range(max_scrolls):
            if time.monotonic() > scroll_deadline:
                break                                # 预算耗尽：当作没截到该页
            if len(pages) > need_index:
                if len(pages) > need_index + 1:      # 已多截一页，够判定 has_more 了
                    break
                if not bool((pages[-1] or {}).get("has_more")):
                    break                            # 本页自报到底，不用再滚
            before = len(pages)
            await _scroll_to_bottom(page)
            await _wait_pages(before, wait_ticks)
            if len(pages) == before:                 # 滚动后没有新响应：到底了
                break
        try:
            await ctx.close()
            if browser is not None:
                await browser.close()
        except Exception:
            pass
    return pages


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
        try:
            if profile_dir:
                Path(profile_dir).mkdir(parents=True, exist_ok=True)
                ctx = await p.chromium.launch_persistent_context(
                    str(profile_dir), **launch_options, **ctx_options)
            else:
                browser = await p.chromium.launch(**launch_options)
                ctx = await browser.new_context(**ctx_options)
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
            await page.goto(page_url, wait_until="domcontentloaded", timeout=timeout_ms)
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
                    await page.reload(wait_until="domcontentloaded", timeout=timeout_ms)
                except Exception:
                    pass
        try:
            await ctx.close()
            if browser is not None:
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
