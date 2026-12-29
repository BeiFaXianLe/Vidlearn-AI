"""视频分享：管理端创建/列出/撤销 + 匿名公开播放页与媒体流。

安全边界：
- 管理端 `/api/shares` 不进入匿名白名单；启用登录门时既受 AuthGate 拦截，
  也在路由内再次校验会话 Cookie。
- 匿名仅放行 `/s/{token}`、`/api/share/{token}`、`/api/share/{token}/media`
  的 GET/HEAD；token 绑定单一 video_id，媒体接口忽略一切 query 参数。
- 每次请求（含每次 Range 分段请求）实时校验过期 / 撤销 / 源视频与媒体是否可用。
- 公开响应不返回存储路径、原平台链接、笔记、字幕、总结等私有信息。
"""
from __future__ import annotations

import html
import re
import secrets
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel

from apps.api_s6_media import _allowed_path, _media_response
from apps.core.auth_gate import COOKIE, _cfg, _token
from apps.storage import VideoRepo, VideoShareRepo

router = APIRouter(prefix="/api", tags=["share"])
# 公开页 /s/{token} 与 /api/share/... 挂在同一 router（前缀 /api 仅匹配 /api 路由，
# 因此 /s/{token} 用独立 router 注册）。
public_router = APIRouter(tags=["share-public"])

SHARE_TTL_SECONDS = 3600
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")

PUBLIC_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}

