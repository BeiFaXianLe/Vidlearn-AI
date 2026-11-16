"""B站获取传输层（transport）。

背景（2026-11-16 服务器实测）：
    同一份代码，在不同出网 IP 上，B站 的拦截规律不同。

    | 目标                              | 浏览器 UA | curl UA |
    |-----------------------------------|-----------|---------|
    | www.bilibili.com 视频页           | 412       | 反爬降级页 |
    | api.../x/web-interface/view       | HTML 拦截 | 正常    |
    | api.../x/player/playurl           | 正常      | 正常    |
    | upos-*.bilivideo.com（CDN 下载）  | 206 正常  | 403     |

    结论：机房 IP 会被「浏览器 UA + 网页端」组合风控，但 **API 与 CDN 仍可用**。
    因此把「怎么拿」抽成可插拔的 transport，业务语义（probe/fetch_media/字幕）保持不变，
    由 `auto` 在运行时按实际失败情况选择，而不是把「本机/服务器」写死进代码。

两个实现：
    YtDlpTransport —— 抓网页 + yt-dlp 下载。抗平台改版能力强（社区维护），家庭宽带可用。
    ApiTransport   —— view/playurl 取 DASH 直链 + ffmpeg 合流。机房 IP 被网页端拦截时可用。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from apps.adapters.base import AcquireError, ErrorCode, FetchOpts, MediaResult, VideoMeta


class BiliTransport(Protocol):
    """B站获取通道。只负责「怎么拿到」，不参与业务判定。"""

    name: str

    async def probe(self, url: str) -> VideoMeta: ...

    async def fetch_media(self, url: str, opts: FetchOpts) -> MediaResult: ...


@dataclass
class TransportChoice:
    """一次解析的结果：选中的通道 + 被跳过的通道原因（用于错误详情展示）。"""

    transport: BiliTransport
    fallbacks: list[str]

    @property
    def fallback_note(self) -> str:
        return "；".join(self.fallbacks)


# 这些错误意味着「换一条通道有可能成功」，auto 模式应当降级重试。
# - blocked:      平台风控（412 等）——网页端拦但 API 可能通
# - format_changed: 页面结构变化 / 反爬降级页 —— API 不依赖页面结构
# - media_invalid: 下载产物异常 —— 换通道重下可能拿到完整文件
# 明确不降级的：need_login / not_authorized（换通道也没用，避免无谓请求）
FALLBACK_CODES = {
    ErrorCode.BLOCKED,
    ErrorCode.FORMAT_CHANGED,
    ErrorCode.MEDIA_INVALID,
}


def should_fallback(err: AcquireError) -> bool:
    """该错误是否值得换一条 transport 再试一次。"""
    return err.code in FALLBACK_CODES


def _no_transport(source: str) -> AcquireError:
    return AcquireError(
        ErrorCode.UNSUPPORTED_URL,
        f"无法识别的 B站 链接: {source[:80]}",
        detail=None,
    )


__all__ = [
    "BiliTransport",
    "TransportChoice",
    "FALLBACK_CODES",
    "should_fallback",
]
