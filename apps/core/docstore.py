"""文档入库（供文档上传与远程文章导入复用）。

条目主体复用 `videos(platform='document')`，正文与明细存 `documents` 表。
与 `api_s11_docs` 的上传导入保持同一套数据结构，便于前端统一阅读/摘要/问答。
"""
from __future__ import annotations

import hashlib
import re
import uuid
from pathlib import Path

from apps.storage import DocumentRepo, VideoRepo


def _safe_name(name: str) -> str:
    n = re.sub(r"[^\w.\-\u4e00-\u9fff]+", "_", (name or "document").strip())
    return (n or "document")[:60]


def import_text_document(db, documents_dir: str | Path, *, title: str, content: str,
                         source_url: str | None = None, platform_video_id: str,
                         author: str | None = None, fmt: str = "markdown") -> dict:
    """把一段已就绪的纯文本/Markdown 落成文档条目，返回 video 行。

    - 按 `(platform='document', platform_video_id)` 去重：已存在则覆盖正文，不重复建条目；
    - 内容 sha256 一并落库，供校验/去重检索。
    """
    text = content or ""
    data = text.encode("utf-8")
    sha = hashlib.sha256(data).hexdigest()

    d = Path(documents_dir)
    d.mkdir(parents=True, exist_ok=True)

    vrepo = VideoRepo(db)
    existing = db.execute(
        "SELECT * FROM videos WHERE platform='document' AND platform_video_id=?",
        (platform_video_id,)).fetchone()
    if existing is not None:
        video = vrepo.upsert(platform="document", platform_video_id=platform_video_id,
                             title=title, author=author, duration_ms=0,
                             source_url=source_url)
        old = DocumentRepo(db).get(video["id"])
        dest = Path(old["source_path"]) if old and old.get("source_path") else (
            d / f"{uuid.uuid4().hex[:10]}_{_safe_name(title)}.md")
    else:
        video = vrepo.upsert(platform="document", platform_video_id=platform_video_id,
                             title=title, author=author, duration_ms=0,
                             source_url=source_url)
        dest = d / f"{uuid.uuid4().hex[:10]}_{_safe_name(title)}.md"

    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(text, encoding="utf-8")

    DocumentRepo(db).upsert(
        video_id=video["id"], format=fmt, source_path=str(dest),
        size_bytes=len(data), sha256=sha, char_count=len(text), content=text)
    vrepo.update_status(video["id"], media_status="uploaded", content_scope="full")
    return video
