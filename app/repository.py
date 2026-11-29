# AI 辅助生成（DeepSeek CodeBuddy）— 复杂业务模块
"""数据访问层（Repository）。

约定：
- 所有 SQL 都使用 ? 占位符，禁止拼接用户输入，避免 SQL 注入；
- 时间统一由调用方以 ISO-8601 字符串传入；
- 本层不 commit，由调用方（API / VideoService）控制事务。
"""
from __future__ import annotations

import sqlite3
from typing import Any

# ---------------------------------------------------------------------------
# 摄像头
# ---------------------------------------------------------------------------


def create_camera(
    conn: sqlite3.Connection,
    *,
    name: str,
    rtsp_url: str,
    location: str | None,
    status: int,
    created_at: str,
) -> int:
    cursor = conn.execute(
        "INSERT INTO camera (name, rtsp_url, location, status, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (name, rtsp_url, location, status, created_at),
    )
    return int(cursor.lastrowid)


def list_cameras(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM camera ORDER BY id ASC").fetchall()
    return [dict(row) for row in rows]


def get_camera(conn: sqlite3.Connection, camera_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM camera WHERE id = ?", (camera_id,)).fetchone()
    return dict(row) if row is not None else None


def update_camera(
    conn: sqlite3.Connection,
    *,
    camera_id: int,
    name: str,
    rtsp_url: str,
    location: str | None,
    status: int,
) -> bool:
    cursor = conn.execute(
        "UPDATE camera SET name = ?, rtsp_url = ?, location = ?, status = ? WHERE id = ?",
        (name, rtsp_url, location, status, camera_id),
    )
    return cursor.rowcount > 0


def update_camera_status(conn: sqlite3.Connection, camera_id: int, status: int) -> None:
    conn.execute("UPDATE camera SET status = ? WHERE id = ?", (status, camera_id))


# ---------------------------------------------------------------------------
# 人员
# ---------------------------------------------------------------------------


def create_person(
    conn: sqlite3.Connection,
    *,
    name: str,
    employee_no: str,
    department: str | None,
    photo_path: str | None,
    created_at: str,
) -> int:
    cursor = conn.execute(
        "INSERT INTO person (name, employee_no, department, photo_path, status, created_at) "
        "VALUES (?, ?, ?, ?, 1, ?)",
        (name, employee_no, department, photo_path, created_at),
    )
    return int(cursor.lastrowid)


def list_persons(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    # face_feature 是 BLOB，列表接口不返回，避免 JSON 序列化问题
    rows = conn.execute(
        "SELECT id, name, employee_no, department, photo_path, status, created_at "
        "FROM person ORDER BY id ASC"
    ).fetchall()
    return [dict(row) for row in rows]


def get_person(conn: sqlite3.Connection, person_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT id, name, employee_no, department, photo_path, status, created_at "
        "FROM person WHERE id = ?",
        (person_id,),
    ).fetchone()
    return dict(row) if row is not None else None


# ---------------------------------------------------------------------------
# 轨迹
# ---------------------------------------------------------------------------


def create_track(
    conn: sqlite3.Connection,
    *,
    camera_id: int,
    start_time: str,
) -> int:
    cursor = conn.execute(
        "INSERT INTO track (camera_id, person_id, start_time, end_time, status) "
        "VALUES (?, NULL, ?, NULL, 1)",
        (camera_id, start_time),
    )
    return int(cursor.lastrowid)


def touch_track(conn: sqlite3.Connection, track_id: int, end_time: str) -> None:
    """刷新轨迹最后出现时间，并保持活跃状态。"""
    conn.execute(
        "UPDATE track SET end_time = ?, status = 1 WHERE id = ?",
        (end_time, track_id),
    )


def finish_track(conn: sqlite3.Connection, track_id: int, end_time: str) -> None:
    """跟踪器删除轨迹后，把数据库中的轨迹置为结束。"""
    conn.execute(
        "UPDATE track SET end_time = ?, status = 0 WHERE id = ?",
        (end_time, track_id),
    )


def get_track(conn: sqlite3.Connection, track_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM track WHERE id = ?", (track_id,)).fetchone()
    return dict(row) if row is not None else None


def update_track_person(
    conn: sqlite3.Connection, track_id: int, person_id: int
) -> None:
    conn.execute(
        "UPDATE track SET person_id = ? WHERE id = ?",
        (person_id, track_id),
    )


# ---------------------------------------------------------------------------
# 行为事件
# ---------------------------------------------------------------------------


def create_event(
    conn: sqlite3.Connection,
    *,
    track_id: int | None,
    person_id: int | None,
    behavior_type: str,
    start_time: str,
    end_time: str | None,
    confidence: float | None,
    snapshot_path: str | None,
    status: int,
    created_at: str,
) -> int:
    cursor = conn.execute(
        "INSERT INTO behavior_event "
        "(track_id, person_id, behavior_type, start_time, end_time, confidence, "
        " snapshot_path, status, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            track_id,
            person_id,
            behavior_type,
            start_time,
            end_time,
            confidence,
            snapshot_path,
            status,
            created_at,
        ),
    )
    return int(cursor.lastrowid)


def list_events(
    conn: sqlite3.Connection,
    *,
    person_id: int | None = None,
    behavior_type: str | None = None,
    start: str | None = None,
    end: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[int, list[dict[str, Any]]]:
    """分页查询行为事件；WHERE 片段都是固定字符串，值全部参数化。"""
    conditions: list[str] = []
    params: list[Any] = []
    if person_id is not None:
        conditions.append("person_id = ?")
        params.append(person_id)
    if behavior_type:
        conditions.append("behavior_type = ?")
        params.append(behavior_type)
    if start:
        conditions.append("start_time >= ?")
        params.append(start)
    if end:
        conditions.append("start_time <= ?")
        params.append(end)
    where_sql = (" WHERE " + " AND ".join(conditions)) if conditions else ""

    total = int(
        conn.execute(
            f"SELECT COUNT(*) FROM behavior_event{where_sql}", params
        ).fetchone()[0]
    )
    offset = (page - 1) * page_size
    rows = conn.execute(
        f"SELECT * FROM behavior_event{where_sql} "
        "ORDER BY start_time DESC, id DESC LIMIT ? OFFSET ?",
        [*params, page_size, offset],
    ).fetchall()
    return total, [dict(row) for row in rows]


def list_person_events(
    conn: sqlite3.Connection,
    *,
    person_id: int,
    start: str | None = None,
    end: str | None = None,
) -> list[dict[str, Any]]:
    """人员时间线：按事件开始时间正序返回。"""
    conditions = ["person_id = ?"]
    params: list[Any] = [person_id]
    if start:
        conditions.append("start_time >= ?")
        params.append(start)
    if end:
        conditions.append("start_time <= ?")
        params.append(end)
    where_sql = " WHERE " + " AND ".join(conditions)
    rows = conn.execute(
        "SELECT * FROM behavior_event" + where_sql + " ORDER BY start_time ASC, id ASC",
        params,
    ).fetchall()
    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# 身份绑定
# ---------------------------------------------------------------------------


def get_binding(
    conn: sqlite3.Connection, person_id: int, track_id: int
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM identity_binding WHERE person_id = ? AND track_id = ?",
        (person_id, track_id),
    ).fetchone()
    return dict(row) if row is not None else None


def create_binding(
    conn: sqlite3.Connection,
    *,
    person_id: int,
    track_id: int,
    method: str,
    confidence: float | None,
    confirmed_by: str | None,
    created_at: str,
) -> tuple[int, bool]:
    """创建绑定；同一 (person_id, track_id) 已存在时更新并返回原 id。

    返回 (binding_id, created)，created=False 表示复用已有绑定。
    """
    existing = get_binding(conn, person_id, track_id)
    if existing is not None:
        conn.execute(
            "UPDATE identity_binding SET method = ?, confidence = ?, confirmed_by = ? "
            "WHERE id = ?",
            (method, confidence, confirmed_by, existing["id"]),
        )
        return int(existing["id"]), False
    cursor = conn.execute(
        "INSERT INTO identity_binding "
        "(person_id, track_id, method, confidence, confirmed_by, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (person_id, track_id, method, confidence, confirmed_by, created_at),
    )
    return int(cursor.lastrowid), True


def get_person_id_for_track(
    conn: sqlite3.Connection, track_id: int
) -> int | None:
    """查询轨迹当前绑定的人员（没有绑定返回 None）。"""
    row = conn.execute(
        "SELECT person_id FROM identity_binding WHERE track_id = ? "
        "ORDER BY id DESC LIMIT 1",
        (track_id,),
    ).fetchone()
    return int(row["person_id"]) if row is not None else None


def update_events_person(
    conn: sqlite3.Connection, track_id: int, person_id: int
) -> None:
    """人工绑定后回填该轨迹已产生事件的 person_id，保证时间线查得到。"""
    conn.execute(
        "UPDATE behavior_event SET person_id = ? WHERE track_id = ?",
        (person_id, track_id),
    )
