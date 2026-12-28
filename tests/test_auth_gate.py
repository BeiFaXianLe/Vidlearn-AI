"""登录门 Cookie 加固测试：按请求协议决定 Secure，SameSite=lax + 30 天有效期。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from fastapi.testclient import TestClient


def _client(tmp_path, monkeypatch):
    import importlib
    import apps.main as main_mod

    monkeypatch.setenv("VIDLEARN_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("VIDLEARN_AUTH_USER", "u")
    monkeypatch.setenv("VIDLEARN_AUTH_PASS", "p")
    monkeypatch.setenv("VIDLEARN_AUTH_SECRET", "s")
    importlib.reload(main_mod)
    return TestClient(main_mod.app)


def test_cookie_secure_and_long_lived(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as c:
        # HTTP 直连（如 8000 端口）不能带 Secure，否则浏览器不会在 HTTP 请求里回传 cookie，
        # 跳转回 / 时会被登录门弹回 /login，表现为「点登录没反应」。
        r = c.post("/login", data={"username": "u", "password": "p"}, follow_redirects=False)
        assert r.status_code in (302, 303)
        sc = r.headers.get("set-cookie", "")
        assert "Secure" not in sc
        assert "Max-Age=2592000" in sc
        assert "samesite=lax" in sc.lower()

        # HTTPS 直连或经 nginx 反代（X-Forwarded-Proto=https）时仍保持 Secure。
        r2 = c.post("/login", data={"username": "u", "password": "p"},
                    headers={"X-Forwarded-Proto": "https"}, follow_redirects=False)
        assert "Secure" in r2.headers.get("set-cookie", "")


def test_login_wrong_password_redirects_error(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as c:
        r = c.post("/login", data={"username": "u", "password": "bad"}, follow_redirects=False)
        assert r.status_code in (302, 303)
        assert "error=1" in r.headers.get("location", "")
