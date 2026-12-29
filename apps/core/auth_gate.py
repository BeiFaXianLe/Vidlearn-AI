"""服务器部署用的简单登录门（用户名/密码 + 签名 Cookie）。

由环境变量启用：VIDLEARN_AUTH_USER / VIDLEARN_AUTH_PASS / VIDLEARN_AUTH_SECRET。
未设置用户名或密码时不启用（保持本地免登录）。
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.middleware.base import BaseHTTPMiddleware

COOKIE = "vl_session"

# 匿名公开分享路径（仅 GET/HEAD）：/s/{token}、/api/share/{token}、/api/share/{token}/media。
# 管理端 /api/shares 及 /api/share 的其他方法绝不在此列。
PUBLIC_SHARE_RE = re.compile(r"^/s/[^/]+$|^/api/share/[^/]+(?:/media)?$")


def is_public_share_request(method: str, path: str) -> bool:
    return method in ("GET", "HEAD") and bool(PUBLIC_SHARE_RE.match(path))


def _cfg() -> tuple[str, str, str]:
    user = (os.environ.get("VIDLEARN_AUTH_USER") or "").strip()
    pwd = (os.environ.get("VIDLEARN_AUTH_PASS") or "").strip()
    secret = (os.environ.get("VIDLEARN_AUTH_SECRET") or "vidlearn-auth-secret").strip() or "vidlearn-auth-secret"
    return user, pwd, secret


def _token() -> str:
    _, _, secret = _cfg()
    return hmac.new(secret.encode(), b"authenticated", hashlib.sha256).hexdigest()


LOGIN_PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>VidLearn AI · 登录</title>
<style>
 body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
   background:linear-gradient(160deg,#eef1ff,#f7f9ff);font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;color:#1f2430}
 .box{width:340px;background:#fff;border:1px solid #e6e9f2;border-radius:16px;padding:28px 26px;
   box-shadow:0 12px 40px rgba(40,60,120,.10)}
 h1{margin:0 0 4px;font-size:20px;letter-spacing:.3px}
 p.sub{margin:0 0 20px;color:#8a93a6;font-size:12.5px}
 label{display:block;font-size:12.5px;color:#465166;margin-bottom:14px}
 input{display:block;width:100%;box-sizing:border-box;margin-top:6px;padding:10px 12px;border:1px solid #dfe3ee;
   border-radius:10px;font-size:14px;outline:none}
 input:focus{border-color:#b9c4ff;box-shadow:0 0 0 3px #eef1ff}
 button{width:100%;padding:11px;border:0;border-radius:10px;background:#536dfe;color:#fff;font-size:14.5px;font-weight:600;cursor:pointer}
 button:hover{background:#4560f0}
 .err{margin:0 0 14px;padding:9px 11px;border-radius:9px;background:#fff1f1;color:#d23c3c;font-size:12.5px}
</style></head><body>
<div class="box">
 <h1>VidLearn AI</h1><p class="sub">本地视频知识工作台 · 请登录</p>
 {{ERR}}
 <form method="post" action="/login">
   <label>用户名<input name="username" autocomplete="username" autofocus></label>
   <label>密码<input type="password" name="password" autocomplete="current-password"></label>
   <button type="submit">登录</button>
 </form>
</div></body></html>"""


class AuthGate(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        user, pwd, _ = _cfg()
        if not user or not pwd:
            return await call_next(request)
        path = request.url.path
        if (path == "/login" or path.startswith("/assets") or path == "/api/health"
                or path in ("/manifest.webmanifest", "/sw.js") or path.startswith("/icons")):
            return await call_next(request)
        if is_public_share_request(request.method, path):
            return await call_next(request)
        if request.cookies.get(COOKIE) == _token():
            return await call_next(request)
        if path.startswith("/api/"):
            return JSONResponse({"detail": "未登录"}, status_code=401, headers={"Cache-Control": "no-store"})
        return RedirectResponse("/login", status_code=302)


router = APIRouter()


@router.get("/login", response_class=HTMLResponse)
def login_page(error: int = 0):
    user, pwd, _ = _cfg()
    if not user or not pwd:
        return RedirectResponse("/", status_code=302)
    err = '<div class="err">用户名或密码错误</div>' if error else ""
    return HTMLResponse(LOGIN_PAGE.replace("{{ERR}}", err))


@router.post("/login")
def login_submit(request: Request, username: str = Form(""), password: str = Form("")):
    user, pwd, _ = _cfg()
    if username == user and password == pwd:
        resp = RedirectResponse("/", status_code=303)
        # HTTP 入口（如直连 8000）不能带 Secure，否则浏览器不会回传 cookie，登录会立刻被弹回登录页。
        # HTTPS 直接访问或经 nginx 反代（X-Forwarded-Proto=https）时仍保持 Secure。
        secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
        resp.set_cookie(COOKIE, _token(), httponly=True, samesite="lax",
                        secure=secure, max_age=30 * 24 * 3600, path="/")
        return resp
    return RedirectResponse("/login?error=1", status_code=303)


def install(app) -> None:
    app.add_middleware(AuthGate)
    app.include_router(router)
