# AI 辅助生成（DeepSeek CodeBuddy）— 简单 CRUD
"""行为事件查询接口。"""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Query

from app import repository
from app.api import ApiError, get_db
from app.schemas import success
from app.utils import parse_iso, to_iso

router = APIRouter(prefix="/api/behavior", tags=["behavior"])


@router.get("/events")
def list_behavior_events(
    person_id: int | None = Query(default=None),
    behavior_type: str | None = Query(default=None, alias="type"),
    start: str | None = Query(default=None),
    end: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """分页查询行为事件；page 从 1 开始，page_size 默认 20。"""
    try:
        start_dt = parse_iso(start)
        end_dt = parse_iso(end)
    except ValueError as exc:
        raise ApiError("时间格式错误，应为 ISO-8601", status_code=400) from exc

    total, items = repository.list_events(
        conn,
        person_id=person_id,
        behavior_type=behavior_type,
        start=to_iso(start_dt),
        end=to_iso(end_dt),
        page=page,
        page_size=page_size,
    )
    return success(
        {
            "total": total,
            "page": page,
            "page_size": page_size,
            "items": items,
        }
    )
