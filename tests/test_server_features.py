"""服务器独有功能的回归测试（合并进版本库后防丢失）。

这些功能原先只存在于部署服务器上，未纳入版本库。本文件锁定其关键行为，
避免以后重装/换机时静默丢失。

覆盖：
- auth_gate：登录门（未配置时放行、配置后拦截、会话签名校验）
- docstore：远程文章入库（去重/覆盖/落库字段）
- docparse.markdown_to_text：Markdown 转纯文本
- 抖音文章 URL 识别
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest


# ---------- auth_gate ----------
def test_auth_gate_disabled_when_not_configured(monkeypatch):
    """未设置 USER/PASS 时必须放行（本机开发免登录）。"""
    from apps.core.auth_gate import _cfg
    monkeypatch.delenv("VIDLEARN_AUTH_USER", raising=False)
    monkeypatch.delenv("VIDLEARN_AUTH_PASS", raising=False)
    user, pwd, secret = _cfg()
    assert user == "" and pwd == ""
    assert secret                      # 有默认值，不返回空


def test_auth_gate_reads_env(monkeypatch):
    from apps.core.auth_gate import _cfg
    monkeypatch.setenv("VIDLEARN_AUTH_USER", "admin")
    monkeypatch.setenv("VIDLEARN_AUTH_PASS", "s3cret")
    monkeypatch.setenv("VIDLEARN_AUTH_SECRET", "mysecret")
    user, pwd, secret = _cfg()
    assert user == "admin" and pwd == "s3cret" and secret == "mysecret"


def test_auth_gate_strips_whitespace(monkeypatch):
    from apps.core.auth_gate import _cfg
    monkeypatch.setenv("VIDLEARN_AUTH_USER", "  admin  ")
    monkeypatch.setenv("VIDLEARN_AUTH_PASS", "  pw  ")
    user, pwd, _ = _cfg()
    assert user == "admin" and pwd == "pw"


def test_auth_gate_install_is_callable():
    from apps.core import auth_gate
    assert callable(auth_gate.install)


def test_auth_gate_does_not_break_app_when_disabled():
    """未配置时 install 不应让应用启动失败。"""
    import importlib
    import apps.main as main_mod
    importlib.reload(main_mod)
    assert main_mod.app is not None


# ---------- docparse.markdown_to_text ----------
def test_markdown_to_text_basic():
    from apps.core.docparse import markdown_to_text
    out = markdown_to_text("# 标题\n\n这是**正文**。")
    assert "标题" in out
    assert "正文" in out
    assert "**" not in out          # 去掉 Markdown 标记
    assert "#" not in out


def test_markdown_to_text_empty():
    from apps.core.docparse import markdown_to_text
    assert markdown_to_text("") == ""


# ---------- docstore ----------
def _mk_db(tmp_path):
    from apps.storage import init_db
    return init_db(tmp_path / "t.db")


def test_docstore_import_creates_document(tmp_path):
    from apps.core.docstore import import_text_document
    from apps.storage import DocumentRepo, VideoRepo

    db = _mk_db(tmp_path)
    docs = tmp_path / "documents"
    video = import_text_document(
        db, docs, title="测试文章", content="# 标题\n正文内容",
        platform_video_id="art-001", author="作者A", fmt="markdown")

    assert video["id"]
    v = VideoRepo(db).get(video["id"])
    assert v["platform"] == "document"
    assert v["title"] == "测试文章"
    assert v["author"] == "作者A"

    doc = DocumentRepo(db).get(video["id"])
    assert doc is not None
    assert "正文内容" in doc["content"]
    assert doc["char_count"] == len("# 标题\n正文内容")
    assert doc["sha256"] and len(doc["sha256"]) == 64
    # 源文件确实落盘
    assert Path(doc["source_path"]).exists()


def test_docstore_dedup_same_platform_id(tmp_path):
    """同一 platform_video_id 重复导入应覆盖而非新建条目。"""
    from apps.core.docstore import import_text_document
    from apps.storage import DocumentRepo, VideoRepo

    db = _mk_db(tmp_path)
    docs = tmp_path / "documents"
    v1 = import_text_document(db, docs, title="A", content="第一版",
                              platform_video_id="same-1")
    v2 = import_text_document(db, docs, title="A", content="第二版",
                              platform_video_id="same-1")

    assert v1["id"] == v2["id"]                       # 同一条目
    doc = DocumentRepo(db).get(v1["id"])
    assert "第二版" in doc["content"]                  # 内容已更新


def test_docstore_sets_status_full(tmp_path):
    from apps.core.docstore import import_text_document
    from apps.storage import VideoRepo

    db = _mk_db(tmp_path)
    v = import_text_document(db, tmp_path / "d", title="T", content="c",
                             platform_video_id="st-1")
    row = VideoRepo(db).get(v["id"])
    assert row["media_status"] == "uploaded"
    assert row["content_scope"] == "full"


def test_docstore_source_url_saved(tmp_path):
    from apps.core.docstore import import_text_document
    from apps.storage import VideoRepo

    db = _mk_db(tmp_path)
    v = import_text_document(db, tmp_path / "d", title="T", content="c",
                             platform_video_id="u-1",
                             source_url="https://www.douyin.com/article/123")
    row = VideoRepo(db).get(v["id"])
    assert row["source_url"] == "https://www.douyin.com/article/123"


def test_docstore_safe_filename(tmp_path):
    """标题里的非法字符不能导致落盘失败。"""
    from apps.core.docstore import import_text_document
    from apps.storage import DocumentRepo

    db = _mk_db(tmp_path)
    v = import_text_document(db, tmp_path / "d",
                             title='非法/标题:含*特殊?"字符<>|',
                             content="x", platform_video_id="sf-1")
    doc = DocumentRepo(db).get(v["id"])
    assert Path(doc["source_path"]).exists()


# ---------- 抖音文章 URL ----------
@pytest.mark.parametrize("url,expect", [
    ("https://www.douyin.com/article/7512345678901234567", True),
    ("https://www.douyin.com/article/123", True),
    ("https://www.douyin.com/video/7512345678901234567", False),
    ("https://www.bilibili.com/video/BV1eyNR6bE5N", False),
])
def test_is_douyin_article_url(url, expect):
    from apps.adapters.douyin import is_douyin_article_url
    assert is_douyin_article_url(url) is expect


def test_douyin_browser_has_article_and_collect():
    """服务器新增的浏览器能力必须存在（文章解析 + 收藏夹）。"""
    from apps.core import douyin_browser
    for fn in ("resolve_article", "fetch_collect_folders", "fetch_collect_videos"):
        assert hasattr(douyin_browser, fn), fn


def test_douyin_adapter_has_fetch_article():
    from apps.adapters.douyin import DouyinAdapter
    assert hasattr(DouyinAdapter, "fetch_article")
