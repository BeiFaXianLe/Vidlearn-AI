"""JobStore 终态回调测试：done/error 各触发一次，进度更新不触发，异常不影响任务。"""
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from apps.core.jobs import JobStore
from apps.storage import init_db


def _store(tmp_path):
    db = init_db(tmp_path / "t.db")
    return JobStore(conn=db, db_lock=threading.RLock())


def test_hook_called_on_done(tmp_path):
    s = _store(tmp_path)
    calls = []
    s.set_terminal_hook(lambda j: calls.append(j))
    jid = s.create(stage="排队")
    s.update(jid, progress=50)
    assert calls == []
    s.update(jid, status="done", progress=100)
    assert len(calls) == 1 and calls[0]["status"] == "done"
    # 已完成后再更新不应重复触发
    s.update(jid, progress=100)
    assert len(calls) == 1


def test_hook_called_on_fail(tmp_path):
    s = _store(tmp_path)
    calls = []
    s.set_terminal_hook(lambda j: calls.append(j))
    jid = s.create()
    s.fail(jid, {"code": "x", "message": "m"})
    assert len(calls) == 1 and calls[0]["status"] == "error"


def test_hook_not_called_on_progress_only(tmp_path):
    s = _store(tmp_path)
    calls = []
    s.set_terminal_hook(lambda j: calls.append(j))
    jid = s.create()
    s.update(jid, stage="下载", progress=10)
    assert calls == []


def test_hook_exception_does_not_break_update(tmp_path):
    s = _store(tmp_path)

    def boom(j):
        raise RuntimeError("x")

    s.set_terminal_hook(boom)
    jid = s.create()
    s.update(jid, status="done")
    assert s.get(jid)["status"] == "done"
