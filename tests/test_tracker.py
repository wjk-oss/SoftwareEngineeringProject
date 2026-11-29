# AI 辅助生成（DeepSeek CodeBuddy）— 测试代码
"""IoUTracker 单元测试。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.services.tracker import IoUTracker

T0 = datetime(2024, 1, 1, 8, 0, 0, tzinfo=timezone.utc)


def _advance(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def test_same_box_keeps_same_track() -> None:
    tracker = IoUTracker(iou_threshold=0.3, max_age=30)

    first = tracker.update([[0, 0, 10, 10]], T0)
    second = tracker.update([[0, 0, 10, 10]], _advance(1))

    assert len(first) == 1
    assert len(second) == 1
    assert second[0].track_id == first[0].track_id
    assert second[0].hits == 2
    assert second[0].active is True


def test_moved_box_matches_by_iou() -> None:
    tracker = IoUTracker(iou_threshold=0.3, max_age=30)

    tracker.update([[0, 0, 10, 10]], T0)
    tracks = tracker.update([[2, 0, 12, 10]], _advance(1))

    # IoU = 80 / (100 + 100 - 80) = 0.8，仍应匹配原轨迹
    assert len(tracks) == 1
    assert tracks[0].track_id == 1
    assert tracks[0].box == [2.0, 0.0, 12.0, 10.0]


def test_track_removed_after_max_age() -> None:
    tracker = IoUTracker(iou_threshold=0.3, max_age=2)

    tracker.update([[0, 0, 10, 10]], T0)

    # 1 秒未匹配：轨迹还在，但标记为不活跃
    still_there = tracker.update([], _advance(1))
    assert len(still_there) == 1
    assert still_there[0].active is False

    # 超过 max_age：轨迹被删除
    gone = tracker.update([], _advance(3))
    assert gone == []


def test_new_box_creates_new_track() -> None:
    tracker = IoUTracker(iou_threshold=0.3, max_age=30)

    tracker.update([[0, 0, 10, 10]], T0)
    tracks = tracker.update([[50, 50, 60, 60]], _advance(1))

    assert len(tracks) == 2
    assert {track.track_id for track in tracks} == {1, 2}
