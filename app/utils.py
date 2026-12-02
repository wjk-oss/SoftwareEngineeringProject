# AI 辅助生成（DeepSeek CodeBuddy）— 简单 CRUD
"""时间处理小工具：应用内统一使用带时区的 UTC datetime。"""
from __future__ import annotations

from datetime import datetime, timezone


def utc_now() -> datetime:
    """返回当前 UTC 时间（aware datetime），便于测试注入替代。"""
    return datetime.now(timezone.utc)


def to_iso(value: datetime | None) -> str | None:
    """datetime -> ISO-8601 字符串；None 原样返回。"""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def parse_iso(value: str | None) -> datetime | None:
    """ISO-8601 字符串 -> aware datetime；支持结尾的 Z。"""
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed
