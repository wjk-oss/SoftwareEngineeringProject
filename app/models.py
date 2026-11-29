# 手动编写（简单数据结构）：只定义跨模块共享的 dataclass，不写业务逻辑
from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class Detection:
    box: list[float]                 # [x0, y0, x1, y1]，原图像素
    score: float
    label: str = "person"


@dataclass
class Track:
    track_id: int
    camera_id: int
    box: list[float]
    start_time: datetime
    last_seen: datetime
    hits: int = 1
    person_id: int | None = None

    @property
    def duration(self) -> float:
        return (self.last_seen - self.start_time).total_seconds()


@dataclass
class BehaviorEvent:
    track_id: int
    camera_id: int
    behavior_type: str               # loiter / gather / intrusion
    start_time: datetime
    confidence: float = 1.0
    person_id: int | None = None
    end_time: datetime | None = None
