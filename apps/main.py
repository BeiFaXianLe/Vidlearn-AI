"""FastAPI 应用入口（S1 骨架）。"""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException

from apps.core.config import check_environment, load_settings
from apps.core.logging_setup import get_logger, setup_logging


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = load_settings()
    setup_logging(settings.media.logs)
    settings.media.ensure()
    log = get_logger("app")
    env = check_environment(settings)
    app.state.settings = settings
    app.state.env_check = env

    # 初始化数据库（单连接 + 写锁，供同步路由线程池安全使用）
    import threading
    from apps.core.jobs import JobStore
    from apps.storage import init_db
    app.state.db = init_db(settings.data_root / "database" / "vidlearn.db")
    app.state.db_lock = threading.RLock()
    app.state.jobs = JobStore(conn=app.state.db, db_lock=app.state.db_lock)
    # Web Push 通知服务（任务完成时触发；未配置 VAPID 时静默不发）
    from apps.core.push import PushService
    app.state.push = PushService(app.state.db, app.state.db_lock,
                                 public_key=settings.vapid_public_key,
                                 private_key=settings.vapid_private_key,
                                 subject=settings.vapid_subject)

    # 任务进入终态(done/error) → 后台线程推送，避免阻塞请求
    def _on_terminal(job):
        try:
            import threading as _t
            _t.Thread(target=app.state.push.notify_task, args=(job,), daemon=True).start()
        except Exception:
            pass

    app.state.jobs.set_terminal_hook(_on_terminal)
    # 下载并发闸门（默认 1 路；可用 VIDLEARN_DOWNLOAD_CONCURRENCY 调整）
    import asyncio as _asyncio
    app.state.download_sem = _asyncio.Semaphore(max(1, settings.download_concurrency))
    # 自动富化闸门（默认 1 路；可用 VIDLEARN_ENRICH_CONCURRENCY 调整）
    app.state.enrich_sem = _asyncio.Semaphore(max(1, settings.enrich_concurrency))

    # 清理历史遗留的 Cookie 临时文件（凭证安全：绝不能长期留在磁盘）
    try:
        from apps.adapters.bilibili import BilibiliAdapter
        from apps.core.acquire import purge_stale_job_dirs
        purge_stale_job_dirs(settings.media.temp)
        n = BilibiliAdapter.purge_stale_cookie_files(settings.media.temp / "cookies", 0)
        if n:
            log.info("已清理遗留 Cookie 临时文件: %d 个", n)
    except Exception:
        pass

    log.info("启动: env=%s data_root=%s 自检=%s", settings.env, settings.data_root, env["ok"])
    if not env["ok"]:
        for c in env["checks"]:
            if not c["ok"]:
                log.warning("自检失败: %s -> %s", c["name"], c["detail"])
    yield


app = FastAPI(title="VidLearn AI", version="0.1.0", lifespan=lifespan)

from apps.api_s2 import router as s2_router  # noqa: E402
from apps.api_s3 import router as s3_router  # noqa: E402
from apps.api_s4 import router as s4_router  # noqa: E402
from apps.api_s5 import router as s5_router  # noqa: E402
from apps.api_s5_punct import router as s5_punct_router  # noqa: E402
from apps.api_s6_media import router as s6_meta_router  # noqa: E402
from apps.api_s7 import router as s7_router  # noqa: E402
from apps.api_v2_ext import router as v2_ext_router  # noqa: E402
from apps.api_s9_calibrate import router as s9_router  # noqa: E402
from apps.api_s10_settings import router as s10_router  # noqa: E402
from apps.api_s11_docs import router as s11_docs_router  # noqa: E402
from apps.api_push import router as push_router  # noqa: E402
from apps.api_login_qr import router as login_qr_router  # noqa: E402
from apps.api_share import public_router as share_public_router  # noqa: E402
from apps.api_share import router as share_router  # noqa: E402
from apps.api_extensions import router as extensions_router  # noqa: E402

app.include_router(s2_router)
app.include_router(s3_router)
app.include_router(s4_router)
app.include_router(s5_router)
app.include_router(s5_punct_router)
app.include_router(s6_meta_router)
app.include_router(s7_router)
app.include_router(v2_ext_router)
app.include_router(s9_router)
app.include_router(s10_router)
app.include_router(s11_docs_router)
app.include_router(push_router)
app.include_router(login_qr_router)
app.include_router(extensions_router)
app.include_router(share_router)
app.include_router(share_public_router)


@app.get("/api/health")
def health() -> dict:
    settings = getattr(app.state, "settings", None)
    env = getattr(app.state, "env_check", None)
    return {
        "status": "ok",
        "env": settings.env if settings else None,
        "data_root": str(settings.data_root) if settings else None,
        "environment": env,
    }


# ---- 前端静态资源（构建产物 apps/web/dist；存在才挂载）----
import os as _os  # noqa: E402
from pathlib import Path as _Path  # noqa: E402

from fastapi.responses import FileResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

_DEFAULT_WEB_DIST = _Path(__file__).resolve().parent / "web" / "dist"


def _web_dist() -> _Path:
    """前端构建产物目录；可用 VIDLEARN_WEB_DIST 覆盖（测试/自定义部署）。"""
    override = _os.environ.get("VIDLEARN_WEB_DIST")
    return _Path(override) if override else _DEFAULT_WEB_DIST


if _DEFAULT_WEB_DIST.exists():
    app.mount("/assets", StaticFiles(directory=str(_DEFAULT_WEB_DIST / "assets")), name="assets")


@app.get("/")
def index() -> FileResponse:
    f = _web_dist() / "index.html"
    if not f.exists():
        raise HTTPException(status_code=404, detail="前端尚未构建")
    return FileResponse(str(f))


# ---- PWA 静态资源（manifest / service worker / icons），需在鉴权门放开 ----
@app.get("/manifest.webmanifest")
def pwa_manifest() -> FileResponse:
    f = _web_dist() / "manifest.webmanifest"
    if not f.exists():
        raise HTTPException(status_code=404, detail="manifest 不存在")
    return FileResponse(str(f), media_type="application/manifest+json")


@app.get("/sw.js")
def pwa_service_worker() -> FileResponse:
    f = _web_dist() / "sw.js"
    if not f.exists():
        raise HTTPException(status_code=404, detail="sw.js 不存在")
    return FileResponse(str(f), media_type="text/javascript",
                        headers={"Service-Worker-Allowed": "/"})


@app.get("/icons/{name}")
def pwa_icon(name: str) -> FileResponse:
    if "/" in name or "\\" in name or ".." in name:
        raise HTTPException(status_code=404, detail="not found")
    f = _web_dist() / "icons" / name
    if not f.exists():
        raise HTTPException(status_code=404, detail="not found")
    return FileResponse(str(f))

# ---- server-side login gate (optional, enabled by VIDLEARN_AUTH_USER/PASS) ----
try:
    from apps.core.auth_gate import install as _install_auth_gate
    _install_auth_gate(app)
except Exception as _e:  # noqa: BLE001
    print("auth gate not installed:", _e)
