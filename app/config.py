# 手动编写（简单配置）：集中读取环境变量，避免各模块散落 os.getenv
from __future__ import annotations
from dataclasses import dataclass, field
from pathlib import Path
import os

BASE_DIR = Path(__file__).resolve().parent.parent


@dataclass
class Settings:
    """运行配置。演示默认值均可被环境变量覆盖。"""
    db_path: str = str(BASE_DIR / "data" / "app.db")
    detector_mode: str = "mock"          # mock | http
    detect_base_url: str = "http://127.0.0.1:3000"
    detect_timeout: float = 5.0
    fps: float = 2.0                     # 演示用 2fps，降低资源占用
    keyframe_interval: float = 5.0       # 演示每 5 秒一个关键帧
    loiter_seconds: float = 10.0
    gather_count: int = 3
    gather_seconds: float = 5.0
    event_cooldown: float = 30.0
    intrusion_zone: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    api_title: str = "人群行为识别 Demo API"
    api_version: str = "0.1.0"


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def load_settings() -> Settings:
    zone_raw = os.getenv("DEFAULT_INTRUSION_ZONE", "")
    zone = (0.0, 0.0, 0.0, 0.0)
    if zone_raw:
        try:
            parts = tuple(float(x) for x in zone_raw.split(","))
            if len(parts) == 4:
                zone = parts  # type: ignore[assignment]
        except ValueError:
            pass
    return Settings(
        db_path=os.getenv("APP_DB_PATH", str(BASE_DIR / "data" / "app.db")),
        detector_mode=os.getenv("DETECTOR_MODE", "mock").lower(),
        detect_base_url=os.getenv("DETECT_BASE_URL", "http://127.0.0.1:3000"),
        detect_timeout=_env_float("DETECT_TIMEOUT", 5.0),
        fps=_env_float("VIDEO_FPS", 2.0),
        keyframe_interval=_env_float("KEYFRAME_INTERVAL", 5.0),
        loiter_seconds=_env_float("LOITER_SECONDS", 10.0),
        gather_count=_env_int("GATHER_COUNT", 3),
        gather_seconds=_env_float("GATHER_SECONDS", 5.0),
        event_cooldown=_env_float("EVENT_COOLDOWN", 30.0),
        intrusion_zone=zone,
    )