PAGE_HEADERS = {
    **PUBLIC_HEADERS,
    # 独立极简页面：只允许加载同源视频与内联样式/脚本，禁止任何外部请求与管理接口调用
    "Content-Security-Policy": (
        "default-src 'none'; media-src 'self'; style-src 'unsafe-inline'; "
        "script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
}

MEDIA_EXTRA_HEADERS = {
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


class ShareIn(BaseModel):
    video_id: str


class ShareError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def _share_out(row: dict) -> dict:
    return {
        "id": row["id"],
        "token": row["token"],
        "video_id": row["video_id"],
        "url": f"/s/{row['token']}",
        "created_at": row["created_at"],
        "expires_at": row["expires_at"],
        "revoked_at": row["revoked_at"],
    }


def _require_admin(request: Request) -> None:
    """登录保护启用时必须带有效会话 Cookie（本地未启用时允许使用）。"""
    user, pwd, _ = _cfg()
    if user and pwd and request.cookies.get(COOKIE) != _token():
        raise HTTPException(status_code=401, detail="未登录")


# ---------------- 管理端接口（/api/shares，绝不加入匿名白名单） ----------------

@router.post("/shares", status_code=201)
def create_share(body: ShareIn, request: Request):
    _require_admin(request)
    st = request.app.state
    with st.db_lock:
        if not VideoRepo(st.db).get(body.video_id):
            raise HTTPException(status_code=404, detail="视频不存在")
        created = time.time()
        share = VideoShareRepo(st.db).create(
            video_id=body.video_id,
            token=secrets.token_urlsafe(32),
            created_at=created,
            expires_at=created + SHARE_TTL_SECONDS,
        )
    return JSONResponse(_share_out(share), status_code=201,
                        headers={"Cache-Control": "no-store"})


@router.get("/shares")
def list_shares(request: Request, video_id: str | None = None):
    _require_admin(request)
    st = request.app.state
    with st.db_lock:
        rows = VideoShareRepo(st.db).for_video(video_id)
    return JSONResponse([_share_out(r) for r in rows],
                        headers={"Cache-Control": "no-store"})


@router.delete("/shares/{share_id}")
def revoke_share(share_id: str, request: Request):
    _require_admin(request)
    st = request.app.state
    with st.db_lock:
        repo = VideoShareRepo(st.db)
        if not repo.get(share_id):
            raise HTTPException(status_code=404, detail="分享不存在")
        repo.revoke(share_id, time.time())
    return JSONResponse({"ok": True}, headers={"Cache-Control": "no-store"})


# ---------------- 匿名公开接口（AuthGate 白名单仅放行 GET/HEAD） ----------------

def _active_share(request: Request, token: str) -> tuple[dict, dict]:
    """实时校验分享有效性：404 未知/格式非法；410 已撤销/已过期/源视频缺失。"""
    if not token or not TOKEN_RE.match(token):
        raise ShareError(404, "分享链接不存在")
    st = request.app.state
    with st.db_lock:
        share = VideoShareRepo(st.db).get_by_token(token)
        if not share:
            raise ShareError(404, "分享链接不存在")
        if share["revoked_at"] is not None:
            raise ShareError(410, "分享链接已撤销")
        if time.time() >= share["expires_at"]:
            raise ShareError(410, "分享链接已过期")
        video = VideoRepo(st.db).get(share["video_id"])
    if not video:
        raise ShareError(410, "分享视频不可用")
    return share, video


def _available_media_path(request: Request, video_id: str):
    """复用 S6 媒体路径白名单；不可用（无资产/文件缺失/路径非法）统一返回 None。"""
    try:
        return _allowed_path(request, video_id, None)
    except HTTPException:
        return None


def _api_error(err: ShareError, head: bool = False) -> Response:
    if head:
        return Response(status_code=err.status_code,
                        headers={**PUBLIC_HEADERS, "Content-Type": "application/json"})
    return JSONResponse({"detail": err.message}, status_code=err.status_code,
                        headers=PUBLIC_HEADERS)


@public_router.api_route("/api/share/{token}", methods=["GET", "HEAD"])
def share_info(token: str, request: Request):
    try:
        share, video = _active_share(request, token)
        if _available_media_path(request, video["id"]) is None:
            raise ShareError(410, "分享视频不可用")
    except ShareError as err:
        return _api_error(err, head=request.method == "HEAD")
    if request.method == "HEAD":
        return Response(status_code=200,
                        headers={**PUBLIC_HEADERS, "Content-Type": "application/json"})
    payload = {
        "title": video["title"] or "",
        "duration_ms": int(video["duration_ms"] or 0),
        "expires_at": share["expires_at"],
        "media_url": f"/api/share/{share['token']}/media",
    }
    return JSONResponse(payload, headers=PUBLIC_HEADERS)


@public_router.api_route("/api/share/{token}/media", methods=["GET", "HEAD"])
def share_media(token: str, request: Request):
    try:
        share, video = _active_share(request, token)
        path = _available_media_path(request, video["id"])
        if path is None:
            raise ShareError(410, "分享视频不可用")
    except ShareError as err:
        return _api_error(err, head=request.method == "HEAD")
    return _media_response(path, request, extra_headers=MEDIA_EXTRA_HEADERS,
                           head_only=request.method == "HEAD")


def _error_page(status_code: int, message: str) -> str:
    heading = "链接已失效" if status_code == 410 else "链接不存在"
    return (
        "<!doctype html>\n<html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        "<meta name=\"referrer\" content=\"no-referrer\">"
        f"<title>{heading}</title>"
        "<style>body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;"
        "background:#f5f7fb;color:#1f2430;font-family:-apple-system,\"PingFang SC\",\"Microsoft YaHei\",sans-serif}"
        ".card{max-width:420px;margin:24px;padding:28px;background:#fff;border:1px solid #e6e9f2;"
        "border-radius:16px;text-align:center}h1{margin:0 0 10px;font-size:19px}"
        "p{margin:0;color:#7a8398;font-size:13.5px;line-height:1.7}</style></head>"
        f"<body><main class=\"card\"><h1>{heading}</h1><p>{html.escape(message)}</p></main></body></html>"
    )


def _public_page(share: dict, video: dict) -> str:
    title = html.escape((video["title"] or "").strip() or "视频分享")
    token = html.escape(share["token"])
    expires_ms = int(float(share["expires_at"]) * 1000)
    remaining_ms = max(0, int((float(share["expires_at"]) - time.time()) * 1000))
    return (
        "<!doctype html>\n<html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        "<meta name=\"referrer\" content=\"no-referrer\">"
        f"<title>{title}</title>"
        "<style>body{margin:0;background:#0f1420;color:#e8edf6;"
        "font-family:-apple-system,\"PingFang SC\",\"Microsoft YaHei\",sans-serif}"
        ".wrap{max-width:920px;margin:0 auto;padding:24px 16px}"
        "h1{font-size:18px;line-height:1.5;margin:0 0 10px;word-break:break-word}"
        ".expiry{font-size:12.5px;color:#9aa6bd;margin:0 0 14px}"
        ".expiry.expired{color:#ff8b8b;font-weight:600}"
        "video{display:block;width:100%;max-height:72vh;background:#000;border-radius:10px}"
        ".notice{margin:12px 0 0;font-size:13px;color:#ffc9c9}"
        "</style></head><body><main class=\"wrap\">"
        f"<h1>{title}</h1>"
        f"<p id=\"expiry\" class=\"expiry\" data-expires=\"{expires_ms}\" data-remaining-ms=\"{remaining_ms}\">分享有效期 1 小时，剩余 <span id=\"left\">--:--:--</span></p>"
        f"<video id=\"player\" controls playsinline preload=\"metadata\" src=\"/api/share/{token}/media\"></video>"
        "<p id=\"notice\" class=\"notice\" hidden></p>"
        "</main><script>"
        "(function(){"
        f"var remainMs={remaining_ms};"
        "var startAt=Date.now();"
        "var left=document.getElementById('left');"
        "var expiry=document.getElementById('expiry');"
        "var player=document.getElementById('player');"
        "var notice=document.getElementById('notice');"
        "function pad(n){return String(n).padStart(2,'0');}"
        "function tick(){"
        "var elapsed=Date.now()-startAt;"
        "var remain=Math.max(0,Math.ceil((remainMs-elapsed)/1000));"
        "if(remain<=0){left.textContent='00:00:00';expiry.classList.add('expired');"
        "expiry.textContent='分享链接已过期';"
        "if(player&&!player.paused){player.pause();}"
        "if(notice.hidden){notice.textContent='链接已过期，请重新获取分享链接';notice.hidden=false;}"
        "clearInterval(timer);return;}"
        "var h=Math.floor(remain/3600),m=Math.floor((remain%3600)/60),s=remain%60;"
        "left.textContent=pad(h)+':'+pad(m)+':'+pad(s);"
        "}"
        "var timer=setInterval(tick,1000);tick();"
        "if(player){player.addEventListener('error',function(){"
        "notice.textContent='视频无法播放，链接可能已过期或已撤销';notice.hidden=false;});}"
        "})();"
        "</script></body></html>"
    )


@public_router.api_route("/s/{token}", methods=["GET", "HEAD"])
def share_page(token: str, request: Request):
    try:
        share, video = _active_share(request, token)
        if _available_media_path(request, video["id"]) is None:
            raise ShareError(410, "分享视频不可用")
    except ShareError as err:
        body = _error_page(err.status_code, err.message)
        return HTMLResponse(body, status_code=err.status_code, headers=PAGE_HEADERS)
    if request.method == "HEAD":
        return Response(status_code=200,
                        headers={**PAGE_HEADERS, "Content-Type": "text/html; charset=utf-8"})
    return HTMLResponse(_public_page(share, video), headers=PAGE_HEADERS)
