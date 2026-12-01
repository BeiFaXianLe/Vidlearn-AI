"""自动富化：导入/导出时自动校准字幕 + 生成 AI 总结，免手动点击。

设计要点：
- **永不抛异常**：富化失败绝不能拖垮导入/导出，失败只记在返回值里；
- **幂等**：已校准（有首选轨且轨还在）跳过校准，已有总结跳过总结，重复导入不会重复烧 token；
- **顺序**：先校准再总结，总结吃到校准后的字幕；
- **锁纪律**：DB 读/写各自加锁，LLM 调用在锁外（与校准流程一致）；
- **并发闸门**：app.state.enrich_sem 存在时限流，批量导入不会同时打爆 LLM。
"""
from __future__ import annotations

import json
from contextlib import nullcontext

from apps.core.logging_setup import get_logger
from apps.storage import SegmentRepo, SettingsRepo, SourceCaptionRepo, VideoRepo
from apps.storage.analysis_repos import ChapterRepo, KnowledgePointRepo, SummaryRepo

log = get_logger("enrich")

# 状态取值：generated / skipped:exists / skipped:no_llm / skipped:no_caption / off / failed:<短原因>
OFF = "off"
GENERATED = "generated"
SKIP_EXISTS = "skipped:exists"
SKIP_NO_LLM = "skipped:no_llm"
SKIP_NO_CAPTION = "skipped:no_caption"

# 「费用提醒」开关（app_settings 键）：关闭后导入/导出不再自动生成 AI 总结，手动生成仍可用
KEY_AUTO_SUMMARY = "auto_summary_enabled"


def auto_summary_enabled(app) -> bool:
    """读费用提醒开关；读不到按开启处理，开关坏了不阻断导入/导出。"""
    try:
        with app.state.db_lock:
            return SettingsRepo(app.state.db).get(KEY_AUTO_SUMMARY, "1") != "0"
    except Exception:  # noqa: BLE001
        return True


def _short(e: BaseException) -> str:
    """失败原因压成一行短文本，塞进任务结果里给前端/日志看。"""
    return f"{type(e).__name__}: {str(e)[:80]}"


async def ensure_enriched(app, video_id: str, *, do_summary: bool = True,
                          do_calibrate: bool = True, progress=None) -> dict:
    """确保视频已校准字幕、已有 AI 总结；返回每一步的状态，绝不抛异常。

    progress(stage, pct) 可选回调，阶段文案为「校准字幕」「生成AI总结」。
    """
    out = {"summary": OFF, "calibrate": OFF}
    gate = getattr(app.state, "enrich_sem", None)
    attempted: set[str] = set()  # 只记录真正开始执行的步骤，未执行者保持 off
    try:
        async with (gate if gate is not None else nullcontext()):
            if do_calibrate:
                attempted.add("calibrate")
                out["calibrate"] = await _calibrate(app, video_id, progress)
            if do_summary:
                attempted.add("summary")
                out["summary"] = await _summarize(app, video_id, progress)
    except Exception as e:  # noqa: BLE001  兜底：任何意外都不许冒泡到导入/导出
        log.warning("自动富化异常 video=%s: %s", video_id, _short(e))
        # 只有实际开始执行的步骤才可能被标 failed；没跑的步骤保持 off（=未执行/关闭）
        for key in attempted:
            if out[key] == OFF:
                out[key] = f"failed:{_short(e)}"
    return out


async def _calibrate(app, video_id: str, progress) -> str:
    """校准字幕：无 LLM 也能走（拼音/对齐），但必须有字幕轨。"""
    from apps.core.calibrate_flow import NoCaptionError, run_calibration

    st = app.state
    with st.db_lock:
        preferred = SettingsRepo(st.db).get(f"preferred_caption:{video_id}")
        tracks = {t["id"]: t.get("source_type")
                  for t in SourceCaptionRepo(st.db).for_video(video_id)}
    # 仅当首选轨还在、且确实是校准产物(asr_corrected)才视为已校准；
    # 首选轨被手动指到未校准的原始轨(asr 等)时视为未校准，继续走校准（保留删轨自愈）
    if preferred and preferred in tracks and tracks[preferred] == "asr_corrected":
        return SKIP_EXISTS
    if not tracks:
        return SKIP_NO_CAPTION

    def cb(stage: str, pct: int) -> None:
        if progress:
            progress("校准字幕", pct)

    try:
        await run_calibration(app, video_id, do_llm=True, do_align=True, progress=cb)
    except NoCaptionError:
        return SKIP_NO_CAPTION
    except Exception as e:  # noqa: BLE001
        log.warning("自动校准失败 video=%s: %s", video_id, _short(e))
        return f"failed:{_short(e)}"
    return GENERATED


async def _summarize(app, video_id: str, progress) -> str:
    """生成 AI 总结：需要 LLM Key，读取主字幕轨（校准后即校准轨）。"""
    st = app.state
    with st.db_lock:
        if SummaryRepo(st.db).latest(video_id):
            return SKIP_EXISTS
    if not st.settings.llm_api_key:
        return SKIP_NO_LLM

    from apps.core.intake import CaptionIntake

    with st.db_lock:
        vrepo, crepo, srepo = VideoRepo(st.db), SourceCaptionRepo(st.db), SegmentRepo(st.db)
        primary = CaptionIntake(vrepo, crepo, srepo).choose_primary(video_id)
        video = vrepo.get(video_id) or {}
        profile = _profile(st)
    if not primary:
        return SKIP_NO_CAPTION

    if progress:
        progress("生成AI总结", 10)
    try:
        await _svc(app).summarize(video_id, mode="quick", caption_id=primary["id"],
                                  content_scope=video.get("content_scope") or "unknown",
                                  model=st.settings.llm_model, profile=profile)
    except Exception as e:  # noqa: BLE001
        log.warning("自动总结失败 video=%s: %s", video_id, _short(e))
        return f"failed:{_short(e)}"
    if progress:
        progress("生成AI总结", 100)
    return GENERATED


def _profile(st) -> dict | None:
    """用户职业档案（与 apps/api_s5 一致：有档案才要职业发展建议）。"""
    try:
        raw = SettingsRepo(st.db).get("user_profile")
        return json.loads(raw) if raw else None
    except Exception:  # noqa: BLE001  档案坏了不影响总结
        return None


def _svc(app):
    """构造分析服务（同 apps/api_s5._svc，额外把 db_lock 交给它，LLM 调用才在锁外）。"""
    from apps.core.ai import LLMConfig, OpenAICompatibleLLM
    from apps.core.analysis import AnalysisService

    st = app.state
    db = st.db
    llm = getattr(st, "llm", None)
    if llm is None:
        llm = OpenAICompatibleLLM(LLMConfig(
            base_url=st.settings.llm_base_url, api_key=st.settings.llm_api_key,
            model=st.settings.llm_model))
        st.llm = llm
    return AnalysisService(VideoRepo(db), SegmentRepo(db), SummaryRepo(db),
                           ChapterRepo(db), KnowledgePointRepo(db), llm, lock=st.db_lock)
