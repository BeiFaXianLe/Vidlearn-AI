"""后台任务注册表（S3 导入 / S4 ASR 共用）。

前端通过 POST 拿到 task_id，再轮询 GET /api/tasks/{id} 查看阶段与进度。

任务持久化：传入 sqlite 连接后，任务写入 `jobs` 表，服务重启不会丢失；
重启时仍处于 running 的任务会被标记为「已中断」，前端可一键重试。
"""
from __future__ import annotations

import json
import threading
import uuid
from typing import Any


class JobStore:
    def __init__(self, conn=None, db_lock=None) -> None:
        self._jobs: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._conn = conn
        self._db_lock = db_lock or threading.RLock()
        self._terminal_hook = None
        if conn is not None:
            self._load()

    # ---------- 持久化 ----------
    def _persist(self, job: dict) -> None:
        if self._conn is None:
            return
        try:
            with self._db_lock:
                self._conn.execute(
                    "INSERT INTO jobs(id, data, created_at, updated_at) VALUES(?,?,?,?)"
                    " ON CONFLICT(id) DO UPDATE SET data=excluded.data,"
                    " updated_at=excluded.updated_at",
                    (job["id"], json.dumps(job, ensure_ascii=False),
                     job.get("created_at") or _now(), job.get("updated_at") or _now()))
                self._conn.commit()
        except Exception:      # 持久化失败不影响内存中的任务
            pass

    def _load(self) -> None:
        try:
            rows = self._conn.execute("SELECT data FROM jobs ORDER BY created_at").fetchall()
        except Exception:
            return
        with self._lock:
            for r in rows:
                try:
                    raw = r[0] if not isinstance(r, dict) else r["data"]
                    job = json.loads(raw)
                except (ValueError, KeyError, IndexError):
                    continue
                if job.get("status") == "running":
                    # 先记住中断前所在阶段，再改写展示用 stage（否则失败阶段会被覆盖成「已中断」）
                    prev_stage = job.get("stage")
                    job["status"] = "error"
                    job["stage"] = "已中断"
                    job["control"] = "running"
                    job["error"] = {
                        "code": "interrupted",
                        "title": "服务重启导致任务中断",
                        "message": "服务重启导致任务中断，可点击重试",
                        "hint": "点「重试」会用原参数重新执行；已下载的部分会断点续传。",
                        "stage": prev_stage,
                        "retryable": True,
                        "at": _now(),
                    }
                    job["updated_at"] = _now()
                self._jobs[job["id"]] = job
            for job in self._jobs.values():
                self._persist(job)

    # ---------- 公开接口 ----------
    def set_terminal_hook(self, fn) -> None:
        """注册「任务进入终态(done/error)」回调 fn(dict)。每个任务只触发一次。"""
        self._terminal_hook = fn

    def _fire_terminal(self, job: dict) -> None:
        """锁外调用终态回调；回调异常绝不影响任务本身。"""
        hook = self._terminal_hook
        if hook is None:
            return
        try:
            hook(dict(job))
        except Exception:      # 推送等失败不影响任务
            pass

    def create(self, *, stage: str = "排队中", payload: dict | None = None) -> str:
        job_id = uuid.uuid4().hex
        with self._lock:
            job = {"id": job_id, "status": "running", "stage": stage,
                   "progress": 0, "result": None, "error": None,
                   "control": "running", "payload": payload or {},
                   "created_at": _now()}
            self._jobs[job_id] = job
            self._persist(job)
        return job_id

    def fail(self, job_id: str, error: dict, *, stage: str = "失败") -> None:
        """统一写入失败态。

        error 约定字段（只增不改，旧前端仍只读 message）：
            code / title / message / hint / detail / stage / retryable / at

        - 自动补 `stage`（失败发生时所在阶段），方便定位是哪一步挂的；
        - 自动补 `at`（时间戳）与 `retryable` 默认值；
        - 同时把原因写日志，保证即使前端没看到，日志里也能查。
        """
        terminal = None
        with self._lock:
            j = self._jobs.get(job_id)
            if j is None:
                return
            prev_status = j.get("status")
            err = dict(error or {})
            err.setdefault("stage", j.get("stage"))
            err.setdefault("retryable", True)
            err.setdefault("at", _now())
            if not err.get("title"):
                from apps.adapters.base import error_meta
                err["title"] = error_meta(err.get("code")).get("title")
            if not err.get("hint"):
                from apps.adapters.base import error_meta
                err["hint"] = error_meta(err.get("code")).get("hint")
            j["status"] = "error"
            j["stage"] = stage
            j["error"] = err
            j["updated_at"] = _now()
            self._persist(j)
            if prev_status not in ("done", "error"):
                terminal = dict(j)
        try:
            from apps.core.logging_setup import get_logger
            get_logger("jobs").warning(
                "任务失败 id=%s stage=%s code=%s msg=%s detail=%s",
                job_id, err.get("stage"), err.get("code"), err.get("message"),
                (err.get("detail") or "")[:600])
        except Exception:      # 日志失败不影响任务状态
            pass
        if terminal is not None:
            self._fire_terminal(terminal)

    def control(self, job_id: str, action: str) -> dict | None:
        """action: pause | resume | cancel"""
        with self._lock:
            j = self._jobs.get(job_id)
            if j is None:
                return None
            if action == "pause" and j["status"] == "running":
                j["control"] = "paused"
                j["stage"] = "已暂停"
            elif action == "resume" and j["control"] == "paused":
                j["control"] = "running"
                j["stage"] = "恢复中"
            elif action == "cancel":
                j["control"] = "cancelled"
            j["updated_at"] = _now()
            self._persist(j)
            return dict(j)

    def is_cancelled(self, job_id: str) -> bool:
        j = self._jobs.get(job_id)
        return bool(j and j.get("control") == "cancelled")

    def is_paused(self, job_id: str) -> bool:
        j = self._jobs.get(job_id)
        return bool(j and j.get("control") == "paused")

    def update(self, job_id: str, *, _clear: tuple = (), **fields) -> None:
        terminal = None
        with self._lock:
            j = self._jobs.get(job_id)
            if j is None:
                return
            prev_status = j.get("status")
            for k, v in fields.items():
                if v is not None:
                    j[k] = v
            for k in _clear:
                j[k] = None
            j["updated_at"] = _now()
            self._persist(j)
            if j.get("status") in ("done", "error") and prev_status not in ("done", "error"):
                terminal = dict(j)
        if terminal is not None:
            self._fire_terminal(terminal)

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            j = self._jobs.get(job_id)
            return dict(j) if j else None

    def list(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._jobs.values())[-limit:]

    def delete(self, job_id: str) -> bool:
        """删除单个任务（内存 + 持久化）。返回是否删除成功。"""
        with self._lock:
            existed = self._jobs.pop(job_id, None) is not None
            if self._conn is not None:
                try:
                    with self._db_lock:
                        self._conn.execute("DELETE FROM jobs WHERE id=?", (job_id,))
                        self._conn.commit()
                except Exception:
                    pass
            return existed

    def delete_many(self, job_ids: list[str]) -> int:
        """批量删除任务，返回删除数量。"""
        n = 0
        with self._lock:
            for jid in job_ids:
                if self._jobs.pop(jid, None) is not None:
                    n += 1
            if self._conn is not None:
                try:
                    with self._db_lock:
                        self._conn.executemany("DELETE FROM jobs WHERE id=?",
                                               [(jid,) for jid in job_ids])
                        self._conn.commit()
                except Exception:
                    pass
        return n

    def prune(self, keep: int = 100) -> None:
        with self._lock:
            if len(self._jobs) <= keep:
                return
            ids = list(self._jobs.keys())[:-keep]
            for i in ids:
                self._jobs.pop(i, None)
            if self._conn is not None:
                try:
                    with self._db_lock:
                        self._conn.executemany(
                            "DELETE FROM jobs WHERE id=?", [(i,) for i in ids])
                        self._conn.commit()
                except Exception:
                    pass


def _now() -> str:
    import datetime as dt
    return dt.datetime.now(dt.timezone.utc).isoformat()
