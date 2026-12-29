"""B站 API 通道：view/playurl 取 DASH 直链 → ffmpeg 下载并合流。

适用场景：出网 IP 被 B站 网页端风控（返回 412）时，API 与 CDN 仍可正常访问。

关键实测结论（2026-11-16，腾讯云机房 IP）：
- `api.bilibili.com/x/web-interface/view` 对**浏览器 UA** 返回 HTML 拦截页，
  必须用非浏览器 UA（这里用 `curl/7.81.0`）；
- `api.bilibili.com/x/player/playurl` 两种 UA 都正常；
- `upos-*.bilivideo.com`（CDN）**必须用浏览器 UA**，否则 403；
- 有有效 SESSDATA 时（大会员）可拿到 1080P+。

因此本模块严格分层：**API 请求用 API_UA，CDN 下载用 CDN_UA**，混用必失败。
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from pathlib import Path

from apps.adapters._util import ffprobe_json, run_cmd, sha256_file, tail
from apps.adapters.base import AcquireError, ErrorCode, FetchOpts, MediaResult, VideoMeta
from apps.adapters.source_url import BV_RE

# API 用非浏览器 UA：浏览器 UA + 机房 IP 会命中 view 接口风控
API_UA = "curl/7.81.0"
# CDN 用浏览器 UA：CDN 侧校验 UA，非浏览器 UA 直接 403
CDN_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36")
REFERER = "https://www.bilibili.com/"

VIEW_URL = "https://api.bilibili.com/x/web-interface/view?bvid={bvid}"
PLAYURL_URL = ("https://api.bilibili.com/x/player/playurl?bvid={bvid}&cid={cid}"
               "&qn={qn}&fnval=4048&fourk=1")


def _extract_bvid(url: str) -> str | None:
    """从各种 B站 链接形态里取出 BV 号。"""
    m = BV_RE.search(url or "")
    return m.group(1) if m else None


class ApiTransport:
    """走官方 API 的获取通道（不依赖网页 HTML）。"""

    name = "api"

    def __init__(self, ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe",
                 cookie_provider=None, api_ua: str = API_UA, cdn_ua: str = CDN_UA,
                 quality: int = 80, http_timeout: int = 25):
        self._ffmpeg = ffmpeg
        self._ffprobe = ffprobe
        self._cookies = cookie_provider
        self._api_ua = api_ua
        self._cdn_ua = cdn_ua
        # qn: 80=1080P, 64=720P, 32=480P, 16=360P。无登录态会自动降级。
        self._qn = int(quality or 80)
        self._timeout = http_timeout

    # ---------- 基础 ----------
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

    def _api_get(self, url: str) -> dict:
        """调用 B站 API。用 API_UA，带 Cookie。返回已校验 code 的 data。"""
        headers = {"User-Agent": self._api_ua, "Referer": REFERER}
        ck = self._cookie_header()
        if ck:
            headers["Cookie"] = ck
        try:
            req = urllib.request.Request(url, headers=headers)
            raw = urllib.request.urlopen(req, timeout=self._timeout).read().decode("utf-8", "ignore")
        except Exception as e:  # noqa: BLE001
            raise AcquireError(ErrorCode.NETWORK, f"请求 B站 API 失败: {str(e)[:160]}",
                               retryable=True, detail=tail(str(e))) from e

        # 风控会把 JSON 换成 HTML 页面，这里显式识别，避免后续解析出莫名其妙的错
        stripped = raw.lstrip()
        if stripped.startswith("<"):
            raise AcquireError(
                ErrorCode.BLOCKED,
                "B站 API 返回了拦截页面（疑似 IP 风控），请配置代理或更换网络",
                retryable=False,
                detail=tail(raw[:600]))

        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as e:
            raise AcquireError(ErrorCode.FORMAT_CHANGED, "B站 API 返回非 JSON",
                               retryable=True, detail=tail(raw[:600])) from e

        code = payload.get("code")
        if code == 0:
            return payload.get("data") or {}
        if code in (-412, -403):
            raise AcquireError(ErrorCode.BLOCKED,
                               f"B站风控拦截（code={code}），请配置代理或更换网络",
                               retryable=False, detail=tail(raw[:600]))
        if code in (-101, -111):
            raise AcquireError(ErrorCode.NEED_LOGIN, "需要登录态（Cookie 缺失或已失效）",
                               retryable=False, detail=tail(raw[:600]))
        if code in (-404, 62002, 62004):
            raise AcquireError(ErrorCode.NOT_AUTHORIZED, "视频不存在或已删除",
                               retryable=False, detail=tail(raw[:600]))
        if code in (87007, 87008):
            raise AcquireError(ErrorCode.NOT_AUTHORIZED, "该清晰度需要大会员",
                               retryable=False, detail=tail(raw[:600]))
        raise AcquireError(ErrorCode.INTERNAL,
                           f"B站 API 错误 code={code}: {payload.get('message') or ''}",
                           detail=tail(raw[:600]))

    # ---------- 探测 ----------
    async def probe(self, url: str) -> VideoMeta:
        bvid = _extract_bvid(url)
        if not bvid:
            raise AcquireError(ErrorCode.UNSUPPORTED_URL, "无法从链接中解析 BV 号",
                               detail=tail(url))

        data = self._api_get(VIEW_URL.format(bvid=bvid))
        pages = data.get("pages") or []
        # 多分 P 时取第一 P 的 cid（与 yt-dlp 默认行为保持一致）
        cid = data.get("cid") or (pages[0].get("cid") if pages else None)

        # 用 playurl 探测实际可用清晰度（比页面里的 available_heights 更准）
        heights: list[int] = []
        try:
            pu = self._api_get(PLAYURL_URL.format(bvid=bvid, cid=cid, qn=self._qn))
            dash = (pu or {}).get("dash") or {}
            heights = sorted({int(v.get("height") or 0) for v in (dash.get("video") or [])
                              if v.get("height")}, reverse=True)
        except AcquireError:
            # 清晰度探测失败不影响入库，只是拿不到可用列表
            pass

        return VideoMeta(
            platform="bilibili",
            platform_video_id=bvid,
            title=data.get("title") or "",
            author=data.get("owner", {}).get("name") if isinstance(data.get("owner"), dict) else None,
            duration_ms=int(float(data.get("duration") or 0) * 1000),
            cover_url=data.get("pic"),
            available_heights=heights,
            has_subtitle_tracks=bool(data.get("subtitle")),
            source_url=f"https://www.bilibili.com/video/{bvid}",
            extra={"extractor": "bilibili-api", "aid": data.get("aid"), "cid": cid},
        )

    # ---------- 下载 ----------
    async def fetch_media(self, url: str, opts: FetchOpts) -> MediaResult:
        bvid = _extract_bvid(url)
        if not bvid:
            raise AcquireError(ErrorCode.UNSUPPORTED_URL, "无法从链接中解析 BV 号",
                               detail=tail(url))

        data = self._api_get(VIEW_URL.format(bvid=bvid))
        pages = data.get("pages") or []
        cid = data.get("cid") or (pages[0].get("cid") if pages else None)
        if not cid:
            raise AcquireError(ErrorCode.FORMAT_CHANGED, "view 接口未返回 cid",
                               retryable=True)

        qn = self._qn
        if opts.max_height:
            qn = self._qn_for_height(opts.max_height)
        pu = self._api_get(PLAYURL_URL.format(bvid=bvid, cid=cid, qn=qn))
        dash = (pu or {}).get("dash") or {}

        if opts.audio_only:
            vurl = None
        else:
            vurl = self._pick_video(dash, opts.max_height)
        aurl = self._pick_audio(dash)

        if not vurl and not aurl:
            raise AcquireError(ErrorCode.MEDIA_INVALID, "playurl 未返回可用的音视频流",
                               detail=tail(json.dumps(dash)[:400]))

        out_dir = Path(opts.out_dir or ".")
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / f"{bvid}.mp4"

        await self._download_and_mux(vurl, aurl, target, bvid, timeout=opts.timeout_sec)

        info = await ffprobe_json(target, self._ffprobe)
        if info is None:
            raise AcquireError(ErrorCode.MEDIA_INVALID, "下载产物 FFprobe 无法解析")
        fmt = info.get("format") or {}
        streams = info.get("streams") or []
        v = [s for s in streams if s.get("codec_type") == "video"]
        a = [s for s in streams if s.get("codec_type") == "audio"]

        return MediaResult(
            file_path=target,
            container=fmt.get("format_name") or "mp4",
            sha256=sha256_file(target),
            declared_duration_ms=int(float(fmt.get("duration") or 0) * 1000),
            width=v[0].get("width") if v else None,
            height=v[0].get("height") if v else None,
            vcodec=v[0].get("codec_name") if v else None,
            acodec=a[0].get("codec_name") if a else None,
            has_audio=bool(a),
        )

    def _qn_for_height(self, max_height: int) -> int:
        """把「最大高度」映射成 B站 qn 编码。"""
        table = [(80, 1080), (64, 720), (32, 480), (16, 360)]
        for qn, h in table:
            if max_height >= h:
                return qn
        return 16

    def _pick_video(self, dash: dict, max_height: int | None) -> str | None:
        """选视频轨：优先 avc1（浏览器可播），并遵守高度上限。"""
        vids = dash.get("video") or []
        if not vids:
            return None
        pool = vids
        if max_height:
            capped = [v for v in vids if int(v.get("height") or 0) <= max_height]
            if capped:
                pool = capped
        # 优先 H.264：av01/hevc 浏览器兼容差（与 yt-dlp 通道策略一致）
        avc = [v for v in pool if str(v.get("codecs") or "").startswith("avc1")]
        pool = avc or pool
        best = max(pool, key=lambda v: (int(v.get("height") or 0),
                                        int(v.get("bandwidth") or 0)))
        return best.get("baseUrl") or best.get("base_url")

    def _pick_audio(self, dash: dict) -> str | None:
        aus = dash.get("audio") or []
        if not aus:
            return None
        best = max(aus, key=lambda a: int(a.get("bandwidth") or 0))
        return best.get("baseUrl") or best.get("base_url")

    async def _download_and_mux(self, vurl: str | None, aurl: str | None,
                                target: Path, bvid: str,
                                timeout: int = 3600) -> None:
        """用 ffmpeg 一步完成「下载 + 合流」。

        CDN 侧必须带浏览器 UA + Referer，因此通过 -headers 传给 ffmpeg；
        分步下载再合流会多一次全量 IO，大文件上代价明显。
        """
        headers = (f"User-Agent: {self._cdn_ua}\r\n"
                   f"Referer: https://www.bilibili.com/video/{bvid}/\r\n")

        args = [self._ffmpeg, "-y", "-v", "error",
                "-headers", headers]
        if vurl:
            args += ["-i", vurl]
        if aurl:
            if not vurl:
                # 仅音频：需要 -headers 再传一次
                args = [self._ffmpeg, "-y", "-v", "error", "-headers", headers,
                        "-i", aurl]
            else:
                args += ["-headers", headers, "-i", aurl]

        if vurl and aurl:
            args += ["-c", "copy", "-movflags", "+faststart"]
        elif vurl:
            args += ["-c", "copy", "-movflags", "+faststart", "-an"]
        else:
            args += ["-c:a", "copy", "-vn"]

        args.append(str(target))

        rc, out, err = await run_cmd(args, timeout=max(60, int(timeout)))
        if rc != 0 or not target.exists() or target.stat().st_size == 0:
            target.unlink(missing_ok=True)
            raise self._classify_ffmpeg(err, out)

    def _classify_ffmpeg(self, err: str, out: str) -> AcquireError:
        raw = tail(err or out)
        low = ((err or "") + (out or "")).lower()
        if "403" in low or "forbidden" in low:
            return AcquireError(ErrorCode.BLOCKED,
                                "CDN 拒绝下载（403），直链可能已过期或 UA 被拒",
                                retryable=True, detail=raw)
        if "404" in low or "not found" in low:
            return AcquireError(ErrorCode.MEDIA_INVALID, "CDN 直链失效（404）",
                                retryable=True, detail=raw)
        if "timed out" in low or "timeout" in low:
            return AcquireError(ErrorCode.TIMEOUT, "下载超时（可重试）",
                                retryable=True, detail=raw)
        if "invalid data" in low or "moov" in low:
            return AcquireError(ErrorCode.MEDIA_INVALID, "下载产物不完整或格式异常",
                                retryable=True, detail=raw)
        return AcquireError(ErrorCode.MEDIA_INVALID,
                            f"ffmpeg 合流失败: {(err or out or '')[:200]}",
                            retryable=True, detail=raw)


__all__ = ["ApiTransport", "API_UA", "CDN_UA"]
