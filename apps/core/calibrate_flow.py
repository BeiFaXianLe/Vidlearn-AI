"""字幕校准核心流程（S9 抽出，供手动校准与自动富化共用）。

只做业务：读主字幕轨 → 术语表 → 校准（LLM 可选）→ 落新轨 → QC/变更日志 → 设为首选轨。
任务状态（jobs 的阶段/进度/失败）由调用方处理，这里一概不碰。
锁纪律：DB 读、DB 写各自加锁，校准里的 LLM/ffmpeg 调用在锁外。
"""
from __future__ import annotations

from pathlib import Path

from apps.storage import (
    CaptionChangeRepo,
    CaptionQCRepo,
    GlossaryRepo,
    MediaAssetRepo,
    SegmentRepo,
    SettingsRepo,
    SourceCaptionRepo,
    VideoRepo,
)


class NoCaptionError(ValueError):
    """该视频没有任何字幕轨，无法校准（调用方须显式处理）。"""


async def run_calibration(app, video_id: str, *, caption_id: str | None = None,
                          do_llm: bool = True, do_align: bool = True,
                          progress=None) -> dict:
    """校准一条视频的字幕，产出 asr_corrected 派生轨并设为首选。

    progress(stage, pct) 可选回调，用于展示阶段与进度。
    无字幕轨时抛 NoCaptionError；其他异常原样抛给调用方。
    """
    st = app.state
    db = st.db
    from apps.core.calibrate import calibrate
    from apps.core.intake import CaptionIntake

    with st.db_lock:
        vrepo, crepo, srepo = VideoRepo(db), SourceCaptionRepo(db), SegmentRepo(db)
        vmd = vrepo.get(video_id)
        cap = None
        if caption_id:
            cap = next((t for t in crepo.for_video(video_id) if t["id"] == caption_id), None)
        if not cap:
            cap = CaptionIntake(vrepo, crepo, srepo).choose_primary(video_id)
        if not cap:
            raise NoCaptionError("该视频还没有任何字幕轨")
        cues = srepo.for_video(video_id, cap["id"])
        terms = GlossaryRepo(db).resolved_terms(video_id)
        media_path = None
        for a in MediaAssetRepo(db).for_video(video_id):
            if a.get("asset_type") == "original_media" and Path(a["storage_path"]).exists():
                media_path = Path(a["storage_path"])
                break

    # LLM 客户端：构造后缓存在 app.state，重复校准不重复建
    llm = None
    if do_llm and st.settings.llm_api_key:
        from apps.core.ai import LLMConfig, OpenAICompatibleLLM
        llm = getattr(st, "llm", None) or OpenAICompatibleLLM(LLMConfig(
            base_url=st.settings.llm_base_url, api_key=st.settings.llm_api_key,
            model=st.settings.llm_model))
        st.llm = llm

    if progress:
        progress("校准中", 5)
    res = await calibrate(
        cues, terms=terms, llm=llm,
        media_path=media_path, ffmpeg=st.settings.ffmpeg_path,
        duration_ms=vmd.get("duration_ms") if vmd else None,
        do_pinyin=True, do_llm=bool(llm), do_align=do_align,
        progress=progress)

    with st.db_lock:
        new_cap = CaptionIntake(vrepo, crepo, srepo).add_track(
            video_id=video_id, source_type="asr_corrected", language=cap.get("language") or "zh",
            cues=res.cues, is_ai_generated=True,
            completeness=cap.get("completeness_status") or "complete", fmt="json")
        n_changes = CaptionChangeRepo(db).add_many(video_id, new_cap["id"], res.changes)
        CaptionQCRepo(db).save(video_id, cap["id"], res.qc_before.get("score", 0), res.qc_before)
        CaptionQCRepo(db).save(video_id, new_cap["id"], res.qc_after.get("score", 0), res.qc_after)
        # 设为该视频首选字幕
        SettingsRepo(db).set(f"preferred_caption:{video_id}", new_cap["id"])
        vrepo.update_status(video_id, transcript_status="complete")

    return {
        "caption_id": new_cap["id"], "changes": n_changes,
        "qc_before": res.qc_before.get("score"), "qc_after": res.qc_after.get("score"),
        "llm_used": res.llm_used, "align_used": res.align_used,
        "dropped_llm": res.dropped_llm,
    }
