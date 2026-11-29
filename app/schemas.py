# AI 辅助生成（DeepSeek CodeBuddy）— 简单 CRUD
"""Pydantic 请求模型与统一响应包装。

响应格式固定为 {"code": 0, "message": "ok", "data": ...}；
业务错误由 app/api/__init__.py 中的 ApiError + 全局异常处理器生成。
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


def success(data: Any) -> dict[str, Any]:
    """成功响应的统一信封。"""
    return {"code": 0, "message": "ok", "data": data}


class CameraCreate(BaseModel):
    """新增/修改摄像头请求体。"""

    name: str = Field(min_length=1, max_length=128)
    rtsp_url: str = Field(min_length=1, max_length=512)
    location: str | None = None
    enabled: bool = True


class CameraUpdate(CameraCreate):
    """PUT 与 POST 请求体一致（SPEC 要求）。"""


class PersonCreate(BaseModel):
    """人员档案请求体。"""

    name: str = Field(min_length=1, max_length=64)
    employee_no: str = Field(min_length=1, max_length=64)
    department: str | None = None
    photo_path: str | None = None


class BindRequest(BaseModel):
    """人工/人脸绑定请求体。"""

    person_id: int = Field(gt=0)
    track_id: int = Field(gt=0)
    method: Literal["manual", "face"] = "manual"
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
