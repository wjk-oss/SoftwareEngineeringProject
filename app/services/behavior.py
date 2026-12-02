# AI 辅助生成（DeepSeek CodeBuddy）— 复杂业务模块
"""规则型行为引擎：滞留 loiter / 聚集 gather / 越界 intrusion。

只负责“根据当前轨迹判断是否应产生事件”，不写数据库；写库由 VideoService 完成。
去重规则：
- loiter / intrusion：同一 track 只产生一次；
- gather：同一 camera 在 event_cooldown 秒内只产生一次；
- 通用兜底：同一 (camera_id, track_id, behavior_type) 在 cooldown 内只产生一次。

不同摄像头各自有独立跟踪器，track_id 可能在摄像头之间重复，
因此所有去重状态都必须带上 camera_id，否则第二路摄像头会永远被去重掉。
"""
from __future__ import annotations

from datetime import datetime

from app.config import Settings
from app.models import BehaviorEvent, Track
from app.utils import utc_now


def center_in_zone(box: list[float], zone: tuple[float, float, float, float]) -> bool:
    """判断框中心是否落在归一化禁入矩形内。

    坐标约定：框与 zone 都使用归一化坐标 [0, 1]（MockDetector 就按此输出）。
    zone=(0,0,0,0) 或宽高非正表示未启用。
    """
    x1, y1, x2, y2 = zone
    if x2 <= x1 or y2 <= y1:
        return False
    center_x = (float(box[0]) + float(box[2])) / 2.0
    center_y = (float(box[1]) + float(box[3])) / 2.0
    return x1 <= center_x <= x2 and y1 <= center_y <= y2


class BehaviorEngine:
    """有状态的行为判定器；每个应用实例持有一个。"""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        # (camera_id, track_id, behavior_type) -> 最近一次产生事件的时间
        self._last_event: dict[tuple[int, int, str], datetime] = {}
        # loiter / intrusion 的“每个 track 只一次”也必须按摄像头隔离
        self._loiter_done: set[tuple[int, int]] = set()
        self._intrusion_done: set[tuple[int, int]] = set()
        # camera_id -> 首次达到聚集人数的时间
        self._gather_since: dict[int, datetime] = {}
        # camera_id -> 最近一次产生聚集事件的时间
        self._gather_last: dict[int, datetime] = {}

    def _allow(
        self,
        camera_id: int,
        track_id: int,
        behavior_type: str,
        now: datetime,
    ) -> bool:
        """通用冷却检查（按 camera + track + 行为类型隔离）。"""
        last = self._last_event.get((camera_id, track_id, behavior_type))
        if last is None:
            return True
        return (now - last).total_seconds() >= self.settings.event_cooldown

    def _mark(
        self,
        camera_id: int,
        track_id: int,
        behavior_type: str,
        now: datetime,
    ) -> None:
        self._last_event[(camera_id, track_id, behavior_type)] = now

    def evaluate(
        self,
        camera_id: int,
        tracks: list[Track],
        now: datetime | None = None,
    ) -> list[BehaviorEvent]:
        """评估当前帧，返回本帧应写入数据库的事件列表。"""
        now = now or utc_now()
        # Track dataclass 没有 active 字段，跟踪器会动态赋值；直接构造的测试轨迹默认视为活跃
        active_tracks = [track for track in tracks if getattr(track, "active", True)]
        events: list[BehaviorEvent] = []

        # ---- 滞留：同一 track 连续存在 >= loiter_seconds，只产生一次 ----
        for track in active_tracks:
            dedup_key = (camera_id, track.track_id)
            if dedup_key in self._loiter_done:
                continue
            if track.duration < self.settings.loiter_seconds:
                continue
            if not self._allow(camera_id, track.track_id, "loiter", now):
                continue
            events.append(
                BehaviorEvent(
                    track_id=track.track_id,
                    camera_id=camera_id,
                    behavior_type="loiter",
                    start_time=track.start_time,
                    confidence=1.0,
                    person_id=track.person_id,
                    end_time=None,
                )
            )
            self._loiter_done.add(dedup_key)
            self._mark(camera_id, track.track_id, "loiter", now)

        # ---- 越界：框中心落在禁入区，同一 track 只产生一次 ----
        for track in active_tracks:
            dedup_key = (camera_id, track.track_id)
            if dedup_key in self._intrusion_done:
                continue
            if not center_in_zone(track.box, self.settings.intrusion_zone):
                continue
            if not self._allow(camera_id, track.track_id, "intrusion", now):
                continue
            events.append(
                BehaviorEvent(
                    track_id=track.track_id,
                    camera_id=camera_id,
                    behavior_type="intrusion",
                    start_time=now,
                    confidence=1.0,
                    person_id=track.person_id,
                    end_time=None,
                )
            )
            self._intrusion_done.add(dedup_key)
            self._mark(camera_id, track.track_id, "intrusion", now)

        # ---- 聚集：活跃人数 >= gather_count 且持续 >= gather_seconds ----
        if len(active_tracks) >= self.settings.gather_count:
            since = self._gather_since.setdefault(camera_id, now)
            lasted = (now - since).total_seconds() >= self.settings.gather_seconds
            last = self._gather_last.get(camera_id)
            cooled = (
                last is None
                or (now - last).total_seconds() >= self.settings.event_cooldown
            )
            if lasted and cooled:
                earliest = min(active_tracks, key=lambda track: track.start_time)
                events.append(
                    BehaviorEvent(
                        track_id=earliest.track_id,
                        camera_id=camera_id,
                        behavior_type="gather",
                        start_time=since,
                        confidence=1.0,
                        person_id=None,
                        end_time=None,
                    )
                )
                self._gather_last[camera_id] = now
                self._mark(camera_id, earliest.track_id, "gather", now)
        else:
            # 人数掉下去后，需要重新累计持续时间
            self._gather_since.pop(camera_id, None)

        return events
