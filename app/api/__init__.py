# AI 辅助生成（DeepSeek CodeBuddy）— 简单 CRUD
"""API 公共依赖与业务错误类型。"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterator

from fastapi import Request

from app.db import get_connection


class ApiError(Exception):
    """业务错误：由 main.py 的全局异常处理器转成统一 JSON 信封。"""

    def __init__(
        self,
        message: str,
        *,
        code: int = 1001,
        status_code: int = 400,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code


def get_db(request: Request) -> Iterator[sqlite3.Connection]:
    """FastAPI 依赖：每个请求一个 SQLite 连接，请求结束自动关闭。"""
    conn = get_connection(request.app.state.settings.db_path)
    try:
        yield conn
    finally:
        conn.close()
