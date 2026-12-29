"""Integration tests with disposable packages, credentials and data."""
import json
import shutil
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.api_extensions import router
from apps.core.auth_gate import COOKIE, _token, install
from apps.core.extensions import Registry
from apps.storage import init_db
from apps.storage.repositories import SegmentRepo, SourceCaptionRepo, VideoRepo


@pytest.fixture
def site(tmp_path, monkeypatch):
    packages = tmp_path / "packages"
    packages.mkdir()
    private = tmp_path / "private"
    for name, value in dict(AUTH_USER="local", AUTH_PASS="test", AUTH_SECRET="a" * 40,
                            PLUGIN_DIR=str(packages), PLUGIN_DATA=str(private)).items():
        monkeypatch.setenv("VIDLEARN_" + name, value)
    app = FastAPI()
    app.include_router(router)
    install(app)
    app.state.settings = SimpleNamespace(data_root=tmp_path / "media")
    app.state.db = init_db(tmp_path / "test.db")
    app.state.db_lock = threading.RLock()
    with TestClient(app) as client:
        client.headers.update({"Origin": "http://testserver", "X-VidLearn-Extension": "1"})
        client.cookies.set(COOKIE, _token())
        yield Client(client, packages, private, app.state)
    app.state.db.close()


class Client:
    def __init__(self, client, packages, private, state):
        self.client, self.packages, self.private, self.state = client, packages, private, state

    def add(self, name):
        shutil.copytree(Path(__file__).parents[1] / "extensions" / name, self.packages / name)

    def post(self, operation, **data):
        return self.client.post("/api/extensions/" + operation, json=data)

    def list(self):
        res = self.post("list")
        assert res.status_code == 200, res.text
        assert res.headers["cache-control"] == "no-store"
        return res.json()

    def enable(self, name, *grants):
        result = self.post("configure", id=name, revision=self.list()["revision"],
                           enabled=bool(grants), grants=list(grants))
        assert result.status_code == 200, result.text

    def run(self, name, action, values, video=None):
        res = self.post("run", id=name, action=action, revision=self.list()["revision"],
                        values=values, video_id=video)
        assert res.status_code == 200, res.text
        return res.json()


def test_core_only_and_access(site, monkeypatch):
    assert site.list()["plugins"] == []
    assert not site.private.exists()
    site.client.headers["origin"] = "https://other.example"
    assert site.post("list").status_code == 403
    site.client.headers["origin"] = "http://testserver"
    site.client.cookies.clear()
    assert site.post("list").status_code == 401
    monkeypatch.delenv("VIDLEARN_AUTH_SECRET")
    site.client.cookies.set(COOKIE, _token())
    assert site.post("list").status_code == 403
    monkeypatch.delenv("VIDLEARN_AUTH_USER")
    assert site.post("list").status_code == 403


def test_package_validation(site):
    bad = site.packages / "sample"
    bad.mkdir()
    (bad / "manifest.json").write_text(json.dumps({"host_api": 2}))
    assert site.list()["invalid"] == 1
    assert not site.private.exists()


def test_isolation_reinstall_and_revoke(site):
    site.add("knowledge")
    assert not site.list()["plugins"][0]["enabled"]
    previous = site.list()["revision"]
    assert site.post("configure", revision=previous, id="knowledge", enabled=True,
                     grants=["subtitles"]).status_code == 400
    site.enable("knowledge", "storage")
    assert site.post("configure", revision=previous, id="knowledge", enabled=True,
                     grants=["storage"]).status_code == 409
    marker = "private_marker_191"
    result = site.run("knowledge", "records", {"project": marker})
    assert marker in str(result)
    assert marker not in str(site.list())
    assert marker not in "".join(site.state.db.iterdump())
    site.enable("knowledge")
    assert site.post("run", id="knowledge", action="records", values={},
                     revision=site.list()["revision"]).status_code == 403
    removed = site.packages.parent / "uninstalled"
    (site.packages / "knowledge").rename(removed)
    assert not site.list()["plugins"]
    removed.rename(site.packages / "knowledge")
    site.enable("knowledge", "storage")
    assert marker in str(site.run("knowledge", "records", {}))
    assert not Registry(site.state.settings.data_root, "someone_else").active
    key = result["rows"][0]["remove_id"]
    assert marker not in str(site.run("knowledge", "records", {"remove_id": key}))
    with (site.packages / "knowledge" / "worker.py").open("a") as file:
        file.write("\n")
    assert not site.list()["plugins"][0]["enabled"]


def test_focus_link_and_revoke(site):
    db = site.state.db
    video = VideoRepo(db).upsert(platform="local", platform_video_id="test",
                                 title="sample", duration_ms=800000)["id"]
    cues = [{"start_ms": 730000, "end_ms": 772000, "text": "HTTP 复制回退"}]
    cap = SourceCaptionRepo(db).add(video_id=video, source_type="asr", language="zh", cues=cues)
    SegmentRepo(db).replace_for_caption(video_id=video, source_caption_id=cap["id"],
                                        source_type="asr", language="zh", cues=cues)
    site.add("focus")
    site.enable("focus", "subtitles")
    assert site.run("focus", "search", {"query": "回退"}, video)["rows"][0]["start_ms"] == 730000
    site.add("knowledge")
    site.enable("knowledge", "storage")
    site.run("knowledge", "records", {"goal": "回退"})
    assert not site.run("focus", "search", {}, video)["rows"]
    site.enable("focus", "subtitles", "match.v1")
    assert site.run("focus", "search", {}, video)["rows"][0]["start_ms"] == 730000
    site.enable("focus", "subtitles")
    assert not site.run("focus", "search", {}, video)["rows"]
    worker = site.packages / "focus" / "worker.py"
    worker.write_text("print('not-json')")
    site.enable("focus", "subtitles")
    assert site.post("run", id="focus", action="search", video_id=video,
                     revision=site.list()["revision"], values={}).status_code == 503
    assert site.run("knowledge", "records", {})["rows"]
