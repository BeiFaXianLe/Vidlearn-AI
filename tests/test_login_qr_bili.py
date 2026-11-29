"""B站扫码登录 API 测试（monkeypatch 掉真实 B站请求）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from fastapi.testclient import TestClient


def _client(tmp_path, monkeypatch):
    import importlib
    import apps.main as main_mod

    monkeypatch.setenv("VIDLEARN_DATA_ROOT", str(tmp_path))
    monkeypatch.delenv("VIDLEARN_AUTH_USER", raising=False)
    monkeypatch.delenv("VIDLEARN_AUTH_PASS", raising=False)
    importlib.reload(main_mod)
    return TestClient(main_mod.app)


def test_generate_returns_key_and_image(tmp_path, monkeypatch):
    import apps.api_login_qr as qr

    async def fake_gen():
        return {"ok": True, "key": "KEY123", "url": "https://passport.bilibili.com/q?x=1"}

    monkeypatch.setattr(qr, "generate_qr", fake_gen)
    with _client(tmp_path, monkeypatch) as c:
        r = c.get("/api/login/bilibili/qr")
        assert r.status_code == 200
        data = r.json()
        assert data["ok"] and data["key"] == "KEY123"
        assert data["image_data_url"].startswith("data:image/svg+xml;base64,")


def test_status_success_saves_cookie(tmp_path, monkeypatch):
    import apps.api_login_qr as qr

    async def fake_poll(key):
        return {"status": "success", "message": "ok", "cookie": "SESSDATA=abc; bili_jct=def"}

    monkeypatch.setattr(qr, "poll_qr", fake_poll)
    with _client(tmp_path, monkeypatch) as c:
        r = c.get("/api/login/bilibili/qr/status?key=KEY")
        assert r.status_code == 200
        assert r.json()["status"] == "success"
        from apps.core.credentials import FileCredentialProvider
        prov = FileCredentialProvider(c.app.state.settings.data_root / "credentials")
        assert prov.status("bilibili") == "valid"


def test_status_expired(tmp_path, monkeypatch):
    import apps.api_login_qr as qr

    async def fake_poll(key):
        return {"status": "expired", "message": "过期", "cookie": None}

    monkeypatch.setattr(qr, "poll_qr", fake_poll)
    with _client(tmp_path, monkeypatch) as c:
        r = c.get("/api/login/bilibili/qr/status?key=KEY")
        assert r.status_code == 200
        assert r.json()["status"] == "expired"
