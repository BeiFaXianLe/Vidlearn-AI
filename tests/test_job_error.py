"""任务失败原因可见性测试（诊断能力回归）。

覆盖：
- AcquireError 结构化输出（code/title/message/hint/detail/retryable）
- 错误码元数据表完整性
- JobStore.fail 统一失败写入（自动补 stage/at/retryable/title/hint）
- 原始输出脱敏（Cookie 值不得泄露到前端可见字段）
- 服务重启中断任务的错误结构化
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from apps.adapters._util import tail
from apps.adapters.base import ERROR_META, AcquireError, ErrorCode, error_meta
from apps.core.credentials import redact
from apps.core.jobs import JobStore


# ---------- AcquireError 结构化 ----------
def test_acquire_error_to_error_fields():
    e = AcquireError(ErrorCode.NETWORK, "网络错误", retryable=True, detail="ERROR: reset by peer")
    d = e.to_error()
    assert d["code"] == "network"
    assert d["message"] == "网络错误"
    assert d["title"] == ERROR_META["network"]["title"]
    assert d["hint"] == ERROR_META["network"]["hint"]
    assert d["retryable"] is True
    assert d["detail"] == "ERROR: reset by peer"


def test_acquire_error_without_detail_omits_field():
    e = AcquireError(ErrorCode.NEED_LOGIN, "需要登录态")
    d = e.to_error()
    assert "detail" not in d          # 无原始输出时不塞空字段
    assert d["retryable"] is False


def test_acquire_error_backward_compatible_positional_args():
    """老调用形式 AcquireError(code, msg) / (code, msg, retryable=True) 必须继续可用。"""
    e = AcquireError(ErrorCode.BLOCKED, "风控", retryable=True)
    assert e.code == ErrorCode.BLOCKED and e.message == "风控"
    assert e.retryable is True and e.detail is None


def test_all_error_codes_have_meta():
    for code in ErrorCode:
        meta = error_meta(code.value)
        assert meta["title"], code
        assert meta["hint"], code


def test_unknown_code_falls_back():
    meta = error_meta("some_new_code")
    assert meta["title"] and meta["hint"]
    assert meta == error_meta(None)


# ---------- 原始输出脱敏 ----------
def test_tail_truncates_and_redacts():
    raw = "ERROR: something failed\nCookie: SESSDATA=abcdef123456; ttwid=zzz999\n"
    t = tail(raw)
    assert "abcdef123456" not in t
    assert "zzz999" not in t
    assert "ERROR: something failed" in t


def test_tail_keeps_tail_of_long_output():
    t = tail("x" * 5000 + "FINAL ERROR LINE", limit=100)
    assert t.startswith("…")
    assert "FINAL ERROR LINE" in t
    assert len(t) <= 101


def test_tail_empty_returns_none():
    assert tail("") is None
    assert tail(None) is None
    assert tail("   \n ") is None


def test_redact_covers_known_keys():
    s = redact("SESSDATA=secret1; bili_jct=secret2; msToken=secret3")
    assert "secret1" not in s and "secret2" not in s and "secret3" not in s


# ---------- B站错误分类（诊断信息可见性回归） ----------
def test_classify_keeps_raw_detail():
    from apps.adapters.bilibili import BilibiliAdapter
    a = BilibiliAdapter()
    e = a._classify("ERROR: Connection reset by peer timeout", "")
    assert e.code == ErrorCode.NETWORK
    assert e.detail and "Connection reset" in e.detail


def test_classify_deleted_video_is_not_authorized():
    """yt-dlp 的 deleted or geo-restricted 不能落到 internal。"""
    from apps.adapters.bilibili import BilibiliAdapter
    a = BilibiliAdapter()
    e = a._classify("ERROR: [BiliBili] 1xxx: This video may be deleted or geo-restricted.", "")
    assert e.code == ErrorCode.NOT_AUTHORIZED
    assert e.retryable is False
    assert e.detail


def test_classify_extractor_error_is_format_changed():
    from apps.adapters.bilibili import BilibiliAdapter
    a = BilibiliAdapter()
    e = a._classify("ERROR: 1yyy: An extractor error has occurred. (caused by KeyError('bvid'))", "")
    assert e.code == ErrorCode.FORMAT_CHANGED
    assert e.retryable is True


# ---------- JobStore.fail ----------
def test_jobstore_fail_fills_stage_and_meta():
    js = JobStore()
    jid = js.create(stage="下载媒体")
    js.fail(jid, {"code": "timeout", "message": "下载超时", "detail": "partial"})
    j = js.get(jid)
    assert j["status"] == "error" and j["stage"] == "失败"
    err = j["error"]
    assert err["stage"] == "下载媒体"        # 自动补失败阶段
    assert err["at"]                       # 自动补时间
    assert err["retryable"] is True
    assert err["title"] == ERROR_META["timeout"]["title"]
    assert err["hint"] == ERROR_META["timeout"]["hint"]
    assert err["detail"] == "partial"


def test_jobstore_fail_keeps_explicit_values():
    js = JobStore()
    jid = js.create(stage="解析链接/文件")
    js.fail(jid, {"code": "internal", "message": "boom", "stage": "自定义阶段",
                  "retryable": False, "title": "自定义标题", "hint": "自定义建议"})
    err = js.get(jid)["error"]
    assert err["stage"] == "自定义阶段"
    assert err["retryable"] is False
    assert err["title"] == "自定义标题"
    assert err["hint"] == "自定义建议"


def test_jobstore_fail_unknown_job_is_noop():
    js = JobStore()
    js.fail("not-exist", {"code": "internal", "message": "x"})   # 不抛异常


def test_jobstore_fail_message_always_present():
    """旧前端只读 message，必须保证它存在且可读。"""
    js = JobStore()
    jid = js.create()
    js.fail(jid, {"code": "network", "message": "网络错误"})
    assert js.get(jid)["error"]["message"] == "网络错误"


# ---------- 重启中断任务 ----------
def test_interrupted_job_has_structured_error(tmp_path):
    import json
    import sqlite3

    db = tmp_path / "j.db"
    conn = sqlite3.connect(db, check_same_thread=False)
    conn.execute("CREATE TABLE jobs(id TEXT PRIMARY KEY, data TEXT, created_at TEXT, updated_at TEXT)")
    running = {"id": "abc", "status": "running", "stage": "下载媒体", "progress": 30,
               "result": None, "error": None, "control": "running", "payload": {},
               "created_at": "2026-01-01T00:00:00+00:00"}
    conn.execute("INSERT INTO jobs(id,data,created_at,updated_at) VALUES(?,?,?,?)",
                 ("abc", json.dumps(running), running["created_at"], running["created_at"]))
    conn.commit()

    js = JobStore(conn=conn)
    j = js.get("abc")
    assert j["status"] == "error"
    err = j["error"]
    assert err["code"] == "interrupted"
    assert err["title"] and err["message"] and err["hint"]
    assert err["stage"] == "下载媒体"   # 记录中断前阶段，而不是被改写的「已中断」
    assert err["retryable"] is True
    assert err["at"]
    conn.close()
