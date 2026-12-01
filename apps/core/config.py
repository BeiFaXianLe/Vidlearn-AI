"""VidLearn AI 配置管理（S1-02）。

- 支持 YAML 配置文件 + 环境变量覆盖（前缀 VIDLEARN_）
- 校验数据根目录、FFmpeg/yt-dlp 可执行文件
- 不在此处保存任何密钥明文
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class MediaDirs(BaseModel):
    """媒体目录结构（S1-08）。所有路径均相对 data_root。"""

    original: Path
    temp: Path
    audio_work: Path
    subtitles: Path
    thumbnails: Path
    keyframes: Path
    exports: Path
    database: Path
    logs: Path

    @classmethod
    def under(cls, root: Path) -> "MediaDirs":
        return cls(
            original=root / "media" / "original",
            temp=root / "media" / "temp",
            audio_work=root / "media" / "audio_work",
            subtitles=root / "media" / "subtitles",
            thumbnails=root / "media" / "thumbnails",
            keyframes=root / "media" / "keyframes",
            exports=root / "exports",
            database=root / "database",
            logs=root / "logs",
        )

    def ensure(self) -> None:
        for p in self.model_dump().values():
            Path(p).mkdir(parents=True, exist_ok=True)


class Settings(BaseSettings):
    """应用配置。

    加载顺序（后者覆盖前者，均为可选）：
        1. .env         —— 团队共享的默认值（可进版本库的模板见 .env.example）
        2. .env.local   —— 本机/本服务器专属差异（已在 .gitignore，绝不提交）
        3. 环境变量      —— 最高优先级（systemd Environment / shell export）

    这样本机与服务器只需各自维护一份很小的 .env.local，
    公共配置只写一遍，避免两边 .env 长期漂移。
    """

    model_config = SettingsConfigDict(
        env_prefix="VIDLEARN_",
        env_file=(".env", ".env.local"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "VidLearn AI"
    env: Literal["dev", "prod"] = "dev"

    # 数据根目录
    data_root: Path = Field(default=PROJECT_ROOT / "data")

    # 外部工具
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    yt_dlp_path: str = "yt-dlp"
    # 从浏览器读取 Cookie 传给 yt-dlp（抖音等需要新鲜 Cookie 时用）
    # 取值如 chrome / edge / firefox / brave，留空则不用
    ytdlp_cookies_from_browser: str = ""
    # B站获取通道：
    #   auto  —— 先 yt-dlp，遇到风控(412 等)自动降级 API（推荐，换环境不用改配置）
    #   ytdlp —— 只用 yt-dlp（家庭宽带推荐）
    #   api   —— 只用 API（机房 IP 被网页端风控时推荐）
    bili_transport: str = "auto"
    # API 通道首选画质（qn 编码）：80=1080P, 64=720P, 32=480P, 16=360P
    bili_api_quality: int = 80
    # 抖音：优先用浏览器解析通道（免 Cookie；需 playwright + 本机 Chrome/Edge）
    douyin_use_browser: bool = True
    douyin_browser_path: str = ""     # 空=自动探测；也可指定 chrome/edge 可执行路径
    # 抖音 CDP：采集 Cookie 的浏览器调试端口（9222 常被占用，默认 9333）
    douyin_cdp_port: int = 9333
    # 抖音登录态 profile 目录（空=默认 data/browsers/douyin；扫码登录一次长期复用）
    douyin_profile_dir: str = ""

    # ASR
    asr_model: str = "small"
    asr_model_dir: str = ""          # 若指定，则直接作为本地模型目录（优先于 asr_model）
    asr_device: str = "cpu"
    asr_compute_type: str = "int8"
    asr_segment_sec: int = 30
    asr_overlap_sec: int = 2

    # 媒体
    max_upload_mb: int = 4096
    max_duration_min: int = 240

    # 下载：并发与单次超时（批量导入排队串行，避免多路抢带宽 + 900s 硬超时死循环）
    download_concurrency: int = 1
    download_timeout_sec: int = 3600
    download_stall_timeout_sec: int = 120   # 下载“无字节增长”多久判为假死并重连

    # 自动富化：导入/导出时自动校准字幕 + 生成 AI 总结（免手动点击）
    enrich_on_import: bool = True
    enrich_on_export: bool = True
    enrich_concurrency: int = 1             # 同时富化的视频数（1=串行，避免批量导入打爆 LLM）
    # 导出富化的总体超时（秒）：超过即放弃本次富化、照常导出，避免长视频/慢 LLM 挂住请求
    enrich_export_timeout_sec: int = 60

    # 字幕安全阈值（S0 实测：末条不得超过视频时长 + 容差）
    subtitle_duration_tolerance_ms: int = 2000
    # 字幕重取轮数：B站 每次返回的字幕分片随机，需要多轮取样挑最完整的
    subtitle_refetch_attempts: int = 5

    # 云端 LLM（仅文本；密钥从环境变量 VIDLEARN_LLM_API_KEY 读取，不入仓库）
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_api_key: str = ""
    llm_model: str = "deepseek-chat"

    # Web Push（VAPID）：任务完成通知
    vapid_public_key: str = ""
    vapid_private_key: str = ""
    vapid_subject: str = "mailto:admin@example.com"

    @field_validator("data_root")
    @classmethod
    def _abs(cls, v: Path) -> Path:
        return Path(v).expanduser().resolve()

    @property
    def media(self) -> MediaDirs:
        return MediaDirs.under(self.data_root)


def load_settings() -> Settings:
    return Settings()


def check_environment(settings: Settings) -> dict:
    """S1-01 环境自检：返回检查项与结果，不抛异常。"""
    checks: list[dict] = []

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "ok": ok, "detail": detail})

    import sys

    add("python>=3.12,<3.13", (3, 12) <= sys.version_info[:2] < (3, 13), sys.version.split()[0])

    for tool, attr in (("ffmpeg", "ffmpeg_path"), ("ffprobe", "ffprobe_path"), ("yt-dlp", "yt_dlp_path")):
        path = getattr(settings, attr)
        resolved = shutil.which(path) or (path if Path(path).exists() else None)
        add(tool, bool(resolved), str(resolved or "NOT FOUND"))

    add("data_root_writable", True if _ensure_writable(settings.data_root) else False,
        str(settings.data_root))
    return {"ok": all(c["ok"] for c in checks), "checks": checks}


def _ensure_writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False
