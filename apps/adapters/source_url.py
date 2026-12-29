"""来源链接解析与规范化（分享文案 → 干净的规范 URL）。

粘贴自 B站 / 抖音 App 的分享文案常带标题、说明与追踪参数：
- B站：``【标题】 https://www.bilibili.com/video/BV.../?share_source=copy_web&vd_source=...``
- 抖音：``复制打开抖音，看看作品 https://v.douyin.com/xxx/，复制此链接``

所有入口（resolve_adapter / 各适配器 / 探测 / 导入 / 批量 / 重新导入）都只依赖
本模块，不再各自写正则：
1. ``extract_url``：从任意文本里取出第一个 http(s) 链接并去掉句子标点；
2. ``normalize_source``：按平台收成规范地址（去追踪参数），本地路径与纯 BV 原样返回。
"""
from __future__ import annotations

import re
from typing import Annotated
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import BeforeValidator

BV_RE = re.compile(r"(BV[0-9A-Za-z]{10})")
# 只接受 URL 中合法的 ASCII 字符：遇到空白、引号、中文标点或中文说明即截断。
URL_RE = re.compile(r"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&()*+,;=%]+", re.I)

# 链接末尾常粘连的英文句读（中文标点不在 URL_RE 字符集里，天然截断）。
_TRAILING_PUNCT = ".,;:!?)]}>"

_BILI_DOMAINS = ("bilibili.com", "b23.tv", "bili2233.cn")
_BILI_SHORT_DOMAINS = ("b23.tv", "bili2233.cn")
_DOUYIN_DOMAINS = ("douyin.com", "iesdouyin.com")
_DOUYIN_CANONICAL_PATH_RE = re.compile(r"^/(video|article|note)/(\d+)/?$", re.I)
_DOUYIN_ARTICLE_URL_RE = re.compile(r"douyin\.com/article/\d+", re.I)


def _host_of(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _host_in(host: str, domains: tuple[str, ...]) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def extract_url(text: str) -> str | None:
    """从任意文本中提取第一个 http(s) 链接；没有则返回 None。"""
    if not text:
        return None
    m = URL_RE.search(text)
    if not m:
        return None
    return m.group(0).rstrip(_TRAILING_PUNCT)


def _canonical_bilibili(url: str) -> str:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if _host_in(host, _BILI_SHORT_DOMAINS):
        # 短链保留路径（解析重定向在后端进行），只去掉追踪参数与片段
        return urlunsplit((parts.scheme or "https", parts.netloc, parts.path or "/", "", ""))
    bv = BV_RE.search(parts.path)
    if bv:
        # 规范视频地址；多 P 视频保留 p，其余追踪参数（share_source / vd_source 等）丢弃
        params = dict(parse_qsl(parts.query, keep_blank_values=True))
        p = params.get("p")
        query = urlencode({"p": p}) if p and p.isdigit() and p != "1" else ""
        return urlunsplit(("https", "www.bilibili.com", f"/video/{bv.group(1)}", query, ""))
    return url


def _canonical_douyin(url: str) -> str:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    path = parts.path or "/"
    if host == "v.douyin.com" or host.endswith(".v.douyin.com"):
        return urlunsplit((parts.scheme or "https", parts.netloc, path, "", ""))
    if _DOUYIN_CANONICAL_PATH_RE.match(path):
        return urlunsplit((parts.scheme or "https", parts.netloc, path, "", ""))
    if host.endswith("iesdouyin.com"):
        # 分享页（/share/video/{id}）去掉 region / mid 等追踪参数
        return urlunsplit((parts.scheme or "https", parts.netloc, path, "", ""))
    return url


def normalize_source(source: str) -> str:
    """把粘贴的分享文案收成干净、规范的来源地址。

    - 含 B站 / 抖音链接：提取链接、去尾部标点、去追踪参数；
    - 其它 URL：仅提取链接、去尾部标点；
    - 本地路径 / 纯 BV 号 / 无链接文本：仅去首尾空白，原样返回。
    """
    s = (source or "").strip()
    url = extract_url(s)
    if not url:
        return s
    host = _host_of(url)
    if _host_in(host, _BILI_DOMAINS):
        return _canonical_bilibili(url)
    if _host_in(host, _DOUYIN_DOMAINS):
        return _canonical_douyin(url)
    return url


def detect_platform(source: str) -> str | None:
    """按规范化后的来源判定平台：bilibili / douyin / None。"""
    s = (source or "").strip()
    if not s:
        return None
    url = extract_url(s)
    if url:
        host = _host_of(url)
        if _host_in(host, _BILI_DOMAINS):
            return "bilibili"
        if _host_in(host, _DOUYIN_DOMAINS):
            return "douyin"
        return None
    # 非 URL：沿用纯 BV 号兼容（BV 开头，或含 /video/BV 片段）。
    # 不用 BV_RE.search(s)：否则本地文件路径里出现 BV 字样会被误判成 B站。
    if s.upper().startswith("BV") or "/video/BV" in s:
        return "bilibili"
    return None


def is_douyin_article_url(source: str) -> bool:
    """判断是否为抖音文章（图文/长文）链接，支持分享文案包裹。"""
    return bool(_DOUYIN_ARTICLE_URL_RE.search(normalize_source(source)))


def _normalize_for_model(value):
    return normalize_source(value) if isinstance(value, str) else value


# 给 Pydantic 请求模型用的字段类型：进 HTTP 边界即统一规范化。
NormalizedSource = Annotated[str, BeforeValidator(_normalize_for_model)]


__all__ = [
    "BV_RE", "URL_RE", "NormalizedSource",
    "extract_url", "normalize_source", "detect_platform", "is_douyin_article_url",
]
