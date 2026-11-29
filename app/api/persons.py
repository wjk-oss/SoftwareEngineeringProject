# AI 辅助生成（DeepSeek CodeBuddy）— 简单 CRUD
"""人员档案、身份绑定与人员时间线接口。"""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Query

from app import repository
from app.api import ApiError, get_db
from app.schemas import BindRequest, PersonCreate, success
from app.utils import parse_iso, to_iso, utc_now

router = APIRouter(prefix="/api/identity", tags=["identity"])


@router.post("/persons")
def create_person(
    body: PersonCreate,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """新增人员档案；employee_no 唯一。"""
    try:
        person_id = repository.create_person(
            conn,
            name=body.name,
            employee_no=body.employee_no,
            department=body.department,
            photo_path=body.photo_path,
            created_at=to_iso(utc_now()) or "",
        )
        conn.commit()
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise ApiError("employee_no 已存在", status_code=400) from exc
    return success({"person_id": person_id})


@router.get("/persons")
def list_persons(conn: sqlite3.Connection = Depends(get_db)) -> dict:
    return success({"items": repository.list_persons(conn)})


@router.post("/bind")
def bind_person(
    body: BindRequest,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """把 track 绑定到人员；同一组合重复绑定会复用原记录。"""
    if repository.get_person(conn, body.person_id) is None:
        raise ApiError("人员不存在", status_code=404)
    if repository.get_track(conn, body.track_id) is None:
        raise ApiError("轨迹不存在", status_code=404)

    binding_id, _created = repository.create_binding(
        conn,
        person_id=body.person_id,
        track_id=body.track_id,
        method=body.method,
        confidence=body.confidence,
        confirmed_by=body.method,
        created_at=to_iso(utc_now()) or "",
    )
    # 让轨迹和已产生事件都带上人员 id，时间线才能查到
    repository.update_track_person(conn, body.track_id, body.person_id)
    repository.update_events_person(conn, body.track_id, body.person_id)
    conn.commit()
    return success(
        {
            "binding_id": binding_id,
            "person_id": body.person_id,
            "track_id": body.track_id,
        }
    )


@router.get("/persons/{person_id}/timeline")
def person_timeline(
    person_id: int,
    start: str | None = Query(default=None),
    end: str | None = Query(default=None),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """查询某人员的行为事件时间线，可按时间范围过滤。"""
    if repository.get_person(conn, person_id) is None:
        raise ApiError("人员不存在", status_code=404)

    try:
        start_dt = parse_iso(start)
        end_dt = parse_iso(end)
    except ValueError as exc:
        raise ApiError("时间格式错误，应为 ISO-8601", status_code=400) from exc

    items = repository.list_person_events(
        conn,
        person_id=person_id,
        start=to_iso(start_dt),
        end=to_iso(end_dt),
    )
    return success({"person_id": person_id, "items": items})
