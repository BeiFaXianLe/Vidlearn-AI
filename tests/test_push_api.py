"""Web Push API 测试：public-key / subscribe / unsubscribe / 失效订阅清理。"""
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from fastapi.testclient import TestClient


def _client(tmp_path, monkeypatch, pub="PUBKEY", priv="PRIVKEY"):
    import importlib
    import apps.main as main_mod

    monkeypatch.setenv("VIDLEARN_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("VIDLEARN_VAPID_PUBLIC_KEY", pub)
    monkeypatch.setenv("VIDLEARN_VAPID_PRIVATE_KEY", priv)
    monkeypatch.delenv("VIDLEARN_AUTH_USER", raising=False)
    monkeypatch.delenv("VIDLEARN_AUTH_PASS", raising=False)
    importlib.reload(main_mod)
    return TestClient(main_mod.app)


def test_public_key_endpoint(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch, pub="MY_PUB") as c:
        r = c.get("/api/push/public-key")
        assert r.status_code == 200
        assert r.json()["publicKey"] == "MY_PUB"


def test_subscribe_then_count(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as c:
        r = c.post("/api/push/subscribe", json={
            "endpoint": "https://e/1", "keys": {"p256dh": "k", "auth": "a"}})
        assert r.status_code == 200 and r.json()["ok"] is True
        assert c.app.state.push.count() == 1


def test_subscribe_idempotent_no_duplicate(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as c:
        body = {"endpoint": "https://e/1", "keys": {"p256dh": "k", "auth": "a"}}
        c.post("/api/push/subscribe", json=body)
        c.post("/api/push/subscribe", json=body)
        assert c.app.state.push.count() == 1


def test_unsubscribe(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as c:
        c.post("/api/push/subscribe", json={
            "endpoint": "https://e/1", "keys": {"p256dh": "k", "auth": "a"}})
        r = c.request("DELETE", "/api/push/unsubscribe", json={"endpoint": "https://e/1"})
        assert r.status_code == 200
        assert c.app.state.push.count() == 0


def test_notify_task_prunes_410(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as c:
        c.post("/api/push/subscribe", json={
            "endpoint": "https://e/gone", "keys": {"p256dh": "k", "auth": "a"}})

        class _Resp:
            status_code = 410

        class _WebPushException(Exception):
            def __init__(self, *a, **k):
                self.response = _Resp()

        def _raise(*a, **k):
            raise _WebPushException()

        fake = types.SimpleNamespace(webpush=_raise, WebPushException=_WebPushException)
        monkeypatch.setitem(sys.modules, "pywebpush", fake)

        sent = c.app.state.push.notify_task({"status": "done", "title": "t", "video_id": "v"})
        assert sent == 0
        assert c.app.state.push.count() == 0   # 410 订阅被清理
