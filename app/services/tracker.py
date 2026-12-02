# AI 辅助生成（DeepSeek CodeBuddy）— 复杂业务模块
"""IoU 贪心匹配的简易多目标跟踪器。

设计目标：够用、可单测。跟踪器只在内存中维护轨迹，数据库持久化由
VideoService 负责；track_id 由本类生成，测试时可以注入 id_factory。
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from app.models import Track
from app.utils import utc_now


def iou(box_a: list[float], box_b: list[float]) -> float:
    """计算两个 [x0, y0, x1, y1] 框的交并比。"""
    ax0, ay0, ax1, ay1 = box_a
    bx0, by0, bx1, by1 = box_b

    inter_x0 = max(ax0, bx0)
    inter_y0 = max(ay0, by0)
    inter_x1 = min(ax1, bx1)
    inter_y1 = min(ay1, by1)
    inter_w = max(0.0, inter_x1 - inter_x0)
    inter_h = max(0.0, inter_y1 - inter_y0)
    intersection = inter_w * inter_h
    if intersection <= 0:
        return 0.0

    area_a = max(0.0, ax1 - ax0) * max(0.0, ay1 - ay0)
    area_b = max(0.0, bx1 - bx0) * max(0.0, by1 - by0)
    union = area_a + area_b - intersection
    return intersection / union if union > 0 else 0.0


class IoUTracker:
    """IoU 跟踪器：update(boxes, now) 输入当前帧检测框，返回存活轨迹。

    - 贪心匹配：按 IoU 从大到小把检测框分配给已有轨迹；
    - 未匹配轨迹先置 active=False，超过 max_age 秒后删除；
    - 未匹配检测框创建新轨迹。
    """

    def __init__(
        self,
        iou_threshold: float = 0.3,
        max_age: float = 30.0,
        id_factory: Callable[[], int] | None = None,
    ) -> None:
        self.iou_threshold = float(iou_threshold)
        self.max_age = float(max_age)
        self._tracks: dict[int, Track] = {}
        self._next_id = 1
        self._id_factory = id_factory

    def _new_id(self) -> int:
        if self._id_factory is not None:
            return int(self._id_factory())
        track_id = self._next_id
        self._next_id += 1
        return track_id

    def update(
        self,
        boxes: list[list[float]],
        now: datetime | None = None,
        camera_id: int = 0,
    ) -> list[Track]:
        """用当前帧检测框更新轨迹，返回当前仍存活的全部轨迹。"""
        now = now or utc_now()

        # 1) 构造 (IoU, track_id, box_index) 候选并按 IoU 降序贪心匹配
        candidates: list[tuple[float, int, int]] = []
        for track_id, track in self._tracks.items():
            for box_index, box in enumerate(boxes):
                score = iou(track.box, box)
                if score >= self.iou_threshold:
                    candidates.append((score, track_id, box_index))
        candidates.sort(key=lambda item: item[0], reverse=True)

        matched_tracks: set[int] = set()
        matched_boxes: set[int] = set()
        for _, track_id, box_index in candidates:
            if track_id in matched_tracks or box_index in matched_boxes:
                continue
            track = self._tracks[track_id]
            track.box = [float(v) for v in boxes[box_index]]
            track.last_seen = now
            track.active = True
            track.hits += 1
            matched_tracks.add(track_id)
            matched_boxes.add(box_index)

        # 2) 未匹配轨迹：标记不活跃，超过 max_age 的删除
        dead_ids: list[int] = []
        for track_id, track in self._tracks.items():
            if track_id in matched_tracks:
                continue
            track.active = False
            if (now - track.last_seen).total_seconds() > self.max_age:
                dead_ids.append(track_id)
        for track_id in dead_ids:
            del self._tracks[track_id]

        # 3) 未匹配检测框创建新轨迹
        for box_index, box in enumerate(boxes):
            if box_index in matched_boxes:
                continue
            track = Track(
                track_id=self._new_id(),
                camera_id=camera_id,
                box=[float(v) for v in box],
                start_time=now,
                last_seen=now,
                hits=1,
                person_id=None,
            )
            track.active = True
            self._tracks[track.track_id] = track

        return [self._tracks[track_id] for track_id in sorted(self._tracks)]

    def reset(self) -> None:
        """清空跟踪状态（测试或重启演示时使用）。"""
        self._tracks.clear()
        self._next_id = 1
