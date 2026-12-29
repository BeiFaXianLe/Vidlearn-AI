"""Bilibili 适配器（S2-03 匿名 / S2-04 登录 / S2-05 平台字幕）。

结构（2026-11-16 重构）：
    本类只做「业务门面」——探测、下载、字幕、登录校验、收藏夹。
    真正的「怎么拿到媒体」交给可插拔的 transport：
        ytdlp —— 抓网页 + yt-dlp（抗改版强，家庭宽带可用）
        api   —— view/playurl + ffmpeg（机房 IP 被网页端风控时可用）
        auto  —— 先 ytdlp，遇到风控类错误自动降级 api（默认）

要点（来自 S0 实测）：
- 下载走 yt-dlp / API，参数数组调用，绝不拼 shell。
- 登录态用 CredentialProvider 提供的 cookie。
- 平台字幕：每次重新请求 /x/player/v2 拿新 auth_key；时间戳强校验，超时长则重取。
- 错误分级：need_login / format_changed / blocked / not_authorized / network ...
"""
from __future__ import annotations

import asyncio
import json
import urllib.parse
import urllib.request
from pathlib import Path

from apps.adapters.base import (
    AcquireError,
    ErrorCode,
    FetchOpts,
    MediaResult,
    VideoMeta,
)
from apps.adapters.bili_api import ApiTransport
from apps.adapters.bili_transport import should_fallback
from apps.adapters.bili_ytdlp import YtDlpTransport
from apps.adapters.source_url import BV_RE, detect_platform, normalize_source
from apps.core.logging_setup import get_logger

log = get_logger("bilibili")

# 字幕/收藏等「纯 API」接口用非浏览器 UA：
# 实测（腾讯云机房 IP）浏览器 UA 请求 view 会被换成 HTML 拦截页，导致字幕功能整体失效。
API_UA = "curl/7.81.0"
API_HEADERS = {"User-Agent": API_UA, "Referer": "https://www.bilibili.com/"}

# 收藏夹相关接口（需登录态 Cookie）
NAV_URL = "https://api.bilibili.com/x/web-interface/nav"
FAV_FOLDER_URL = "https://api.bilibili.com/x/v3/fav/folder/created/list-all"
FAV_RESOURCE_URL = "https://api.bilibili.com/x/v3/fav/resource/list"

# transport 名称
TRANSPORT_YTDLP = "ytdlp"
TRANSPORT_API = "api"
TRANSPORT_AUTO = "auto"


def _safe_unlink(p: Path | None, attempts: int = 15) -> None:
    """Windows 下子进程可能短暂占用文件，重试删除；失败不抛。"""
    if not p:
        return
    import time
    for _ in range(attempts):
        try:
            if Path(p).exists():
                Path(p).unlink()
            return
        except (PermissionError, OSError):
            time.sleep(0.2)


