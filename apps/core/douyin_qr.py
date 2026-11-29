"""抖音扫码登录：服务器浏览器打开抖音登录页，截二维码转发手机；扫码后导出 Cookie。

实现方式：用同步 Playwright 在独立线程里跑（避免与 FastAPI 事件循环冲突），
控制器通过带锁的会话表读取状态。服务器无可用 Chromium 时抛 DouyinQRUnavailable，
由前端降级为「去电脑更新」。
"""
from __future__ import annotations

import base64
import threading
import time
import uuid

_SESSIONS: dict[str, dict] = {}
_LOCK = threading.Lock()

LOGIN_URL = "https://www.douyin.com/"
_WANT = ("douyin.com", "ttwid.cn", "iesdouyin.com")


class DouyinQRUnavailable(Exception):
    """无可用浏览器 / 启动失败。"""


def _available() -> bool:
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
    except Exception:
        return False
    try:
        from apps.core import douyin_browser
        return bool(douyin_browser.find_chrome())
    except Exception:
        return False


class _Worker(threading.Thread):
    def __init__(self, sid: str, profile_dir: str) -> None:
        super().__init__(daemon=True)
        self.sid = sid
        self.profile_dir = profile_dir

    def _set(self, **kw) -> None:
        with _LOCK:
            self._sess().update(kw)

    def _sess(self) -> dict:
        return _SESSIONS[self.sid]

    def _grab_qr(self, page) -> bytes:
        for sel in ["canvas", "img[src^='data:image']", "[class*='qrcode']", "[class*='scan']"]:
            try:
                el = page.query_selector(sel)
                if el:
                    return el.screenshot()
            except Exception:
                continue
        return page.screenshot()

    @staticmethod
    def _logged_in(cookies) -> bool:
        names = {c.get("name") for c in cookies}
        return bool(names & {"sessionid", "sessionid_ss", "sid_tt"})

    @staticmethod
    def _filtered(cookies):
        return [c for c in cookies
                if any(w in (c.get("domain") or "") for w in _WANT)]

    def run(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
            from apps.core import douyin_browser

            douyin_browser.ensure_playwright_temp()
            with sync_playwright() as p:
                kwargs = {"headless": True,
                          "args": ["--disable-blink-features=AutomationControlled",
                                   "--disable-dev-shm-usage"]}
                bp = douyin_browser.find_chrome()
                if bp:
                    kwargs["executable_path"] = bp
                ctx = p.chromium.launch_persistent_context(self.profile_dir, **kwargs)
                try:
                    page = ctx.pages[0] if ctx.pages else ctx.new_page()
                    page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=45000)
                    page.wait_for_timeout(3000)
                    png = self._grab_qr(page)
                    self._set(image=base64.b64encode(png).decode("ascii"), status="pending")

                    deadline = time.time() + 180
                    while time.time() < deadline:
                        if self._sess().get("cancelled"):
                            break
                        page.wait_for_timeout(2000)
                        cookies = ctx.cookies()
                        if self._logged_in(cookies):
                            cookie = "; ".join(f"{c['name']}={c['value']}"
                                               for c in self._filtered(cookies))
                            self._set(cookie=cookie, status="success")
                            break
                        try:
                            png2 = self._grab_qr(page)
                            self._set(image=base64.b64encode(png2).decode("ascii"))
                        except Exception:
                            pass
                    with _LOCK:
                        s = self._sess()
                        if s["status"] == "pending":
                            s["status"] = "cancelled" if s.get("cancelled") else "expired"
                finally:
                    ctx.close()
        except Exception as e:  # noqa: BLE001
            self._set(status="error", message=str(e)[:160])
        finally:
            self._set(closed=True)


def start(profile_dir: str) -> dict:
    """启动扫码会话，阻塞等待二维码（最多约 20s）。返回 {session, image_data_url}。"""
    if not _available():
        raise DouyinQRUnavailable("服务器无可用的 Chromium 浏览器")
    sid = uuid.uuid4().hex
    with _LOCK:
        _SESSIONS[sid] = {"status": "pending", "image": None, "cookie": None,
                          "message": "", "created": time.time(),
                          "cancelled": False, "closed": False}
    _Worker(sid, profile_dir).start()
    deadline = time.time() + 20
    while time.time() < deadline:
        with _LOCK:
            s = dict(_SESSIONS[sid])
        if s.get("image"):
            return {"session": sid, "image_data_url": "data:image/png;base64," + s["image"]}
        if s["status"] == "error":
            raise DouyinQRUnavailable(s.get("message") or "启动浏览器失败")
        time.sleep(0.5)
    raise DouyinQRUnavailable("获取二维码超时")


def status(sid: str) -> dict:
    with _LOCK:
        s = _SESSIONS.get(sid)
        if not s:
            return {"status": "expired", "message": "会话不存在", "cookie": None}
        return {"status": s["status"], "message": s.get("message", ""), "cookie": s.get("cookie")}


def cancel(sid: str) -> None:
    with _LOCK:
        s = _SESSIONS.get(sid)
        if s:
            s["cancelled"] = True
            s["status"] = "cancelled"
