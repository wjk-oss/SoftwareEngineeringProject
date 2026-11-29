# AI 辅助生成（DeepSeek CodeBuddy）— 简单 CRUD
"""摄像头相关接口：配置管理、启停、状态、单帧同步检测。"""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from starlette.concurrency import run_in_threadpool

from app import repository
from app.api import ApiError, get_db
from app.schemas import CameraCreate, CameraUpdate, success
from app.utils import to_iso, utc_now

router = APIRouter(prefix="/api/video", tags=["cameras"])

# 单帧上传上限：演示场景 10 MB 足够，避免无界读取造成内存压力。
MAX_FRAME_BYTES = 10 * 1024 * 1024

# 数据库里 camera.status 用整数表示，API 层转成可读字符串
STATUS_OFFLINE = 0
STATUS_CONNECTING = 1
STATUS_RUNNING = 2


def _status_text(status: int) -> str:
    return {
        STATUS_OFFLINE: "offline",
        STATUS_CONNECTING: "connecting",
        STATUS_RUNNING: "running",
    }.get(int(status), "offline")


def _camera_dict(row: dict) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "rtsp_url": row["rtsp_url"],
        "location": row["location"],
        "status": _status_text(row["status"]),
        "created_at": row["created_at"],
    }


@router.post("/cameras")
def create_camera(
    body: CameraCreate,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """新增摄像头；enabled=True 时返回 connecting，否则 offline。"""
    status = STATUS_CONNECTING if body.enabled else STATUS_OFFLINE
    camera_id = repository.create_camera(
        conn,
        name=body.name,
        rtsp_url=body.rtsp_url,
        location=body.location,
        status=status,
        created_at=to_iso(utc_now()) or "",
    )
    conn.commit()
    return success({"camera_id": camera_id, "status": _status_text(status)})


@router.get("/cameras")
def list_cameras(conn: sqlite3.Connection = Depends(get_db)) -> dict:
    rows = repository.list_cameras(conn)
    return success({"items": [_camera_dict(row) for row in rows]})


@router.put("/cameras/{camera_id}")
def update_camera(
    camera_id: int,
    body: CameraUpdate,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """修改摄像头配置。enabled=False 会顺带停止已运行的工作线程。"""
    camera = repository.get_camera(conn, camera_id)
    if camera is None:
        raise ApiError("摄像头不存在", status_code=404)

    workers = request.app.state.workers
    if body.enabled:
        status = (
            STATUS_RUNNING if workers.status(camera_id)["online"] else STATUS_CONNECTING
        )
    else:
        if not workers.stop(camera_id):
            raise ApiError(
                "摄像头工作线程未能在超时内退出，请稍后重试", status_code=409
            )
        status = STATUS_OFFLINE

    repository.update_camera(
        conn,
        camera_id=camera_id,
        name=body.name,
        rtsp_url=body.rtsp_url,
        location=body.location,
        status=status,
    )
    conn.commit()
    return success({"camera_id": camera_id, "status": _status_text(status)})


@router.post("/cameras/{camera_id}/start")
def start_camera(
    camera_id: int,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """启动工作线程（幂等）。"""
    camera = repository.get_camera(conn, camera_id)
    if camera is None:
        raise ApiError("摄像头不存在", status_code=404)

    try:
        request.app.state.workers.start(camera_id, camera["rtsp_url"])
    except RuntimeError as exc:
        # 例如未安装 opencv-python 或 RTSP 打不开
        raise ApiError(str(exc), status_code=400) from exc

    repository.update_camera_status(conn, camera_id, STATUS_RUNNING)
    conn.commit()
    return success({"camera_id": camera_id, "status": "running"})


@router.post("/cameras/{camera_id}/stop")
def stop_camera(
    camera_id: int,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """停止工作线程（幂等）；线程未在超时内退出时明确返回 409。"""
    camera = repository.get_camera(conn, camera_id)
    if camera is None:
        raise ApiError("摄像头不存在", status_code=404)

    if not request.app.state.workers.stop(camera_id):
        raise ApiError(
            "摄像头工作线程未能在超时内退出，请稍后重试", status_code=409
        )
    repository.update_camera_status(conn, camera_id, STATUS_OFFLINE)
    conn.commit()
    return success({"camera_id": camera_id, "status": "stopped"})


@router.get("/cameras/{camera_id}/status")
def camera_status(
    camera_id: int,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """查询工作线程运行状态。"""
    camera = repository.get_camera(conn, camera_id)
    if camera is None:
        raise ApiError("摄像头不存在", status_code=404)

    worker_status = request.app.state.workers.status(camera_id)
    return success(
        {
            "camera_id": camera_id,
            "online": bool(worker_status["online"]),
            "fps": worker_status["fps"],
            "last_frame_at": to_iso(worker_status["last_frame_at"]),
            "queue_len": worker_status["queue_len"],
        }
    )


@router.post("/cameras/{camera_id}/detect")
async def detect_frame(
    camera_id: int,
    request: Request,
    image: UploadFile = File(...),
    threshold: float | None = Form(default=None),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    """上传一帧图片，同步执行 检测 -> 跟踪 -> 行为 -> 事件，并返回结果。"""
    camera = repository.get_camera(conn, camera_id)
    if camera is None:
        raise ApiError("摄像头不存在", status_code=404)
    if threshold is not None and not 0.0 <= threshold <= 1.0:
        raise ApiError("threshold 必须在 0~1 之间", status_code=400)

    frame_bytes = await image.read()
    if not frame_bytes:
        raise ApiError("上传图片为空", status_code=400)
    if len(frame_bytes) > MAX_FRAME_BYTES:
        raise ApiError("上传图片超过 10 MB 限制", status_code=413)

    result = await run_in_threadpool(
        request.app.state.service.process_frame,
        camera_id,
        frame_bytes,
        None,
        threshold,
    )
    return success(result)
