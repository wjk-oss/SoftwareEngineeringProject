# AI 辅助生成（DeepSeek CodeBuddy）— 测试代码
"""pytest 公共夹具：每个测试使用临时 SQLite，不污染 data/app.db。

注意：本机沙箱不允许写系统 Temp 目录，所以临时库放在 tests/.tmp/ 下，
测试结束后自动删除（该目录已加入 .gitignore）。
"""
from __future__ import annotations

import os
import uuid
from dataclasses import replace
from pathlib import Path

_TMP_ROOT = Path(__file__).resolve().parent / ".tmp"
_TMP_ROOT.mkdir(parents=True, exist_ok=True)

# 必须在 import app.main 之前设置，避免模块级 app = create_app() 创建 data/app.db
os.environ["APP_DB_PATH"] = str(_TMP_ROOT / "import.db")

import pytest  # noqa: E402 - 必须先设置 APP_DB_PATH 再导入 app
from fastapi.testclient import TestClient  # noqa: E402

from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402


@pytest.fixture()
def settings():
    """测试配置：阈值调低，保证单帧检测也能产生事件；使用临时数据库。"""
    db_path = _TMP_ROOT / f"test-{uuid.uuid4().hex}.db"
    config = replace(
        Settings(),
        db_path=str(db_path),
        detector_mode="mock",
        loiter_seconds=0.0,
        gather_count=99,
        gather_seconds=0.0,
        event_cooldown=0.0,
        intrusion_zone=(0.0, 0.0, 0.0, 0.0),
    )
    yield config
    for suffix in ("", "-wal", "-shm"):
        Path(str(db_path) + suffix).unlink(missing_ok=True)


@pytest.fixture()
def app(settings: Settings):
    """每个测试一个全新的 FastAPI 应用实例。"""
    return create_app(settings)


@pytest.fixture()
def client(app):
    """TestClient 上下文会触发 lifespan；本测试不使用摄像头线程。"""
    with TestClient(app) as test_client:
        yield test_client