class BilibiliAdapter:
    name = "bilibili"

    def __init__(self, yt_dlp_path: str = "yt-dlp", ffprobe: str = "ffprobe",
                 cookie_provider=None, tolerance_ms: int = 2000,
                 refetch_attempts: int = 5, cookie_tmp_dir=None,
                 transport: str = TRANSPORT_AUTO, ffmpeg: str = "ffmpeg",
                 max_quality: int = 80):
        self._ytdlp = yt_dlp_path
        self._ffprobe = ffprobe
        self._ffmpeg = ffmpeg
        self._cookies = cookie_provider  # CredentialProvider | None
        self._tol = tolerance_ms
        self._attempts = refetch_attempts
        self._transport_mode = (transport or TRANSPORT_AUTO).strip().lower()
        self._max_quality = max_quality

        # Cookie 临时文件固定落在受控目录（绝不写当前工作目录）
        if cookie_tmp_dir:
            self._cookie_dir = Path(cookie_tmp_dir)
        else:
            _root = Path(__file__).resolve().parents[2]
            self._cookie_dir = _root / ".tmp" / "cookies"
        self._cookie_dir.mkdir(parents=True, exist_ok=True)

        # 两条通道都预先构造：auto 模式要在运行时按需切换
        self._ytdlp_t = YtDlpTransport(yt_dlp_path=yt_dlp_path, ffprobe=ffprobe,
                                       cookie_provider=cookie_provider,
                                       cookie_tmp_dir=self._cookie_dir)
        self._api_t = ApiTransport(ffmpeg=ffmpeg, ffprobe=ffprobe,
                                   cookie_provider=cookie_provider,
                                   quality=max_quality)

    # ---------- 通道选择 ----------
    def _transports(self) -> list:
        """按配置返回要尝试的通道顺序。"""
        if self._transport_mode == TRANSPORT_API:
            return [self._api_t]
        if self._transport_mode == TRANSPORT_YTDLP:
            return [self._ytdlp_t]
        # auto：优先 yt-dlp（社区维护、更抗改版），风控时降级 API
        return [self._ytdlp_t, self._api_t]

    async def _run_with_fallback(self, action: str, url: str, *args, **kwargs):
        """依次尝试各通道；遇到「换通道可能有用」的错误才降级。

        降级链路上的失败原因会附在最终错误的 detail 里，便于前端「失败详情」定位。
        """
        transports = self._transports()
        errors: list[tuple[str, AcquireError]] = []

        for idx, t in enumerate(transports):
            try:
                return await getattr(t, action)(url, *args, **kwargs)
            except AcquireError as e:
                errors.append((t.name, e))
                is_last = idx == len(transports) - 1
                if is_last or not should_fallback(e):
                    raise self._merge_errors(errors) if len(errors) > 1 else e
                log.info("通道 %s %s 失败(%s)，降级到下一通道: %s",
                         t.name, action, e.code.value, e.message[:120])
            except Exception as e:  # noqa: BLE001
                # 非 AcquireError 视为该通道自身故障，同样允许降级
                wrapped = AcquireError(ErrorCode.INTERNAL,
                                       f"{t.name} 通道异常: {str(e)[:200]}",
                                       retryable=True)
                errors.append((t.name, wrapped))
                if idx == len(transports) - 1:
                    raise self._merge_errors(errors)
                log.warning("通道 %s %s 异常，降级: %s", t.name, action, str(e)[:160])

        raise self._merge_errors(errors)

    def _merge_errors(self, errors: list[tuple[str, AcquireError]]) -> AcquireError:
        """把多通道的失败合并成一个可读错误（保留各自原始输出）。"""
        last_name, last = errors[-1]
        parts = [f"[{n}] {e.message}" for n, e in errors]
        detail_parts = [f"--- {n} ---\n{e.detail}" for n, e in errors if e.detail]
        return AcquireError(
            last.code,
            "所有获取通道均失败：" + "；".join(parts),
            retryable=last.retryable,
            detail="\n".join(detail_parts) if detail_parts else last.detail,
        )

    # ---------- 基础 ----------
    async def can_handle(self, url: str) -> bool:
        return detect_platform(url) == "bilibili"

    def _cookie_header(self) -> str | None:
        if not self._cookies:
            return None
        try:
            c = self._cookies.get("bilibili")
        except Exception:
            return None
        if not c:
            return None
        return "; ".join(f"{k}={v}" for k, v in c.items())

    def _new_cookie_file(self) -> Path:
        import uuid
        self._cookie_dir.mkdir(parents=True, exist_ok=True)
        return self._cookie_dir / f"cookie_{uuid.uuid4().hex[:12]}.txt"

    def _write_cookie_file(self, path: Path) -> bool:
        ck = self._cookie_header()
        if not ck:
            return False
        lines = ["# Netscape HTTP Cookie File"]
        for kv in ck.split("; "):
            if "=" not in kv:
                continue
            k, v = kv.split("=", 1)
            lines.append("\t".join([".bilibili.com", "TRUE", "/", "FALSE", "0", k, v]))
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return True

    @staticmethod
    def purge_stale_cookie_files(cookie_dir, older_than_sec: int = 3600) -> int:
        """清理残留的 cookie 临时文件（超过阈值时长）。返回删除数量。"""
        import time
        d = Path(cookie_dir)
        if not d.exists():
            return 0
        now = time.time()
        n = 0
        for f in d.glob("cookie_*.txt"):
            try:
                if older_than_sec <= 0 or now - f.stat().st_mtime > older_than_sec:
                    f.unlink()
                    n += 1
            except OSError:
                pass
        return n

    # ---------- 短链解析 ----------
    async def _canonical_url(self, url: str) -> str:
        """把分享文案 / 短链收成干净的规范地址。

        分享文案先经 normalize_source 提取并规范化；b23.tv / bili2233.cn 短链
        不含 BV，需再跟随重定向拿到 bilibili.com/video/BV... 规范地址。
        解析失败则返回已提取的链接，由通道兜底。
        """
        url = normalize_source(url)
        if ("b23.tv" not in url and "bili2233.cn" not in url) or BV_RE.search(url):
            return url
        try:
            import httpx
            async with httpx.AsyncClient(follow_redirects=True, timeout=10) as c:
                r = await c.get(url, headers={"User-Agent": "Mozilla/5.0"})
                final = str(r.url)
                if BV_RE.search(final):
                    log.info("短链解析: %s -> %s", url[:60], final[:80])
                    return normalize_source(final)
        except Exception as e:  # noqa: BLE001
            log.warning("短链解析失败 %s: %s", url[:60], str(e)[:120])
        return url

    # ---------- 探测 / 下载（委托给 transport） ----------
    async def probe(self, url: str) -> VideoMeta:
        return await self._run_with_fallback("probe", await self._canonical_url(url))

    async def fetch_media(self, url: str, opts: FetchOpts) -> MediaResult:
        return await self._run_with_fallback("fetch_media", await self._canonical_url(url), opts)

    # ---------- 平台字幕（S2-05） ----------
    async def fetch_subtitles(self, url: str) -> dict:
        """获取平台字幕，含 S0 实测的强校验与重取。

        返回 {"tracks": [...], "chosen": {lang, source, cues:[{start_ms,end_ms,text}], duration_ms}}
        全部失败返回 {"tracks": [], "chosen": None, "reason": ...}

        实测（2026-11-16）：B站 每次 player/v2 返回的 auth_key 会命中**不同的字幕分片**
        （同一视频可能拿到 0~597s 的完整版，也可能拿到 33~3275s 越界的污染版，
        或只有 0~179s 的片段）。因此这里不是「拿到就用」，而是多轮取样后
        **在候选中挑覆盖最完整的**，避免一次随机命中片段就误判为失败。
        """
        url = await self._canonical_url(url)
        bvid = BV_RE.search(url).group(1) if BV_RE.search(url) else None
        if not bvid:
            return {"tracks": [], "chosen": None, "reason": "无法解析 BV 号"}

        cookie = self._cookie_header()
        view = await self._api_get(
            f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}", cookie)
        if not view or view.get("code") != 0:
            return {"tracks": [], "chosen": None, "reason": "view 接口失败"}
        data = view["data"]
        aid, cid = data.get("aid"), data.get("cid")
        duration_ms = int(float(data.get("duration") or 0) * 1000)

        tracks: list[dict] = []
        best: dict | None = None
        rounds = max(1, self._attempts)
        for _ in range(rounds):
            p = await self._api_get(
                f"https://api.bilibili.com/x/player/v2?aid={aid}&cid={cid}", cookie)
            subs = (((p or {}).get("data") or {}).get("subtitle") or {}).get("subtitles") or []
            if not subs:
                # 实测：player/v2 会间歇性返回空轨道（CDN 缓存/风控抖动），
                # 此时不能 break —— 继续下一轮取样，否则 5 次机会只剩 1 次。
                continue
            tracks = subs
            picked = await self._pick_valid_cue(subs, duration_ms, cookie)
            if picked:
                picked["duration_ms"] = duration_ms
                # 完整覆盖（≥95%）即可直接返回，省掉后续请求
                if (picked.get("coverage_ratio") or 0) >= 0.95:
                    return {"tracks": tracks, "chosen": picked}
                # 否则记为候选，继续找更完整的
                if best is None or (picked.get("coverage_ratio") or 0) > (best.get("coverage_ratio") or 0):
                    best = picked
            # 短间隔：连续快速请求容易被 CDN 缓存命中同一分片，稍等能提高取样多样性
            await asyncio.sleep(0.25)
        if best:
            best["duration_ms"] = duration_ms
            return {"tracks": tracks, "chosen": best}
        # 全部失败
        return {"tracks": tracks, "chosen": None,
                "reason": "字幕时间戳校验未通过或 auth_key 失效（多次取样均为越界/残缺分片）"}

    async def _pick_valid_cue(self, subs: list[dict], duration_ms: int, cookie,
                              title: str | None = None) -> dict | None:
        for s in subs:
            u = s.get("subtitle_url") or ""
            if not u:
                continue
            if u.startswith("//"):
                u = "https:" + u
            body = await self._api_get(u, None)
            cues = (body or {}).get("body") or []
            if not cues:
                continue
            last_ms = int(float(cues[-1]["to"]) * 1000)
            if last_ms > duration_ms + self._tol:
                continue  # 污染，换下一个/下一轮
            norm = [{"start_ms": int(float(c["from"]) * 1000),
                     "end_ms": int(float(c["to"]) * 1000),
                     "text": c.get("content", "")} for c in cues]
            # 覆盖率校验：字幕应覆盖相当比例时长（防"只有几分钟的片段"被当全文）
            covered = norm[-1]["end_ms"] - norm[0]["start_ms"]
            if duration_ms and covered < duration_ms * 0.5:
                continue
            return {
                "lang": s.get("lan"),
                "is_ai": bool(s.get("ai_type") == 0),
                "source": "bilibili_ai" if s.get("ai_type") == 0 else "bilibili_human",
                "cues": norm,
                "coverage_ratio": round(covered / duration_ms, 3) if duration_ms else None,
            }
        return None

    async def _api_get(self, url: str, cookie: str | None) -> dict | None:
        headers = dict(API_HEADERS)
        if cookie:
            headers["Cookie"] = cookie
        try:
            req = urllib.request.Request(url, headers=headers)
            raw = urllib.request.urlopen(req, timeout=20).read().decode("utf-8", "ignore")
            # 风控会把 JSON 换成 HTML 拦截页；直接当失败返回，避免 json 解析出莫名异常
            if raw.lstrip().startswith("<"):
                log.warning("B站 API 返回拦截页面（疑似 IP 风控）: %s", url[:120])
                return None
            return json.loads(raw) if raw.strip() else None
        except Exception:
            return None

    async def verify_login(self) -> dict:
        """检测当前 Cookie 是否为有效登录态：返回 {ok, uname, mid, message}。"""
        cookie = self._cookie_header()
        if not cookie:
            return {"ok": False, "message": "未配置 Cookie"}
        nav = await self._api_get(NAV_URL, cookie)
        if not nav or nav.get("code") != 0:
            return {"ok": False, "message": "Cookie 无效或已过期"}
        data = nav.get("data") or {}
        if not data.get("isLogin"):
            return {"ok": False, "message": "Cookie 未登录（缺 SESSDATA）"}
        return {"ok": True, "uname": data.get("uname"), "mid": data.get("mid"),
                "message": "登录有效"}

    # ---------- 收藏夹读取（S2 增强：登录态） ----------
    async def fetch_fav_folders(self) -> dict:
        """读取当前登录账号的收藏夹文件夹列表。

        需要有效 Cookie（SESSDATA）。返回：
        {"mid": int, "uname": str, "folders": [{"id","title","count"}]}
        """
        cookie = self._cookie_header()
        if not cookie:
            raise AcquireError(ErrorCode.NEED_LOGIN, "未配置 Cookie，无法读取收藏夹")

        nav = await self._api_get(NAV_URL, cookie)
        if not nav or nav.get("code") != 0:
            raise AcquireError(ErrorCode.NEED_LOGIN, "Cookie 无效或已过期，请重新登录")
        info = nav.get("data") or {}
        if not info.get("isLogin"):
            raise AcquireError(ErrorCode.NEED_LOGIN, "未登录：Cookie 缺少有效 SESSDATA")
        mid = info.get("mid")

        r = await self._api_get(f"{FAV_FOLDER_URL}?up_mid={mid}&platform=web", cookie)
        if not r or r.get("code") != 0:
            msg = (r or {}).get("message") or "无响应"
            raise AcquireError(ErrorCode.INTERNAL, f"读取收藏夹失败: {msg}")
        folders = [
            {
                "id": str(f.get("id")),
                "title": f.get("title") or "未命名收藏夹",
                "count": int(f.get("media_count") or 0),
            }
            for f in ((r.get("data") or {}).get("list") or [])
            if f.get("id") is not None
        ]
        return {"mid": mid, "uname": info.get("uname"), "folders": folders}

    async def fetch_fav_items(self, media_id: str, *, pn: int = 1, ps: int = 20) -> dict:
        """分页读取某个收藏夹内的视频，返回 bvid 供批量导入复用。

        失效（已删除/私有）的视频可能没有 bvid，直接跳过。
        """
        cookie = self._cookie_header()
        if not cookie:
            raise AcquireError(ErrorCode.NEED_LOGIN, "未配置 Cookie，无法读取收藏夹")
        url = (f"{FAV_RESOURCE_URL}?media_id={media_id}&pn={pn}&ps={ps}"
               f"&order=mtime&type=0&platform=web")
        r = await self._api_get(url, cookie)
        if not r or r.get("code") != 0:
            msg = (r or {}).get("message") or "无响应"
            raise AcquireError(ErrorCode.INTERNAL, f"读取收藏夹内容失败: {msg}")
        d = r.get("data") or {}
        items = []
        for m in (d.get("medias") or []):
            if not isinstance(m, dict) or not m.get("bvid"):
                continue
            items.append({
                "bvid": m["bvid"],
                "title": m.get("title") or "",
                "author": (m.get("upper") or {}).get("name") or "",
                "duration_s": int(m.get("duration") or 0),
                "cover": m.get("cover") or "",
            })
        info = d.get("info") or {}
        return {
            "media_id": str(media_id),
            "title": info.get("title") or "",
            "count": int(info.get("media_count") or 0),
            "page": pn,
            "has_more": bool(d.get("has_more")),
            "items": items,
        }

    # ---------- 错误分类（保留给外部/测试使用） ----------
    def _classify(self, err: str, out: str) -> AcquireError:
        return self._ytdlp_t._classify(err, out)
