# AI 辅助生成（DeepSeek CodeBuddy）— 复杂业务模块
"""FastAPI 应用入口。

启动方式：
    uvicorn app.main:app --reload

测试时使用 create_app(自定义 Settings) 注入临时 SQLite 数据库。
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api import ApiError
from app.api import behavior as behavior_api
from app.api import cameras as cameras_api
from app.api import persons as persons_api
from app.config import Settings, load_settings
from app.db import check_db, init_db
from app.schemas import success
from app.services.behavior import BehaviorEngine
from app.services.detector import build_detector
from app.services.tracker import IoUTracker
from app.services.video_gateway import CameraWorkerManager, VideoService

logger = logging.getLogger(__name__)


def _error_response(status_code: int, message: str, code: int = 1001) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"code": code, "message": message, "data": None},
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    """构造 FastAPI 应用；测试可以传入自己的 Settings。"""
    settings = settings or load_settings()
    init_db(settings.db_path)

    detector = build_detector(settings)
    service = VideoService(
        settings=settings,
        detector=detector,
        tracker=IoUTracker(),
        behavior=BehaviorEngine(settings),
    )
    workers = CameraWorkerManager(settings, service)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        workers.stop_all()

    app = FastAPI(
        title=settings.api_title,
        version=settings.api_version,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.detector = detector
    app.state.service = service
    app.state.workers = workers

    app.include_router(cameras_api.router)
    app.include_router(persons_api.router)
    app.include_router(behavior_api.router)

    @app.get("/api/health")
    def health() -> dict:
        db_ok = check_db(settings.db_path)
        return success(
            {
                "ok": db_ok,
                "db": "ok" if db_ok else "error",
                "detector": settings.detector_mode,
            }
        )

    # ---- 统一异常处理：所有错误也返回 {code, message, data} 信封 ----
    @app.exception_handler(ApiError)
    async def handle_api_error(_request: Request, exc: ApiError) -> JSONResponse:
        return _error_response(exc.status_code, exc.message, exc.code)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = exc.errors()
        if errors:
            first = errors[0]
            location = ".".join(str(part) for part in first.get("loc", []))
            message = f"参数校验失败: {location} {first.get('msg', '')}".strip()
        else:
            message = "参数校验失败"
        return _error_response(422, message)

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(
        _request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        return _error_response(exc.status_code, str(exc.detail))

    @app.exception_handler(Exception)
    async def handle_unexpected_error(
        _request: Request, exc: Exception
    ) -> JSONResponse:
        logger.exception("未处理异常: %s", exc)
        return _error_response(500, "服务器内部错误")

    return app


app = create_app()
