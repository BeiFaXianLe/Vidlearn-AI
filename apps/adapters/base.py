"""视频来源适配器统一接口与数据模型（S2-01）。

对应 INTERFACE_CONTRACTS.md §1。所有下载器实现该 Protocol。
"""
from __future__ import annotations

import enum
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable


class ErrorCode(str, enum.Enum):
    """统一错误码（INTERFACE_CONTRACTS §6）。"""

    NEED_LOGIN = "need_login"
    FORMAT_CHANGED = "format_changed"
    BLOCKED = "blocked"
    NOT_AUTHORIZED = "not_authorized"
    NETWORK = "network"
    TIMEOUT = "timeout"
    MEDIA_INVALID = "media_invalid"
    MEDIA_NO_AUDIO = "media_no_audio"
    SUBTITLE_UNRELIABLE = "subtitle_unreliable"
    QUOTA = "quota"
    UNSUPPORTED_URL = "unsupported_url"
    INTERNAL = "internal"


# 错误码 → 人类可读标题 + 处理建议（前端「失败详情」直接展示）。
# 只做展示用途，不参与任何判定逻辑，避免与 INTERFACE_CONTRACTS §6 的语义冲突。
ERROR_META: dict[str, dict] = {
    ErrorCode.NEED_LOGIN.value: {
        "title": "需要登录态 / Cookie 已失效",
        "hint": "到「设置 → 渠道认证」重新粘贴 Cookie 后重试；B站请确认含 SESSDATA。",
    },
    ErrorCode.FORMAT_CHANGED.value: {
        "title": "平台解析失败（结构可能变化）",
        "hint": "多为 yt-dlp 版本过旧或平台改版，可升级 yt-dlp 后重试；多次失败请附下方原始输出反馈。",
    },
    ErrorCode.BLOCKED.value: {
        "title": "被平台风控拦截",
        "hint": "稍后重试、切换网络或降低频率；抖音建议先在浏览器里正常打开一次该视频。",
    },
    ErrorCode.NOT_AUTHORIZED.value: {
        "title": "无权获取该内容",
        "hint": "可能是会员/付费/地区限制或视频已删除；换清晰度或确认视频仍可播放。",
    },
    ErrorCode.NETWORK.value: {
        "title": "网络错误",
        "hint": "检查网络与代理后重试；已下载部分会断点续传，不会从头开始。",
    },
    ErrorCode.TIMEOUT.value: {
        "title": "下载超时",
        "hint": "已保留断点，直接点「重试」会从断点继续；持续超时请降低清晰度或换网络。",
    },
    ErrorCode.MEDIA_INVALID.value: {
        "title": "媒体文件不可用",
        "hint": "下载产物无法解析或已损坏，删除临时文件后重试；本地文件请确认编码格式。",
    },
    ErrorCode.MEDIA_NO_AUDIO.value: {
        "title": "媒体无音轨",
        "hint": "该视频没有音频流，无法做语音识别；可先确认视频本身是否静音。",
    },
    ErrorCode.SUBTITLE_UNRELIABLE.value: {
        "title": "字幕不可靠",
        "hint": "平台字幕时间戳越界或被污染，已拒绝入库；可改用本地 ASR 重新生成字幕。",
    },
    ErrorCode.QUOTA.value: {
        "title": "磁盘/配额不足",
        "hint": "清理旧视频或扩容后重试；也可在导入时确认后强制导入。",
    },
    ErrorCode.UNSUPPORTED_URL.value: {
        "title": "不支持的来源",
        "hint": "目前支持 B站、抖音链接与本地文件；请检查链接是否完整。",
    },
    ErrorCode.INTERNAL.value: {
        "title": "内部错误",
        "hint": "请查看下方原始输出与 data/logs/vidlearn.log 中的堆栈，据此定位。",
    },
}
DEFAULT_ERROR_META = {
    "title": "任务失败",
    "hint": "请查看下方原始输出；详细信息见 data/logs/vidlearn.log。",
}


def error_meta(code: str | None) -> dict:
    """按错误码取展示用标题与建议（未知码回落通用文案）。"""
    return ERROR_META.get(str(code or ""), DEFAULT_ERROR_META)


class AcquireError(Exception):
    """获取类错误。

    detail 用于保存**原始输出**（yt-dlp stderr 等），便于排障；
    调用方必须保证已脱敏（见 apps.core.credentials.redact）。
    """

    def __init__(self, code: ErrorCode, message: str, *, retryable: bool = False,
                 detail: str | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.detail = detail

    def to_error(self) -> dict:
        """转成任务面板使用的结构化错误（字段只增不改，兼容旧前端）。"""
        meta = error_meta(self.code.value)
        out = {
            "code": self.code.value,
            "title": meta["title"],
            "message": self.message,
            "hint": meta["hint"],
            "retryable": self.retryable,
        }
        if self.detail:
            out["detail"] = self.detail
        return out


@dataclass
class VideoMeta:
    platform: str
    platform_video_id: str
    title: str
    author: str | None = None
    duration_ms: int = 0
    cover_url: str | None = None
    available_heights: list[int] = field(default_factory=list)
    has_subtitle_tracks: bool = False
    source_url: str | None = None
    extra: dict = field(default_factory=dict)


@dataclass
class FetchOpts:
    """下载选项。"""

    max_height: int | None = None       # None = 自动选最高可下
    prefer_codec: str = "avc1"          # 优先 H.264（浏览器兼容）
    audio_only: bool = False
    out_dir: Path | None = None
    timeout_sec: int = 3600
    download_sections: str | None = None  # 如 "*0-15" 仅用于验证


@dataclass
class MediaResult:
    file_path: Path
    container: str
    sha256: str
    declared_duration_ms: int
    width: int | None = None
    height: int | None = None
    vcodec: str | None = None
    acodec: str | None = None
    has_audio: bool = True
    error_code: str | None = None


@runtime_checkable
class VideoAdapter(Protocol):
    name: str

    async def can_handle(self, url: str) -> bool: ...

    async def probe(self, url: str) -> VideoMeta: ...

    async def fetch_media(self, url: str, opts: FetchOpts) -> MediaResult: ...
