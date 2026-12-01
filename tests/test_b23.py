"""B站短链（b23.tv / bili2233.cn）识别与解析测试。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from apps.adapters import resolve_adapter
from apps.adapters.bilibili import BilibiliAdapter


def test_resolve_b23_returns_bilibili():
    a = resolve_adapter("https://b23.tv/oodi484")
    assert isinstance(a, BilibiliAdapter)


def test_resolve_bili2233_returns_bilibili():
    a = resolve_adapter("https://bili2233.cn/abc123")
    assert isinstance(a, BilibiliAdapter)


@pytest.mark.asyncio
async def test_can_handle_short_links():
    a = BilibiliAdapter()
    assert await a.can_handle("https://b23.tv/x") is True
    assert await a.can_handle("https://bili2233.cn/y") is True


@pytest.mark.asyncio
async def test_canonical_noop_for_full_url():
    a = BilibiliAdapter()
    u = "https://www.bilibili.com/video/BV1xx411c7mD"
    assert await a._canonical_url(u) == u
