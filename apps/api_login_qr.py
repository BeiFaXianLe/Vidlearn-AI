"""平台扫码登录 API（B站；抖音见后续版本）。

B站走官方 passport 扫码接口：生成二维码 → 手机 B站 App 扫码 → 轮询拿到 Cookie 落库。
二维码以 SVG data URL 返回，前端直接 <img src> 展示。
"""
from __future__ import annotations

import base64
import io

import httpx
import qrcode
import qrcode.image.svg
from fastapi import APIRouter, HTTPException, Request

router = APIRouter(prefix="/api/login", tags=["login"])

GEN_URL = "https://passport.bilibili.com/x/passport-login/web/qrcode/generate"
POLL_URL = "https://passport.bilibili.com/x/passport-login/web/qrcode/poll"
# passport 接口对 python-httpx 默认 UA 返回 HTTP 412 拦截页，需带浏览器 UA
_HEADERS = {"User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                           "(KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36")}
_COOKIE_NAMES = ("SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5")


def qr_data_url(text: str) -> str:
    img = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage)
    buf = io.BytesIO()
    img.save(buf)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return "data:image/svg+xml;base64," + b64


async def generate_qr() -> dict:
    """向 B站 申请登录二维码。返回 {ok, key, url, message}。"""
    try:
        async with httpx.AsyncClient(timeout=12) as c:
            r = await c.get(GEN_URL, headers=_HEADERS)
            data = r.json()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "message": f"申请二维码失败: {str(e)[:120]}"}
    if data.get("code") != 0:
        return {"ok": False, "message": data.get("message") or "申请二维码失败"}
    d = data.get("data") or {}
    return {"ok": True, "key": d.get("qrcode_key", ""), "url": d.get("url", "")}


async def poll_qr(key: str) -> dict:
    """轮询扫码状态。返回 {status, message, cookie}。"""
    try:
        async with httpx.AsyncClient(timeout=12) as c:
            r = await c.get(POLL_URL, params={"qrcode_key": key}, headers=_HEADERS)
            data = r.json()
            cookies = {n: r.cookies.get(n) for n in _COOKIE_NAMES if r.cookies.get(n)}
    except Exception as e:  # noqa: BLE001
        return {"status": "pending", "message": f"轮询失败: {str(e)[:120]}", "cookie": None}
    if data.get("code") != 0:
        return {"status": "pending", "message": data.get("message") or "轮询失败", "cookie": None}
    d = data.get("data") or {}
    code = d.get("code")
    if code == 0:
        cookie = "; ".join(f"{k}={v}" for k, v in cookies.items())
        if not cookie:
            return {"status": "pending", "message": "登录成功但未取到 Cookie，请重试", "cookie": None}
        return {"status": "success", "message": "登录成功", "cookie": cookie}
    if code == 86090:
        return {"status": "scanned", "message": "已扫码，请在手机上确认", "cookie": None}
    if code == 86038:
        return {"status": "expired", "message": "二维码已过期", "cookie": None}
    return {"status": "pending", "message": "等待扫码", "cookie": None}


@router.get("/bilibili/qr")
async def bilibili_qr() -> dict:
    g = await generate_qr()
    if not g.get("ok"):
        return {"ok": False, "message": g.get("message", "申请二维码失败")}
    return {"ok": True, "key": g["key"], "url": g["url"],
            "image_data_url": qr_data_url(g["url"])}


@router.get("/bilibili/qr/status")
async def bilibili_qr_status(key: str, request: Request) -> dict:
    if not key:
        raise HTTPException(status_code=400, detail="缺少 key")
    st = await poll_qr(key)
    if st["status"] == "success" and st.get("cookie"):
        from apps.core.credentials import FileCredentialProvider
        prov = FileCredentialProvider(request.app.state.settings.data_root / "credentials")
        try:
            prov.set("bilibili", st["cookie"])
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "status": "pending", "message": f"保存登录态失败: {str(e)[:120]}"}
    return {"ok": True, "status": st["status"], "message": st["message"]}


# ---------------- 抖音扫码（服务器浏览器二维码转发） ----------------
def _douyin_profile(request: Request) -> str:
    from pathlib import Path
    st = request.app.state.settings
    d = (st.douyin_profile_dir or "").strip()
    return str(Path(d) if d else Path(st.data_root) / "browsers" / "douyin")


@router.post("/douyin/qr")
def douyin_qr(request: Request) -> dict:
    from apps.core import douyin_qr
    try:
        r = douyin_qr.start(_douyin_profile(request))
        return {"ok": True, "session": r["session"], "image_data_url": r["image_data_url"]}
    except douyin_qr.DouyinQRUnavailable as e:
        return {"ok": False, "code": "no_browser", "message": str(e)[:160]}


@router.get("/douyin/qr/status")
def douyin_qr_status(session: str, request: Request) -> dict:
    if not session:
        raise HTTPException(status_code=400, detail="缺少 session")
    from apps.core import douyin_qr
    s = douyin_qr.status(session)
    if s["status"] == "success" and s.get("cookie"):
        from apps.core.credentials import FileCredentialProvider
        prov = FileCredentialProvider(request.app.state.settings.data_root / "credentials")
        try:
            prov.set("douyin", s["cookie"])
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "status": "pending", "message": f"保存登录态失败: {str(e)[:120]}"}
    return {"ok": True, "status": s["status"], "message": s["message"]}


@router.post("/douyin/qr/cancel")
def douyin_qr_cancel(session: str) -> dict:
    from apps.core import douyin_qr
    douyin_qr.cancel(session)
    return {"ok": True}
