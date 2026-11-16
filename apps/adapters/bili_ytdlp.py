"""B站 yt-dlp 通道：抓网页 + yt-dlp 下载。

优点：解析逻辑由 yt-dlp 社区持续维护，抗平台改版能力强。
限制：需要能正常访问 `www.bilibili.com` 视频页；机房 IP 常被 412 风控拦截
      （此时应使用 ApiTransport，见 bili_api.py）。
"""
from __future__ import annotations

import json
from pathlib import Path

from apps.adapters._util import ffprobe_json, run_cmd, sha256_file, tail
from apps.adapters.base import AcquireError, ErrorCode, FetchOpts, MediaResult, VideoMeta
from apps.core.credentials import redact

MEDIA_SUFFIXES = (".mp4", ".mkv", ".webm", ".m4a", ".mp3", ".aac")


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


class YtDlpTransport:
    """走 yt-dlp 的获取通道（原 BilibiliAdapter 的 probe/fetch_media 逻辑）。"""

    name = "ytdlp"

    def __init__(self, yt_dlp_path: str = "yt-dlp", ffprobe: str = "ffprobe",
                 cookie_provider=None, cookie_tmp_dir=None):
        self._ytdlp = yt_dlp_path
        self._ffprobe = ffprobe
        self._cookies = cookie_provider
        if cookie_tmp_dir:
            self._cookie_dir = Path(cookie_tmp_dir)
        else:
            _root = Path(__file__).resolve().parents[2]
            self._cookie_dir = _root / ".tmp" / "cookies"
        self._cookie_dir.mkdir(parents=True, exist_ok=True)

    # ---------- Cookie ----------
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

    # ---------- 探测 ----------
    async def probe(self, url: str) -> VideoMeta:
        args = [self._ytdlp, "--simulate", "--dump-single-json", "--no-warnings", "--no-playlist"]
        tmp_cookie = None
        if self._cookie_header():
            tmp_cookie = self._new_cookie_file()
            self._write_cookie_file(tmp_cookie)
            args += ["--cookies", str(tmp_cookie)]
        args.append(url)
        try:
            rc, out, err = await run_cmd(args, timeout=120)
        finally:
            _safe_unlink(tmp_cookie)
        if rc != 0:
            raise self._classify(err, out)
        try:
            d = json.loads(out)
        except json.JSONDecodeError:
            raise AcquireError(ErrorCode.FORMAT_CHANGED, "yt-dlp 输出非 JSON",
                               retryable=True, detail=tail(out))
        fmts = d.get("formats") or []
        heights = sorted({f.get("height") for f in fmts if f.get("height")}, reverse=True)
        return VideoMeta(
            platform="bilibili",
            platform_video_id=d.get("id") or "",
            title=d.get("title") or "",
            author=d.get("uploader"),
            duration_ms=int((d.get("duration") or 0) * 1000),
            cover_url=d.get("thumbnail"),
            available_heights=heights,
            has_subtitle_tracks=bool(d.get("subtitles") or d.get("automatic_captions")),
            source_url=d.get("webpage_url") or url,
            extra={"extractor": d.get("extractor")},
        )

    # ---------- 下载 ----------
    async def fetch_media(self, url: str, opts: FetchOpts) -> MediaResult:
        out_dir = Path(opts.out_dir or ".")
        out_dir.mkdir(parents=True, exist_ok=True)
        outtmpl = str(out_dir / "%(id)s.%(ext)s")

        args = [self._ytdlp, "--no-warnings", "--no-playlist",
                "--merge-output-format", "mp4", "-o", outtmpl,
                "--continue",              # 断点续传：复用 .part，重试不再从 0 开始
                "--socket-timeout", "20",  # 空闲连接 20s 自动重连，避免假死
                "--retries", "10",
                "--fragment-retries", "10",
                "--concurrent-fragments", "4"]
        if opts.download_sections:
            args += ["--download-sections", opts.download_sections]
        if opts.audio_only:
            args += ["-f", "bestaudio/best"]
        else:
            # 明确优先 H.264(avc1)，避开 av01/hevc（浏览器兼容差）
            h = f"[height<={opts.max_height}]" if opts.max_height else ""
            args += ["-f", f"bv*{h}[vcodec^=avc1]+ba/bv*{h}+ba/bv*+ba/best"]
        tmp_cookie = None
        if self._cookie_header():
            tmp_cookie = self._new_cookie_file()
            self._write_cookie_file(tmp_cookie)
            args += ["--cookies", str(tmp_cookie)]
        args.append(url)
        try:
            rc, out, err = await run_cmd(args, timeout=opts.timeout_sec)
        finally:
            _safe_unlink(tmp_cookie)
        if rc != 0:
            raise self._classify(err, out)

        files = sorted(out_dir.glob("*"), key=lambda p: p.stat().st_mtime, reverse=True)
        media = [f for f in files if f.is_file() and f.suffix.lower() in MEDIA_SUFFIXES]
        if not media:
            raise AcquireError(ErrorCode.MEDIA_INVALID, "下载完成但未找到媒体文件")
        target = media[0]

        info = await ffprobe_json(target, self._ffprobe)
        if info is None:
            raise AcquireError(ErrorCode.MEDIA_INVALID, "下载产物 FFprobe 无法解析")
        fmt = info.get("format") or {}
        streams = info.get("streams") or []
        v = [s for s in streams if s.get("codec_type") == "video"]
        a = [s for s in streams if s.get("codec_type") == "audio"]
        return MediaResult(
            file_path=target,
            container=fmt.get("format_name") or "unknown",
            sha256=sha256_file(target),
            declared_duration_ms=int(float(fmt.get("duration") or 0) * 1000),
            width=v[0].get("width") if v else None,
            height=v[0].get("height") if v else None,
            vcodec=v[0].get("codec_name") if v else None,
            acodec=a[0].get("codec_name") if a else None,
            has_audio=bool(a),
        )

    # ---------- 错误分类 ----------
    def _classify(self, err: str, out: str) -> AcquireError:
        e = (err or "") + (out or "")
        low = e.lower()
        raw = tail(err or out)
        # 412 = B站 风控（机房 IP + 浏览器 UA 的典型表现），归 blocked 以便 auto 降级到 API 通道
        if "412" in low or "precondition failed" in low:
            return AcquireError(
                ErrorCode.BLOCKED,
                "B站风控拦截（HTTP 412）：当前网络 IP 被网页端限制，可配置代理或改用 API 通道",
                retryable=False, detail=raw)
        if "requested format is not available" in low and "premium" in low:
            return AcquireError(ErrorCode.NOT_AUTHORIZED,
                                "该清晰度需要会员（可尝试登录态或降低清晰度）", detail=raw)
        if "1080p" in low and "premium" in low:
            return AcquireError(ErrorCode.NOT_AUTHORIZED, "1080P 需会员", detail=raw)
        if "deleted" in low or "geo-restricted" in low or "geo restricted" in low:
            return AcquireError(ErrorCode.NOT_AUTHORIZED,
                                "视频已删除、私有或受地区限制，当前网络无法访问",
                                retryable=False, detail=raw)
        if "login" in low or "cookie" in low or "大会员" in e:
            return AcquireError(ErrorCode.NEED_LOGIN, "需要登录态", detail=raw)
        if "unsupported url" in low:
            return AcquireError(ErrorCode.UNSUPPORTED_URL, "不支持的 URL", detail=raw)
        if (err or "").strip().lower() == "timeout":
            return AcquireError(ErrorCode.TIMEOUT, "下载超时（已保留断点，可续传重试）",
                                retryable=True, detail=raw)
        if "timed out" in low or "timeout" in low or "connection" in low:
            return AcquireError(ErrorCode.NETWORK, "网络错误", retryable=True, detail=raw)
        if ("unable to" in low and "extract" in low) or "extractor error" in low:
            return AcquireError(ErrorCode.FORMAT_CHANGED, "解析失败（平台结构可能变化）",
                                retryable=True, detail=raw)
        return AcquireError(ErrorCode.INTERNAL, redact((err or "未知错误")[:300]), detail=raw)


__all__ = ["YtDlpTransport"]
