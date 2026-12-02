# AI 辅助生成（DeepSeek CodeBuddy）— 复杂业务模块
"""视频网关：单帧处理流水线 + 线程化 CameraWorker。

process_frame 的职责链（对应 SPEC 第 9 节）：
检测 -> 跟踪 -> 行为判定 -> 写轨迹/事件 -> 返回 boxes/tracks/events。

隔离细节：每个 camera 拥有独立 IoUTracker，避免不同摄像头的轨迹互相匹配；
BehaviorEngine 的 track_id 只有在同一 camera 内才唯一，因此去重键带 camera_id。

持久化细节：跟踪器的 track_id 只在内存中有效，数据库 track.id 由 SQLite 自增，
两者通过 VideoService._track_state 建立映射；对外返回的 track_id 是数据库 id，
这样才能用 /detect 返回的 track_id 直接调用 /identity/bind。
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import datetime

from app import repository
from app.config import Settings, load_settings
from app.db import get_connection, init_db
from app.services.behavior import BehaviorEngine
from app.services.detector import MockDetector, build_detector
from app.services.tracker import IoUTracker
from app.utils import to_iso, utc_now

logger = logging.getLogger(__name__)


class VideoService:
    """一帧图像从检测到入库的完整处理服务。"""

    def __init__(
        self,
        settings: Settings,
        detector: MockDetector | object,
        tracker: IoUTracker,
        behavior: BehaviorEngine,
    ) -> None:
        self.settings = settings
        self.detector = detector
        # 传入的 tracker 仅作为参数模板；真正运行的是每个 camera 独立的一份
        self._tracker_template = tracker
        self.trackers: dict[int, IoUTracker] = {}
        self.behavior = behavior
        # (camera_id, tracker 内部 track_id) -> (数据库 track.id, 最后出现时间)
        self._track_state: dict[tuple[int, int], tuple[int, datetime]] = {}
        # 草稿态 Demo 用一把可重入锁串行化 process_frame，避免 /detect 与
        # CameraWorker 同时改 tracker/_track_state；多 GPU 时可再按 camera 拆分。
        self._lock = threading.RLock()

    def _tracker_for(self, camera_id: int) -> IoUTracker:
        """懒加载每个摄像头自己的跟踪器，避免跨摄像头的 track_id 串扰。"""
        tracker = self.trackers.get(camera_id)
        if tracker is None:
            tracker = IoUTracker(
                iou_threshold=self._tracker_template.iou_threshold,
                max_age=self._tracker_template.max_age,
            )
            self.trackers[camera_id] = tracker
        return tracker

    def process_frame(
        self,
        camera_id: int,
        frame_bytes: bytes,
        now: datetime | None = None,
        threshold: float | None = None,
    ) -> dict:
        """线程安全入口：串行化跟踪、行为判定与入库。"""
        with self._lock:
            return self._process_frame(camera_id, frame_bytes, now, threshold)

    def _process_frame(
        self,
        camera_id: int,
        frame_bytes: bytes,
        now: datetime | None = None,
        threshold: float | None = None,
    ) -> dict:
        """处理一帧，返回 {"boxes", "tracks", "events"}。"""
        now = now or utc_now()
        detections = self.detector.detect(frame_bytes)
        if threshold is not None:
            detections = [
                item
                for item in detections
                if float(item.get("score", 0.0)) >= threshold
            ]
        boxes = [[float(value) for value in item["box"]] for item in detections]

        # 只把本 camera 的检测框交给本 camera 的跟踪器，轨迹不会跨摄像头复用
        tracks = self._tracker_for(camera_id).update(boxes, now, camera_id=camera_id)
        events = self.behavior.evaluate(camera_id, tracks, now)

        conn = get_connection(self.settings.db_path)
        try:
            current_track_ids = {track.track_id for track in tracks}
            db_track_ids: dict[int, int] = {}
            for track in tracks:
                key = (camera_id, track.track_id)
                state = self._track_state.get(key)
                if state is None:
                    db_track_id = repository.create_track(
                        conn,
                        camera_id=camera_id,
                        start_time=to_iso(track.start_time) or "",
                    )
                else:
                    db_track_id = state[0]
                    repository.touch_track(
                        conn, db_track_id, to_iso(track.last_seen) or ""
                    )
                self._track_state[key] = (db_track_id, track.last_seen)
                db_track_ids[track.track_id] = db_track_id

            # 跟踪器已删除的轨迹：置为结束后从映射中移除
            for key, (db_track_id, last_seen) in list(self._track_state.items()):
                member_camera_id, tracker_track_id = key
                if (
                    member_camera_id == camera_id
                    and tracker_track_id not in current_track_ids
                ):
                    repository.finish_track(
                        conn, db_track_id, to_iso(last_seen) or ""
                    )
                    del self._track_state[key]

            # 写行为事件（track_id 换成数据库 id，并继承已有绑定的人员）
            event_items: list[dict] = []
            for event in events:
                db_track_id = db_track_ids.get(event.track_id)
                if db_track_id is None:
                    continue
                person_id = (
                    repository.get_person_id_for_track(conn, db_track_id)
                    or event.person_id
                )
                event_id = repository.create_event(
                    conn,
                    track_id=db_track_id,
                    person_id=person_id,
                    behavior_type=event.behavior_type,
                    start_time=to_iso(event.start_time) or "",
                    end_time=to_iso(event.end_time),
                    confidence=event.confidence,
                    snapshot_path=None,
                    status=0,
                    created_at=to_iso(now) or "",
                )
                event_items.append(
                    {
                        "event_id": event_id,
                        "track_id": db_track_id,
                        "person_id": person_id,
                        "behavior_type": event.behavior_type,
                        "start_time": to_iso(event.start_time),
                        "end_time": to_iso(event.end_time),
                        "confidence": event.confidence,
                        "status": 0,
                        "created_at": to_iso(now),
                    }
                )

            # 只返回本帧 active 的轨迹，避免调用方拿 tracks[0] 绑到历史轨迹
            active_tracks = [
                track for track in tracks if getattr(track, "active", True)
            ]
            track_items = [
                {
                    "track_id": db_track_ids[track.track_id],
                    "camera_id": camera_id,
                    "box": track.box,
                    "start_time": to_iso(track.start_time),
                    "last_seen": to_iso(track.last_seen),
                    "hits": track.hits,
                    "active": True,
                    "person_id": repository.get_person_id_for_track(
                        conn, db_track_ids[track.track_id]
                    ),
                }
                for track in active_tracks
            ]

            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

        return {"boxes": detections, "tracks": track_items, "events": event_items}


# ---------------------------------------------------------------------------
# 帧源
# ---------------------------------------------------------------------------


class MockFrameSource:
    """模拟帧源：生成递增的字节串，不依赖摄像头或 GPU。"""

    def __init__(self) -> None:
        self._counter = 0
        self._released = False

    def read(self) -> bytes | None:
        if self._released:
            return None
        self._counter += 1
        return f"mock-frame-{self._counter}".encode()

    def release(self) -> None:
        self._released = True


class OpenCVFrameSource:
    """真实 RTSP / 摄像头帧源；只有安装 opencv-python 时才可用。"""

    def __init__(self, rtsp_url: str) -> None:
        try:
            import cv2  # 延迟导入，未安装时给出清晰错误
        except ImportError as exc:  # pragma: no cover - 环境相关
            raise RuntimeError(
                "未安装 opencv-python，无法使用真实视频源；"
                "请改用 mock:// 地址，或安装 opencv-python-headless"
            ) from exc
        self._cv2 = cv2
        self._capture = cv2.VideoCapture(rtsp_url)
        if not self._capture.isOpened():
            raise RuntimeError(f"无法打开视频源：{rtsp_url}")

    def read(self) -> bytes | None:
        ok, frame = self._capture.read()
        if not ok or frame is None:
            return None
        ok, encoded = self._cv2.imencode(".jpg", frame)
        if not ok:
            return None
        return encoded.tobytes()

    def release(self) -> None:
        self._capture.release()


def build_frame_source(rtsp_url: str) -> MockFrameSource | OpenCVFrameSource:
    """rtsp_url 以 mock 开头（或为空）时使用模拟帧源，否则尝试 OpenCV。"""
    if not rtsp_url or rtsp_url.lower().startswith("mock"):
        return MockFrameSource()
    return OpenCVFrameSource(rtsp_url)


# ---------------------------------------------------------------------------
# 摄像头工作线程
# ---------------------------------------------------------------------------


class CameraWorker:
    """每个摄像头一个线程：按 fps 抽帧，关键帧交给 VideoService 处理。

    start()/stop() 均为幂等：重复调用不会产生额外线程或报错。
    queue_len 记录当前正在处理的关键帧数（0 或 1），用于状态接口演示。
    """

    def __init__(
        self,
        camera_id: int,
        frame_source: MockFrameSource | OpenCVFrameSource,
        service: VideoService,
        fps: float,
        keyframe_interval: float,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.camera_id = camera_id
        self.frame_source = frame_source
        self.service = service
        self.fps = fps if fps > 0 else 1.0
        self.keyframe_interval = keyframe_interval
        self._clock = clock
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.last_frame_at: datetime | None = None
        self.queue_len = 0
        self.online = False

    def start(self) -> None:
        """启动线程；已经在运行时直接返回。"""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run,
                name=f"camera-worker-{self.camera_id}",
                daemon=True,
            )
            self._thread.start()

    def stop(self, timeout: float = 2.0) -> bool:
        """请求停止并等待线程退出。

        返回 True 表示确认已停止（或本来就没启动）；返回 False 表示
        join(timeout) 后线程仍然存活，此时保留 _thread 引用和 online 状态，
        避免出现“已经 stop 但后台还在跑”的假停止。
        """
        with self._lock:
            thread = self._thread
            if thread is None:
                return True
            self._stop_event.set()

        if thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout)

        if thread.is_alive():
            logger.warning(
                "摄像头 %s 工作线程未在 %.2f 秒内退出，保留线程引用等待下次停止",
                self.camera_id,
                timeout,
            )
            return False

        with self._lock:
            if self._thread is thread:
                self._thread = None
            self.online = False
        return True

    def is_alive(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def _run(self) -> None:
        interval = 1.0 / self.fps
        last_keyframe: datetime | None = None
        while not self._stop_event.is_set():
            try:
                frame = self.frame_source.read()
            except Exception:  # pragma: no cover - 依赖真实视频源
                logger.exception("摄像头 %s 读取帧失败", self.camera_id)
                break
            if frame is None:
                logger.warning("摄像头 %s 帧源结束", self.camera_id)
                break

            now = self._clock()
            self.last_frame_at = now
            self.online = True
            if (
                last_keyframe is None
                or (now - last_keyframe).total_seconds() >= self.keyframe_interval
            ):
                last_keyframe = now
                self.queue_len = 1
                try:
                    self.service.process_frame(self.camera_id, frame, now)
                except Exception:  # pragma: no cover - 处理失败不终止线程
                    logger.exception("摄像头 %s 关键帧处理失败", self.camera_id)
                finally:
                    self.queue_len = 0

            if self._stop_event.wait(interval):
                break
        self.online = False
        try:
            self.frame_source.release()
        except Exception:  # pragma: no cover
            logger.warning("摄像头 %s 释放帧源失败", self.camera_id, exc_info=True)

    def status(self) -> dict:
        return {
            "online": self.online,
            "fps": self.fps,
            "last_frame_at": self.last_frame_at,
            "queue_len": self.queue_len,
        }


class CameraWorkerManager:
    """按 camera_id 管理 CameraWorker，供 API 层调用。"""

    def __init__(self, settings: Settings, service: VideoService) -> None:
        self.settings = settings
        self.service = service
        self._workers: dict[int, CameraWorker] = {}

    def start(self, camera_id: int, rtsp_url: str) -> CameraWorker:
        existing = self._workers.get(camera_id)
        if existing is not None and existing.is_alive():
            return existing
        if existing is not None and not existing.stop():
            raise RuntimeError("旧工作线程未能停止，无法重启摄像头")

        source = build_frame_source(rtsp_url)
        worker = CameraWorker(
            camera_id=camera_id,
            frame_source=source,
            service=self.service,
            fps=self.settings.fps,
            keyframe_interval=self.settings.keyframe_interval,
        )
        try:
            worker.start()
        except Exception:
            source.release()
            raise
        self._workers[camera_id] = worker
        return worker

    def stop(self, camera_id: int, timeout: float = 2.0) -> bool:
        """停止并移除 worker；只有确认线程退出后才从字典中移除。"""
        worker = self._workers.get(camera_id)
        if worker is None:
            return True  # 本来就没有在跑，视为幂等成功
        if not worker.stop(timeout):
            return False
        self._workers.pop(camera_id, None)
        return True

    def status(self, camera_id: int) -> dict:
        worker = self._workers.get(camera_id)
        if worker is None:
            return {
                "online": False,
                "fps": self.settings.fps,
                "last_frame_at": None,
                "queue_len": 0,
            }
        return worker.status()

    def stop_all(self) -> None:
        for camera_id in list(self._workers):
            if not self.stop(camera_id):
                logger.warning("摄像头 %s 的线程未能在退出时停止", camera_id)


# ---------------------------------------------------------------------------
# 模块级便捷函数（脚本/演示用；API 使用显式注入的 VideoService 实例）
# ---------------------------------------------------------------------------


_default_service: VideoService | None = None


def get_default_service() -> VideoService:
    """懒加载进程级默认服务，便于不经过 FastAPI 的脚本直接调用。"""
    global _default_service
    if _default_service is None:
        settings = load_settings()
        init_db(settings.db_path)
        _default_service = VideoService(
            settings,
            build_detector(settings),
            IoUTracker(),
            BehaviorEngine(settings),
        )
    return _default_service


def process_frame(
    camera_id: int,
    frame_bytes: bytes,
    now: datetime | None = None,
) -> dict:
    """SPEC 要求的模块级入口，内部委托给默认 VideoService。"""
    return get_default_service().process_frame(camera_id, frame_bytes, now)
