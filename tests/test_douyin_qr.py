"""抖音扫码登录 API 测试（monkeypatch 掉真实浏览器会话）。"""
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


def test_available_without_system_chrome(monkeypatch):
    """服务器没有系统 Chrome 时，Playwright 自带 Chromium 仍应视为可用。"""
    import apps.core.douyin_qr as dq
    from apps.core import douyin_browser

    pytest.importorskip("playwright.sync_api")
    monkeypatch.setattr(douyin_browser, "find_chrome", lambda: None)
    assert dq._available() is True


def test_unavailable_without_playwright(monkeypatch):
    """Playwright 不可导入时仍判为不可用。"""
    import apps.core.douyin_qr as dq

    monkeypatch.setitem(sys.modules, "playwright", None)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
    assert dq._available() is False


def test_qr_returns_session_and_image(tmp_path, monkeypatch):
    import apps.core.douyin_qr as dq

    def fake_start(profile_dir):
        return {"session": "S1", "image_data_url": "data:image/png;base64,AAAA"}

    monkeypatch.setattr(dq, "start", fake_start)
    with _client(tmp_path, monkeypatch) as c:
        r = c.post("/api/login/douyin/qr")
        assert r.status_code == 200
        data = r.json()
        assert data["ok"] and data["session"] == "S1"
        assert data["image_data_url"].startswith("data:image/png;base64,")


def test_qr_no_browser(tmp_path, monkeypatch):
    import apps.core.douyin_qr as dq

    def fake_start(profile_dir):
        raise dq.DouyinQRUnavailable("服务器无可用的 Chromium 浏览器")

    monkeypatch.setattr(dq, "start", fake_start)
    with _client(tmp_path, monkeypatch) as c:
        r = c.post("/api/login/douyin/qr")
        data = r.json()
        assert data["ok"] is False and data["code"] == "no_browser"


def test_status_success_saves_cookie(tmp_path, monkeypatch):
    import apps.core.douyin_qr as dq

    def fake_status(sid):
        return {"status": "success", "message": "ok", "cookie": "ttwid=1; sessionid=2"}

    monkeypatch.setattr(dq, "status", fake_status)
    with _client(tmp_path, monkeypatch) as c:
        r = c.get("/api/login/douyin/qr/status?session=S1")
        assert r.status_code == 200
        assert r.json()["status"] == "success"
        from apps.core.credentials import FileCredentialProvider
        prov = FileCredentialProvider(c.app.state.settings.data_root / "credentials")
        assert prov.status("douyin") == "valid"


def test_cancel(tmp_path, monkeypatch):
    import apps.core.douyin_qr as dq

    called = {}
    monkeypatch.setattr(dq, "cancel", lambda sid: called.update(sid=sid))
    with _client(tmp_path, monkeypatch) as c:
        r = c.post("/api/login/douyin/qr/cancel?session=S1")
        assert r.status_code == 200 and r.json()["ok"] is True
        assert called.get("sid") == "S1"
