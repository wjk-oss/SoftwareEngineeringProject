# AI 辅助生成（DeepSeek CodeBuddy）— 复杂业务模块
"""无摄像头演示：创建示例摄像头，按注入的时间连续处理若干模拟帧。

默认每 6 秒一帧、共 4 帧，固定使用同一份模拟图片字节，
这样跟踪器会认为是同一个人持续存在，从而在第 3 帧触发滞留事件。
"""
from __future__ import annotations

from datetime import datetime, timedelta

from app import repository
from app.config import Settings, load_settings
from app.db import get_connection, init_db
from app.services.behavior import BehaviorEngine
from app.services.detector import build_detector
from app.services.tracker import IoUTracker
from app.services.video_gateway import VideoService
from app.utils import to_iso, utc_now


def _pick_demo_frame(detector) -> bytes:
    """挑选一个能稳定检出至少 3 个行人的模拟帧字节串（便于演示聚集）。"""
    for index in range(200):
        candidate = f"demo-frame-{index}".encode("utf-8")
        if len(detector.detect(candidate)) >= 3:
            return candidate
    return b"demo-frame-0"


def simulate(
    settings: Settings | None = None,
    *,
    frames: int = 4,
    interval_seconds: float = 6.0,
    camera_name: str = "演示摄像头",
    rtsp_url: str = "mock://demo",
) -> dict:
    """运行一次模拟；返回 camera_id、每帧结果摘要与全部事件。"""
    settings = settings or load_settings()
    init_db(settings.db_path)

    detector = build_detector(settings)
    service = VideoService(
        settings=settings,
        detector=detector,
        tracker=IoUTracker(),
        behavior=BehaviorEngine(settings),
    )

    conn = get_connection(settings.db_path)
    try:
        camera_id = repository.create_camera(
            conn,
            name=camera_name,
            rtsp_url=rtsp_url,
            location="演示位置",
            status=0,
            created_at=to_iso(utc_now()) or "",
        )
        conn.commit()
    finally:
        conn.close()

    frame_bytes = _pick_demo_frame(detector)
    start_time: datetime = utc_now()
    frame_results: list[dict] = []
    all_events: list[dict] = []
    for index in range(frames):
        now = start_time + timedelta(seconds=index * interval_seconds)
        result = service.process_frame(camera_id, frame_bytes, now)
        frame_results.append(
            {
                "frame": index,
                "time": to_iso(now),
                "boxes": len(result["boxes"]),
                "tracks": len(result["tracks"]),
                "events": len(result["events"]),
            }
        )
        all_events.extend(result["events"])

    return {
        "camera_id": camera_id,
        "frame_bytes": frame_bytes.decode("utf-8", errors="replace"),
        "frames": frame_results,
        "events": all_events,
    }
