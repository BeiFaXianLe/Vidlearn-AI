"""B站扫码登录 API 测试（monkeypatch 掉真实 B站请求）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
import pytest
from fastapi.testclient import TestClient


def _install_mock_transport(monkeypatch, handler):
    """把 api_login_qr 内建的 httpx.AsyncClient 接到 MockTransport（不发真实网络）。"""
    import apps.api_login_qr as qr

    real_client = httpx.AsyncClient

    def fake_client(*args, **kwargs):
        kwargs.setdefault("transport", httpx.MockTransport(handler))
        return real_client(*args, **kwargs)

    monkeypatch.setattr(qr.httpx, "AsyncClient", fake_client)


def _client(tmp_path, monkeypatch):
    import importlib
    import apps.main as main_mod

    monkeypatch.setenv("VIDLEARN_DATA_ROOT", str(tmp_path))
    monkeypatch.delenv("VIDLEARN_AUTH_USER", raising=False)
    monkeypatch.delenv("VIDLEARN_AUTH_PASS", raising=False)
    importlib.reload(main_mod)
    return TestClient(main_mod.app)


@pytest.mark.asyncio
async def test_generate_qr_sends_browser_ua(monkeypatch):
    """passport 接口对 python-httpx 默认 UA 返回 412 HTML，必须带浏览器 UA。"""
    import apps.api_login_qr as qr

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["ua"] = request.headers.get("user-agent", "")
        seen["url"] = str(request.url)
        return httpx.Response(200, json={
            "code": 0,
            "data": {"qrcode_key": "K1", "url": "https://passport.bilibili.com/q?k=1"},
        })

    _install_mock_transport(monkeypatch, handler)
    r = await qr.generate_qr()
    assert r == {"ok": True, "key": "K1", "url": "https://passport.bilibili.com/q?k=1"}
    assert seen["url"] == qr.GEN_URL
    assert seen["ua"].startswith("Mozilla/5.0")
    assert "python-httpx" not in seen["ua"]


@pytest.mark.asyncio
async def test_poll_qr_sends_browser_ua_and_reads_cookie(monkeypatch):
    """轮询同样需要浏览器 UA，并能从 JSON 成功响应里取出 Cookie。"""
    import apps.api_login_qr as qr

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["ua"] = request.headers.get("user-agent", "")
        seen["url"] = str(request.url)
        return httpx.Response(
            200, json={"code": 0, "data": {"code": 0}},
            headers={"set-cookie": "SESSDATA=sess123; Path=/; Domain=.bilibili.com"})

    _install_mock_transport(monkeypatch, handler)
    r = await qr.poll_qr("KEY1")
    assert r["status"] == "success"
    assert "SESSDATA=sess123" in (r["cookie"] or "")
    assert "qrcode_key=KEY1" in seen["url"]
    assert seen["ua"].startswith("Mozilla/5.0")
    assert "python-httpx" not in seen["ua"]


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
