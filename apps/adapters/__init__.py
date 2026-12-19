"""适配器包：来源识别与工厂（S2）。"""
from __future__ import annotations

from apps.adapters.base import (
    AcquireError,
    ErrorCode,
    FetchOpts,
    MediaResult,
    VideoAdapter,
    VideoMeta,
)
from apps.adapters.bilibili import BilibiliAdapter
from apps.adapters.douyin import DouyinAdapter
from apps.adapters.local_file import LocalFileAdapter
from apps.adapters.source_url import detect_platform, normalize_source

__all__ = [
    "AcquireError", "ErrorCode", "FetchOpts", "MediaResult", "VideoAdapter", "VideoMeta",
    "BilibiliAdapter", "DouyinAdapter", "LocalFileAdapter", "resolve_adapter",
    "adapter_from_settings", "normalize_source", "detect_platform",
]


def resolve_adapter(source: str, *, yt_dlp: str = "yt-dlp", ffprobe: str = "ffprobe",
                    cookie_provider=None, cookie_tmp_dir=None,
                    cookies_from_browser: str = "",
                    douyin_use_browser: bool = True, douyin_browser_path: str = "",
                    douyin_profile_dir: str = "", douyin_cdp_port: int | None = None,
                    bili_transport: str = "auto", ffmpeg: str = "ffmpeg",
                    bili_api_quality: int = 80) -> VideoAdapter:
    """按来源返回适配器。source 可为本地路径或 URL。

    bili_transport 控制 B站 的获取通道（auto/ytdlp/api），见 apps/adapters/bili_transport.py。
    """
    s = normalize_source(source)
    platform = detect_platform(s)
    if platform == "bilibili":
        return BilibiliAdapter(yt_dlp_path=yt_dlp, ffprobe=ffprobe,
                               cookie_provider=cookie_provider,
                               cookie_tmp_dir=cookie_tmp_dir,
                               transport=bili_transport, ffmpeg=ffmpeg,
                               max_quality=bili_api_quality)
    if platform == "douyin":
        return DouyinAdapter(yt_dlp_path=yt_dlp, ffprobe=ffprobe,
                             cookie_provider=cookie_provider,
                             cookie_tmp_dir=cookie_tmp_dir,
                             cookies_from_browser=cookies_from_browser,
                             use_browser=douyin_use_browser,
                             browser_path=douyin_browser_path,
                             profile_dir=douyin_profile_dir,
                             cdp_port=douyin_cdp_port)
    # 其它平台暂不支持
    from pathlib import Path
    if Path(s).exists():
        return LocalFileAdapter(ffprobe=ffprobe)
    raise AcquireError(ErrorCode.UNSUPPORTED_URL, f"暂不支持的来源: {s[:80]}")


def adapter_from_settings(source: str, settings, *, cookie_provider=None,
                          cookie_tmp_dir=None, douyin_profile_dir=None) -> VideoAdapter:
    """按 Settings 构造适配器（统一收口，避免每个路由各写一遍参数）。

    新增配置项时只改这里，调用方无需跟着改。
    """
    return resolve_adapter(
        source,
        yt_dlp=settings.yt_dlp_path,
        ffprobe=settings.ffprobe_path,
        cookie_provider=cookie_provider,
        cookie_tmp_dir=cookie_tmp_dir if cookie_tmp_dir is not None
        else settings.media.temp / "cookies",
        cookies_from_browser=getattr(settings, "ytdlp_cookies_from_browser", ""),
        douyin_use_browser=getattr(settings, "douyin_use_browser", True),
        douyin_browser_path=getattr(settings, "douyin_browser_path", ""),
        douyin_profile_dir=str(douyin_profile_dir) if douyin_profile_dir else "",
        douyin_cdp_port=getattr(settings, "douyin_cdp_port", None),
        bili_transport=getattr(settings, "bili_transport", "auto"),
        ffmpeg=settings.ffmpeg_path,
        bili_api_quality=getattr(settings, "bili_api_quality", 80),
    )
