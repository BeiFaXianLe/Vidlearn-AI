"""自动富化（导入/导出自动校准 + 生成总结）测试。

覆盖：幂等、失败隔离、缺 LLM Key、无字幕、导入结果里的 enrich 状态、开关关闭、锁纪律。
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client():
    import importlib
    import apps.main as main_mod
    importlib.reload(main_mod)
    with TestClient(main_mod.app) as c:
        yield c


class FakeLLM:
    """假 LLM：按 schema 区分「校准」与「总结」两类请求，并记录调用次数与锁状态。"""

    def __init__(self, summary_error: Exception | None = None, on_call=None):
        self.summary_error = summary_error
        self.on_call = on_call
        self.calibrate_calls = 0
        self.summary_calls = 0

    async def complete_json(self, system, user, schema):
        if self.on_call:
            self.on_call()
        if schema.get("required") == ["items"]:          # 校准请求
            self.calibrate_calls += 1
            return {"items": []}
        self.summary_calls += 1                            # 总结请求
        if self.summary_error:
            raise self.summary_error
        return {"one_liner": "一句话概括", "key_points": ["要点一"],
                "terms": ["镜舟科技"], "content_scope": "unknown"}


class RecordingLock:
    """假锁：记录进入次数与当前层级，用来断言 LLM 调用发生在锁外。"""

    def __init__(self):
        self.depth = 0
        self.entries = 0

    def __enter__(self):
        self.depth += 1
        self.entries += 1
        return self

    def __exit__(self, *exc):
        self.depth -= 1
        return False


def _mk_video(app, pid: str, title="自动富化测试"):
    from apps.storage import VideoRepo
    with app.state.db_lock:
        v = VideoRepo(app.state.db).upsert(platform="bilibili", platform_video_id=pid,
                                           title=title, duration_ms=60000)
    return v["id"]


def _add_caption(app, video_id: str):
    from apps.core.intake import CaptionIntake
    from apps.storage import SegmentRepo, SourceCaptionRepo, VideoRepo
    cues = [{"start_ms": 0, "end_ms": 3000, "text": "北京金州科技有限公司"},
            {"start_ms": 3000, "end_ms": 6000, "text": "分享荆州科技出海"}]
    with app.state.db_lock:
        cap = CaptionIntake(VideoRepo(app.state.db), SourceCaptionRepo(app.state.db),
                            SegmentRepo(app.state.db)).add_track(
            video_id=video_id, source_type="asr", language="zh", cues=cues,
            is_ai_generated=True, completeness="complete")
    return cap["id"]


def _add_corrected_caption(app, video_id: str):
    """造一条已校准轨（asr_corrected），用于幂等场景。"""
    from apps.core.intake import CaptionIntake
    from apps.storage import SegmentRepo, SourceCaptionRepo, VideoRepo
    cues = [{"start_ms": 0, "end_ms": 3000, "text": "北京金州科技有限公司"}]
    with app.state.db_lock:
        cap = CaptionIntake(VideoRepo(app.state.db), SourceCaptionRepo(app.state.db),
                            SegmentRepo(app.state.db)).add_track(
            video_id=video_id, source_type="asr_corrected", language="zh", cues=cues,
            is_ai_generated=True, completeness="complete")
    return cap["id"]


def _tracks(app, video_id: str) -> list[dict]:
    from apps.storage import SourceCaptionRepo
    with app.state.db_lock:
        return SourceCaptionRepo(app.state.db).for_video(video_id)


# ---------------- 幂等 ----------------
async def test_calibrate_skips_when_already_calibrated(client):
    from apps.core.enrich import ensure_enriched
    from apps.storage import SettingsRepo

    app = client.app
    vid = _mk_video(app, pid="en-idem-cal")
    _add_caption(app, vid)                       # 原始 asr 轨
    cid = _add_corrected_caption(app, vid)       # 已存在的校准轨(asr_corrected)
    with app.state.db_lock:
        SettingsRepo(app.state.db).set(f"preferred_caption:{vid}", cid)

    out = await ensure_enriched(app, vid, do_summary=False)

    assert out == {"summary": "off", "calibrate": "skipped:exists"}
    assert len(_tracks(app, vid)) == 2          # 原始轨 + 已有校准轨，没有再多造一条


async def test_summary_skips_when_exists_without_calling_llm(client):
    from apps.core.enrich import ensure_enriched
    from apps.storage.analysis_repos import SummaryRepo

    app = client.app
    app.state.settings.llm_api_key = "sk-test"
    fake = FakeLLM()
    app.state.llm = fake
    vid = _mk_video(app, pid="en-idem-sum")
    _add_caption(app, vid)
    with app.state.db_lock:
        SummaryRepo(app.state.db).add(video_id=vid, mode="quick",
                                      content={"one_liner": "已有总结"})

    out = await ensure_enriched(app, vid, do_calibrate=False)

    assert out["summary"] == "skipped:exists"
    assert fake.summary_calls == 0              # 已有总结就不再烧 token


async def test_second_run_is_idempotent(client):
    from apps.core.enrich import ensure_enriched

    app = client.app
    app.state.settings.llm_api_key = "sk-test"
    app.state.llm = FakeLLM()
    vid = _mk_video(app, pid="en-twice")
    _add_caption(app, vid)

    first = await ensure_enriched(app, vid)
    second = await ensure_enriched(app, vid)

    assert first == {"summary": "generated", "calibrate": "generated"}
    assert second == {"summary": "skipped:exists", "calibrate": "skipped:exists"}
    assert len(_tracks(app, vid)) == 2          # 原始轨 + 校准轨，没有第三条


# ---------------- 失败隔离 ----------------
async def test_summary_failure_isolated_from_calibrate(client):
    from apps.core.enrich import ensure_enriched

    app = client.app
    app.state.settings.llm_api_key = "sk-test"
    app.state.llm = FakeLLM(summary_error=RuntimeError("模型挂了"))
    vid = _mk_video(app, pid="en-fail")
    _add_caption(app, vid)

    out = await ensure_enriched(app, vid)       # 不得抛异常

    assert out["calibrate"] == "generated"
    assert out["summary"].startswith("failed:")
    assert "模型挂了" in out["summary"]


async def test_calibrate_failure_isolated_from_summary(client, monkeypatch):
    import apps.core.calibrate_flow as flow
    from apps.core.enrich import ensure_enriched

    app = client.app
    app.state.settings.llm_api_key = "sk-test"
    app.state.llm = FakeLLM()
    vid = _mk_video(app, pid="en-fail-cal")
    _add_caption(app, vid)

    async def boom(*a, **k):
        raise RuntimeError("校准崩了")

    monkeypatch.setattr(flow, "run_calibration", boom)

    out = await ensure_enriched(app, vid)

    assert out["calibrate"].startswith("failed:")
    assert out["summary"] == "generated"        # 校准失败不影响总结


# ---------------- 缺 Key / 无字幕 ----------------
async def test_summary_skipped_without_llm_key(client):
    from apps.core.enrich import ensure_enriched

    app = client.app
    assert app.state.settings.llm_api_key == ""
    vid = _mk_video(app, pid="en-nokey")
    _add_caption(app, vid)

    out = await ensure_enriched(app, vid, do_calibrate=False)

    assert out["summary"] == "skipped:no_llm"


async def test_no_caption_skips_both(client):
    from apps.core.enrich import ensure_enriched

    app = client.app
    app.state.settings.llm_api_key = "sk-test"
    app.state.llm = FakeLLM()
    vid = _mk_video(app, pid="en-nocap")

    out = await ensure_enriched(app, vid)

    assert out == {"summary": "skipped:no_caption", "calibrate": "skipped:no_caption"}


# ---------------- 开关 ----------------
async def test_both_off_when_switches_false(client):
    from apps.core.enrich import ensure_enriched

    app = client.app
    vid = _mk_video(app, pid="en-off")
    _add_caption(app, vid)

    out = await ensure_enriched(app, vid, do_summary=False, do_calibrate=False)

    assert out == {"summary": "off", "calibrate": "off"}
    assert len(_tracks(app, vid)) == 1


def test_intake_inputs_default_on():
    from apps.api_s3 import IntakeIn
    from apps.api_v2_ext import BatchIn

    assert IntakeIn(source="x").auto_summary is True
    assert IntakeIn(source="x").auto_calibrate is True
    assert BatchIn(sources=["x"]).auto_summary is True
    assert BatchIn(sources=["x"]).auto_calibrate is True


# ---------------- 锁纪律：LLM 调用期间不得持有 db_lock ----------------
async def test_summarize_does_not_hold_lock_during_llm(tmp_path):
    from apps.core.analysis import AnalysisService
    from apps.storage import SegmentRepo, SourceCaptionRepo, VideoRepo, init_db
    from apps.storage.analysis_repos import ChapterRepo, KnowledgePointRepo, SummaryRepo

    conn = init_db(tmp_path / "lock.db")
    vrepo, crepo, srepo = VideoRepo(conn), SourceCaptionRepo(conn), SegmentRepo(conn)
    v = vrepo.upsert(platform="local", platform_video_id="lock", title="锁测试", duration_ms=6000)
    cues = [{"start_ms": 0, "end_ms": 3000, "text": "开场"}]
    cap = crepo.add(video_id=v["id"], source_type="asr", language="zh", cues=cues,
                    is_ai_generated=True, completeness_status="complete")
    srepo.replace_for_caption(video_id=v["id"], source_caption_id=cap["id"],
                             source_type="asr", language="zh", cues=cues)

    lock = RecordingLock()
    lock_depths = []
    llm = FakeLLM(on_call=lambda: lock_depths.append(lock.depth))
    svc = AnalysisService(vrepo, srepo, SummaryRepo(conn), ChapterRepo(conn),
                          KnowledgePointRepo(conn), llm, lock=lock)

    s = await svc.summarize(v["id"])

    assert s["content"]["one_liner"] == "一句话概括"
    assert lock_depths == [0]        # LLM 调用时没人持锁
    assert lock.entries >= 2         # 读、写各自加过锁
    conn.close()


async def test_enrich_never_holds_db_lock_during_llm(client, monkeypatch):
    from apps.core.enrich import ensure_enriched

    app = client.app
    app.state.settings.llm_api_key = "sk-test"
    lock = RecordingLock()
    monkeypatch.setattr(app.state, "db_lock", lock)
    depths = []
    app.state.llm = FakeLLM(on_call=lambda: depths.append(lock.depth))
    vid = _mk_video(app, pid="en-lock")
    _add_caption(app, vid)

    out = await ensure_enriched(app, vid)

    assert out == {"summary": "generated", "calibrate": "generated"}
    assert depths == [0, 0]                       # 校准一次、总结一次，都在锁外
    assert lock.entries >= 4


# ---------------- 导入：任务结果里带 enrich ----------------
def _install_fake_pipeline(monkeypatch, tmp_path, pid: str):
    """把「下载 + 完整性 + 平台字幕」换成假的，只跑导入编排与富化。"""
    import apps.api_s3 as s3
    from apps.adapters.base import MediaResult, VideoMeta

    media = tmp_path / "v.mp4"
    media.write_bytes(b"fake")

    class _Adapter:
        name = "fake"

        async def probe(self, url):
            return VideoMeta(platform="fake", platform_video_id=pid,
                             title="富化导入", duration_ms=6000)

        async def fetch_subtitles(self, url):
            return {"chosen": {"source": "bilibili_human", "lang": "zh", "is_ai": False,
                               "cues": [{"start_ms": 0, "end_ms": 3000,
                                         "text": "北京金州科技有限公司"},
                                        {"start_ms": 3000, "end_ms": 6000,
                                         "text": "分享荆州科技出海"}]}}

    class _Mgr:
        def __init__(self, *a, **k):
            pass

        async def acquire(self, ad, url, **k):
            return MediaResult(file_path=media, container="mp4", sha256="0" * 64,
                               declared_duration_ms=6000, width=640, height=360,
                               vcodec="h264", acodec="aac", has_audio=True)

    async def _check(*a, **k):
        from apps.core.integrity import IntegrityReport
        return IntegrityReport(verdict="verified", reasons=[])

    monkeypatch.setattr(s3, "adapter_from_settings", lambda *a, **k: _Adapter())
    monkeypatch.setattr(s3, "AcquisitionManager", _Mgr)
    monkeypatch.setattr(s3, "check_media", _check)


async def _run_import(app, **flags):
    from apps.api_s3 import IntakeIn, _run_intake
    body = IntakeIn(source="https://example.com/v/1", **flags)
    jid = app.state.jobs.create(stage="排队中", payload=body.model_dump())
    await _run_intake(app, jid, body)
    return app.state.jobs.get(jid)


async def test_intake_result_includes_enrich(client, monkeypatch, tmp_path):
    from apps.storage.analysis_repos import SummaryRepo

    app = client.app
    app.state.settings.llm_api_key = "sk-test"
    app.state.llm = FakeLLM()
    _install_fake_pipeline(monkeypatch, tmp_path, pid="intake-enrich")

    job = await _run_import(app)

    assert job["status"] == "done", job
    assert job["result"]["enrich"] == {"summary": "generated", "calibrate": "generated"}
    # 富化真的落了库：多了校准轨 + 一条总结
    assert len(_tracks(app, job["result"]["video"]["id"])) == 2
    with app.state.db_lock:
        assert SummaryRepo(app.state.db).latest(job["result"]["video"]["id"])


async def test_intake_switch_off_bypasses_enrich(client, monkeypatch, tmp_path):
    app = client.app
    app.state.settings.enrich_on_import = False
    _install_fake_pipeline(monkeypatch, tmp_path, pid="intake-off")

    job = await _run_import(app)

    assert job["status"] == "done", job
    assert job["result"]["enrich"] == {"summary": "off", "calibrate": "off"}


async def test_intake_per_request_switch_off(client, monkeypatch, tmp_path):
    app = client.app
    app.state.settings.llm_api_key = "sk-test"
    app.state.llm = FakeLLM()
    _install_fake_pipeline(monkeypatch, tmp_path, pid="intake-partial")

    job = await _run_import(app, auto_summary=False)

    assert job["status"] == "done", job
    assert job["result"]["enrich"] == {"summary": "off", "calibrate": "generated"}


# ---------------- 导出：自动富化 ----------------
def test_export_triggers_enrich(client, monkeypatch):
    app = client.app
    vid = _mk_video(app, pid="en-export")
    calls = []

    async def fake_env(app_, video_id, **kw):
        calls.append((video_id, kw))
        return {"summary": "generated", "calibrate": "generated"}

    # api_s7 在请求时才 import ensure_enriched，替换模块属性即可生效
    monkeypatch.setattr("apps.core.enrich.ensure_enriched", fake_env)
    r = client.get(f"/api/videos/{vid}/export.md")

    assert r.status_code == 200
    assert "自动富化测试" in r.text
    assert calls and calls[0][0] == vid
    assert calls[0][1] == {"do_summary": True, "do_calibrate": True}


def test_export_bypass_when_switch_off(client, monkeypatch):
    app = client.app
    app.state.settings.enrich_on_export = False
    vid = _mk_video(app, pid="en-export-off")
    calls = []

    async def fake_env(app_, video_id, **kw):
        calls.append(video_id)
        return {"summary": "off", "calibrate": "off"}

    monkeypatch.setattr("apps.core.enrich.ensure_enriched", fake_env)
    r = client.get(f"/api/videos/{vid}/export.md")

    assert r.status_code == 200
    assert calls == []


def test_export_enriches_end_to_end(client):
    """真实走一遍：导出时自动校准 + 自动总结，导出的 markdown 里就该有总结。"""
    from apps.storage.analysis_repos import SummaryRepo

    app = client.app
    app.state.settings.llm_api_key = "sk-test"
    app.state.llm = FakeLLM()
    vid = _mk_video(app, pid="en-export-e2e")
    _add_caption(app, vid)

    r = client.get(f"/api/videos/{vid}/export.md")

    assert r.status_code == 200
    assert "## AI 总结" in r.text
    assert "一句话概括" in r.text
    assert len(_tracks(app, vid)) == 2          # 自动多了一条校准轨
    with app.state.db_lock:
        assert SummaryRepo(app.state.db).latest(vid)


# ---------------- 必修回归：首选轨为非校准轨仍要校准 ----------------
async def test_preferred_non_calibrated_track_still_calibrates(client):
    from apps.core.enrich import ensure_enriched
    from apps.storage import SettingsRepo

    app = client.app
    app.state.settings.llm_api_key = "sk-test"
    app.state.llm = FakeLLM()
    vid = _mk_video(app, pid="en-pref-raw")
    cid = _add_caption(app, vid)                 # 原始轨 source_type="asr"（未校准）
    with app.state.db_lock:
        SettingsRepo(app.state.db).set(f"preferred_caption:{vid}", cid)

    out = await ensure_enriched(app, vid, do_summary=False)

    assert out["calibrate"] != "skipped:exists"  # 不能因首选轨是原始轨就跳过
    assert out["calibrate"] == "generated"
    assert "asr_corrected" in {t["source_type"] for t in _tracks(app, vid)}


# ---------------- 必修回归：未执行的步骤是 off 而非 failed ----------------
async def test_unstarted_step_stays_off_not_failed(client, monkeypatch):
    from apps.core import enrich
    from apps.core.enrich import ensure_enriched

    app = client.app
    app.state.settings.llm_api_key = "sk-test"
    app.state.llm = FakeLLM()
    vid = _mk_video(app, pid="en-partial")
    _add_caption(app, vid)

    async def boom(*a, **k):
        raise RuntimeError("校准在读锁阶段就崩了")

    # 让校准一执行就抛（模拟读锁阶段异常），总结根本没机会跑
    monkeypatch.setattr(enrich, "_calibrate", boom)

    out = await ensure_enriched(app, vid)

    assert out["calibrate"].startswith("failed:")   # 执行了→failed
    assert out["summary"] == "off"                  # 没执行→off，不是 failed


# ---------------- 必修回归：导出富化超时不影响导出 ----------------
def test_export_timeout_does_not_break_export(client, monkeypatch):
    app = client.app
    vid = _mk_video(app, pid="en-export-timeout")
    app.state.settings.enrich_export_timeout_sec = 0.05   # 极小超时

    async def slow_env(app_, video_id, **kw):
        await asyncio.sleep(0.5)
        return {"summary": "generated", "calibrate": "generated"}

    monkeypatch.setattr("apps.core.enrich.ensure_enriched", slow_env)
    r = client.get(f"/api/videos/{vid}/export.md")

    assert r.status_code == 200
    assert "自动富化测试" in r.text


# ---------------- 费用提醒：全局关闭自动生成总结 ----------------
def test_auto_summary_setting_roundtrip(client):
    assert client.get("/api/settings/auto-summary").json()["enabled"] is True   # 默认开启

    r = client.put("/api/settings/auto-summary", json={"enabled": False})
    assert r.json()["enabled"] is False
    assert client.get("/api/settings/auto-summary").json()["enabled"] is False

    assert client.put("/api/settings/auto-summary", json={"enabled": True}).json()["enabled"] is True


async def test_intake_cost_switch_off_skips_summary(client, monkeypatch, tmp_path):
    app = client.app
    app.state.settings.llm_api_key = "sk-test"
    app.state.llm = FakeLLM()
    _install_fake_pipeline(monkeypatch, tmp_path, pid="intake-cost-off")
    client.put("/api/settings/auto-summary", json={"enabled": False})

    job = await _run_import(app)   # 请求里 auto_summary=True，但全局关闭后应跳过

    assert job["status"] == "done", job
    assert job["result"]["enrich"] == {"summary": "off", "calibrate": "generated"}


def test_export_cost_switch_off_skips_summary(client, monkeypatch):
    app = client.app
    vid = _mk_video(app, pid="cost-export-off")
    calls = []

    async def fake_env(app_, video_id, **kw):
        calls.append(kw)
        return {"summary": "off", "calibrate": "generated"}

    monkeypatch.setattr("apps.core.enrich.ensure_enriched", fake_env)
    client.put("/api/settings/auto-summary", json={"enabled": False})
    r = client.get(f"/api/videos/{vid}/export.md")

    assert r.status_code == 200
    assert calls == [{"do_summary": False, "do_calibrate": True}]
