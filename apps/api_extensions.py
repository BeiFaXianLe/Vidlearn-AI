"""Private extension gateway for the single-user login mode."""
from __future__ import annotations

import hmac
import threading
from typing import Annotated

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from apps.core.auth_gate import COOKIE, _cfg, _token
from apps.core.extensions import (
    LOCK, Candidates, Matches, Model, Panel, Registry, Slug, Unavailable,
)

router = APIRouter(prefix="/api/extensions")
RUN_LIMIT = threading.BoundedSemaphore(4)


class Configure(Model):
    id: Slug
    enabled: bool
    grants: list[str] = Field(max_length=8)
    revision: str


class Run(Model):
    id: Slug
    action: Slug
    values: dict[Slug, Annotated[str, Field(max_length=4000)]] = Field(max_length=10)
    video_id: str | None = Field(default=None, max_length=128)
    revision: str


def reply(body, status=200):
    return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


def stale():
    return reply({"detail": "插件或字幕已变化，请刷新后重试"}, 409)


def snapshot(state, video_id):
    with state.db_lock:
        video = state.db.execute("SELECT duration_ms FROM videos WHERE id=?", (video_id,)).fetchone()
        if not video:
            raise ValueError
        rows = state.db.execute(
            "SELECT start_ms,end_ms,text FROM transcript_segments WHERE video_id=? "
            "ORDER BY start_ms,id LIMIT 50001", (video_id,))
        cues = []
        size = 0
        for row in rows:
            size += len(row["text"].encode())
            if len(cues) >= 50000 or size > 4_000_000:
                raise Unavailable
            cues.append(dict(row))
        return video["duration_ms"], cues


def run(state, user, registry, command):
    name = command.id
    if name not in registry.active:
        return reply({"detail": "插件未启用"}, 403)
    action = next((a for a in registry.packages[name].info.actions if a.id == command.action), None)
    if not action or (action.slot == "player") != bool(command.video_id):
        raise ValueError
    values = command.values
    if set(values) == {"remove_id"}:
        if "storage" not in registry.active[name] or not values["remove_id"]:
            raise ValueError
    elif (values.keys() - {field.id for field in action.fields}
          or any(field.required and not values.get(field.id, "").strip() for field in action.fields)):
        raise ValueError
    payload = {"action": action.id, "values": values}
    source = None
    grants = registry.active[name]
    if command.video_id and "subtitles" in grants:
        source = snapshot(state, command.video_id)
        payload["cues"] = source[1]

    def current():
        with LOCK:
            return Registry(state.settings.data_root, user).revision == command.revision

    providers = [key for key in registry.active if key != name and
                 "match.v1" in registry.packages[key].info.provides]
    if "match.v1" in grants and len(providers) == 1:
        try:
            candidates = registry.call(name, dict(payload, action="_candidates"), Candidates)
            if not current():
                return stale()
            result = registry.call(providers[0], dict(action="_match", **candidates.model_dump()), Matches)
            if result.matches.keys() <= set(candidates.candidates):
                payload.update(result.model_dump())
        except Unavailable:
            pass
    if not current():
        return stale()
    panel = registry.call(name, payload, Panel)
    if (source is not None and source != snapshot(state, command.video_id)) or not current():
        return stale()
    starts = {cue["start_ms"] for cue in source[1]} if source else set()
    for row in panel.rows:
        if row.start_ms is not None and (row.start_ms not in starts
                or (source[0] and row.start_ms >= source[0])):
            raise Unavailable
    return reply(panel.model_dump(exclude_none=True))


def dispatch(state, user, operation, body):
    try:
        with LOCK:
            registry = Registry(state.settings.data_root, user)
            if operation == "list":
                return reply(registry.describe())
            command = (Configure if operation == "configure" else Run).model_validate_json(body)
            if registry.revision != command.revision:
                return stale()
            if isinstance(command, Configure):
                if command.id not in registry.packages:
                    raise ValueError
                registry.configure(command.id, command.enabled, command.grants)
                return reply(Registry(state.settings.data_root, user).describe())
        if not RUN_LIMIT.acquire(blocking=False):
            raise Unavailable
        try:
            return run(state, user, registry, command)
        finally:
            RUN_LIMIT.release()
    except (ValueError, TypeError, RecursionError):
        return reply({"detail": "请检查插件配置、权限或输入内容"}, 400)
    except (OSError, Unavailable):
        return reply({"detail": "插件暂不可用，原有功能不受影响"}, 503)


@router.post("/{operation}")
async def gateway(operation: str, request: Request):
    user, password, secret = _cfg()
    if (not user or not password or len(secret) < 32 or secret == "vidlearn-auth-secret"
            or not hmac.compare_digest(request.cookies.get(COOKIE, "").encode(), _token().encode())
            or request.headers.get("origin") != f"{request.url.scheme}://{request.url.netloc}"
            or request.headers.get("x-vidlearn-extension") != "1"):
        return reply({"detail": "插件需要登录、独立密钥和同源访问"}, 403)
    if operation not in {"list", "configure", "run"}:
        return reply({"detail": "未知操作"}, 404)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 65536:
            return reply({"detail": "请求过大"}, 413)
        body.extend(chunk)
    return await run_in_threadpool(dispatch, request.app.state, user, operation, bytes(body))
