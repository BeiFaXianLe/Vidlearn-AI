"""PWA 静态资源托管与鉴权豁免测试。

覆盖：
- /manifest.webmanifest 正确以 application/manifest+json 返回
- /sw.js 带 Service-Worker-Allowed: / 头
- 开启登录门后，manifest/sw 仍可免鉴权访问，而 API 仍需登录
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def web_dist(tmp_path):
    d = tmp_path / "webdist"
    (d / "icons").mkdir(parents=True)
    (d / "manifest.webmanifest").write_text(
        json.dumps({"name": "VidLearn AI", "start_url": "/"}), encoding="utf-8")
    (d / "sw.js").write_text("/* sw */", encoding="utf-8")
    (d / "index.html").write_text("<html>ok</html>", encoding="utf-8")
    (d / "icons" / "icon-192.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    return d


def _client(tmp_path, web_dist, monkeypatch, auth=False):
    import importlib
    import apps.main as main_mod

    monkeypatch.setenv("VIDLEARN_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("VIDLEARN_WEB_DIST", str(web_dist))
    if auth:
        monkeypatch.setenv("VIDLEARN_AUTH_USER", "u")
        monkeypatch.setenv("VIDLEARN_AUTH_PASS", "p")
    else:
        monkeypatch.delenv("VIDLEARN_AUTH_USER", raising=False)
        monkeypatch.delenv("VIDLEARN_AUTH_PASS", raising=False)
    importlib.reload(main_mod)
    return TestClient(main_mod.app)


def test_manifest_served(tmp_path, web_dist, monkeypatch):
    with _client(tmp_path, web_dist, monkeypatch) as c:
        r = c.get("/manifest.webmanifest")
        assert r.status_code == 200
        assert "manifest+json" in r.headers["content-type"]
        assert '"start_url"' in r.text


def test_sw_served_with_scope_header(tmp_path, web_dist, monkeypatch):
    with _client(tmp_path, web_dist, monkeypatch) as c:
        r = c.get("/sw.js")
        assert r.status_code == 200
        assert r.headers.get("service-worker-allowed") == "/"


def test_auth_gate_allows_pwa_assets(tmp_path, web_dist, monkeypatch):
    with _client(tmp_path, web_dist, monkeypatch, auth=True) as c:
        assert c.get("/manifest.webmanifest").status_code == 200
        assert c.get("/sw.js").status_code == 200
        # API 仍然需要登录
        assert c.get("/api/videos").status_code == 401
