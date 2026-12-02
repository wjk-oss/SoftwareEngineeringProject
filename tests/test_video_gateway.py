# AI 辅助生成（DeepSeek CodeBuddy）— 测试代码
"""CameraWorker 线程生命周期测试：重点验证慢处理时不会“假停止”。"""
from __future__ import annotations

import threading

from app.services.video_gateway import CameraWorker, MockFrameSource


class SlowService:
    """process_frame 会阻塞，直到测试显式 release。"""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.frames = 0

    def process_frame(self, camera_id, frame_bytes, now=None):
        self.frames += 1
        self.entered.set()
        self.release.wait(timeout=5)
        return {"boxes": [], "tracks": [], "events": []}


def test_stop_reports_timeout_and_keeps_thread_reference() -> None:
    service = SlowService()
    worker = CameraWorker(
        camera_id=1,
        frame_source=MockFrameSource(),
        service=service,
        fps=100,
        keyframe_interval=0,
    )
    worker.start()
    try:
        assert service.entered.wait(2), "工作线程没有开始处理帧"
        assert worker.status()["online"] is True

        # 处理线程还阻塞在 process_frame 中，短 timeout 绝不能假装停止
        assert worker.stop(timeout=0.05) is False
        assert worker.is_alive() is True
        assert worker.status()["online"] is True

        # 放行后再次 stop，必须确认线程已经退出
        service.release.set()
        assert worker.stop(timeout=2.0) is True
        assert worker.is_alive() is False
        assert worker.status()["online"] is False
    finally:
        service.release.set()
        worker.stop(timeout=2.0)
