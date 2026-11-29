# AI 辅助生成（DeepSeek CodeBuddy）— 测试代码
"""BehaviorEngine 规则与去重测试。"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

from app.config import Settings
from app.models import Track
from app.services.behavior import BehaviorEngine

T0 = datetime(2024, 1, 1, 8, 0, 0, tzinfo=timezone.utc)


def _track(
    track_id: int,
    start: datetime,
    last_seen: datetime,
    box: list[float] | None = None,
) -> Track:
    return Track(
        track_id=track_id,
        camera_id=1,
        box=box or [0.10, 0.10, 0.20, 0.30],
        start_time=start,
        last_seen=last_seen,
        hits=1,
        person_id=None,
    )


def test_loiter_triggers_once_after_10_seconds() -> None:
    settings = replace(
        Settings(),
        loiter_seconds=10.0,
        gather_count=99,
        intrusion_zone=(0.0, 0.0, 0.0, 0.0),
    )
    engine = BehaviorEngine(settings)
    now = T0 + timedelta(seconds=11)
    track = _track(1, T0, now)

    first = engine.evaluate(1, [track], now)
    assert [event.behavior_type for event in first] == ["loiter"]
    assert first[0].track_id == 1

    second = engine.evaluate(1, [track], now + timedelta(seconds=1))
    assert second == []


def test_gather_triggers_after_5_seconds_with_cooldown() -> None:
    settings = replace(
        Settings(),
        loiter_seconds=999.0,
        gather_count=3,
        gather_seconds=5.0,
        event_cooldown=30.0,
    )
    engine = BehaviorEngine(settings)
    tracks = [_track(index, T0, T0) for index in range(1, 4)]

    # 首次达到人数：开始计时，不产生事件
    assert engine.evaluate(1, tracks, T0) == []

    events = engine.evaluate(1, tracks, T0 + timedelta(seconds=6))
    gather_events = [event for event in events if event.behavior_type == "gather"]
    assert len(gather_events) == 1
    assert gather_events[0].camera_id == 1
    assert gather_events[0].person_id is None
    # track_id 取最早出现的一条（这里三条同时出现，取 id=1）
    assert gather_events[0].track_id == 1

    # 冷却期内不重复产生
    again = engine.evaluate(1, tracks, T0 + timedelta(seconds=7))
    assert [event for event in again if event.behavior_type == "gather"] == []


def test_intrusion_when_center_inside_zone() -> None:
    settings = replace(
        Settings(),
        loiter_seconds=999.0,
        gather_count=99,
        intrusion_zone=(0.2, 0.2, 0.4, 0.4),
    )
    engine = BehaviorEngine(settings)
    now = T0
    track = _track(7, T0, now, box=[0.25, 0.25, 0.35, 0.35])

    first = engine.evaluate(1, [track], now)
    assert [event.behavior_type for event in first] == ["intrusion"]

    # 同一 track 只产生一次
    second = engine.evaluate(1, [track], now + timedelta(seconds=1))
    assert second == []


def test_zone_disabled_when_zero() -> None:
    settings = replace(
        Settings(),
        loiter_seconds=999.0,
        gather_count=99,
        intrusion_zone=(0.0, 0.0, 0.0, 0.0),
    )
    engine = BehaviorEngine(settings)
    track = _track(1, T0, T0, box=[0.0, 0.0, 0.1, 0.1])

    assert engine.evaluate(1, [track], T0) == []


def test_same_track_id_on_different_cameras_do_not_collide() -> None:
    """两个摄像头内部 track_id 都从 1 开始，去重状态必须按 camera 隔离。"""
    settings = replace(
        Settings(),
        loiter_seconds=10.0,
        gather_count=99,
        intrusion_zone=(0.0, 0.0, 0.0, 0.0),
    )
    engine = BehaviorEngine(settings)
    now = T0 + timedelta(seconds=11)
    track = _track(1, T0, now)

    camera_1_events = engine.evaluate(1, [track], now)
    camera_2_events = engine.evaluate(2, [track], now)

    assert [event.behavior_type for event in camera_1_events] == ["loiter"]
    assert [event.behavior_type for event in camera_2_events] == ["loiter"]
    assert {event.camera_id for event in camera_1_events + camera_2_events} == {1, 2}
