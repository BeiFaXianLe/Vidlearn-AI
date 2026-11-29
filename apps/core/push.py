"""Web Push 服务：订阅管理 + 任务完成通知。

- 订阅落 SQLite `push_subscriptions` 表（endpoint 唯一）。
- 发送用 pywebpush（延迟导入，避免未安装时影响启动/测试）。
- 410/404（订阅失效）自动清理该订阅；其余异常跳过，绝不影响任务本身。
"""
from __future__ import annotations

import json
import uuid
from typing import Any


class PushService:
    def __init__(self, db, db_lock, public_key: str = "",
                 private_key: str = "", subject: str = "mailto:admin@example.com") -> None:
        self._db = db
        self._lock = db_lock
        self.public_key = public_key or ""
        self._private_key = private_key or ""
        self.subject = subject or "mailto:admin@example.com"

    def subscribe(self, endpoint: str, p256dh: str, auth: str, ua: str = "") -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO push_subscriptions(id, endpoint, p256dh, auth, ua) VALUES(?,?,?,?,?) "
                "ON CONFLICT(endpoint) DO UPDATE SET "
                "p256dh=excluded.p256dh, auth=excluded.auth, ua=excluded.ua",
                (uuid.uuid4().hex, endpoint, p256dh, auth, ua or ""),
            )
            self._db.commit()

    def unsubscribe(self, endpoint: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM push_subscriptions WHERE endpoint=?", (endpoint,))
            self._db.commit()

    def count(self) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(*) c FROM push_subscriptions").fetchone()["c"]

    def _all(self) -> list[Any]:
        with self._lock:
            return list(self._db.execute(
                "SELECT endpoint, p256dh, auth FROM push_subscriptions").fetchall())

    def notify_task(self, job: dict) -> int:
        """向所有订阅推送「任务完成/失败」。返回成功条数；失效订阅被清理。"""
        if not (self._private_key and self.public_key):
            return 0
        try:
            from pywebpush import webpush, WebPushException  # 延迟导入
        except Exception:
            return 0
        status = job.get("status")
        title = job.get("title") or "视频任务"
        body = "任务已完成" if status == "done" else "任务失败"
        payload = json.dumps({
            "title": "VidLearn AI",
            "body": f"{title} · {body}",
            "videoId": job.get("video_id") or None,
            "url": "/",
        }, ensure_ascii=False)
        sent = 0
        for s in self._all():
            sub = {"endpoint": s["endpoint"],
                   "keys": {"p256dh": s["p256dh"], "auth": s["auth"]}}
            try:
                webpush(sub, data=payload, vapid_private_key=self._private_key,
                        vapid_claims={"sub": self.subject})
                sent += 1
            except WebPushException as e:  # noqa: PERF203
                code = getattr(getattr(e, "response", None), "status_code", None)
                if code in (404, 410):
                    self.unsubscribe(s["endpoint"])
            except Exception:
                pass
        return sent
