"""Web Push 订阅 API。"""
from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel

router = APIRouter(prefix="/api/push", tags=["push"])


def _svc(request: Request):
    return request.app.state.push


@router.get("/public-key")
def public_key(request: Request) -> dict:
    return {"ok": True, "publicKey": _svc(request).public_key}


class SubscribeIn(BaseModel):
    endpoint: str
    keys: dict = {}
    ua: str | None = None


@router.post("/subscribe")
def subscribe(body: SubscribeIn, request: Request) -> dict:
    keys = body.keys or {}
    _svc(request).subscribe(body.endpoint, keys.get("p256dh", ""),
                            keys.get("auth", ""), body.ua or "")
    return {"ok": True}


class UnsubscribeIn(BaseModel):
    endpoint: str


@router.delete("/unsubscribe")
def unsubscribe(body: UnsubscribeIn, request: Request) -> dict:
    _svc(request).unsubscribe(body.endpoint)
    return {"ok": True}
