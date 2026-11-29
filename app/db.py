# AI 辅助生成（DeepSeek CodeBuddy）— 简单 CRUD
"""SQLite 连接与建表。

演示项目使用 SQLite 单文件数据库；生产方案中的 PostgreSQL/连接池不在本 Demo 范围内。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def get_connection(db_path: str) -> sqlite3.Connection:
    """打开一个 SQLite 连接。

    check_same_thread=False：CameraWorker 在子线程里也会新建连接执行写库，
    这里放宽线程限制，避免演示时出现 ProgrammingError。
    """
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(db_path: str) -> None:
    """执行 schema.sql（全部 IF NOT EXISTS，可重复调用）。"""
    conn = get_connection(db_path)
    try:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        conn.commit()
    finally:
        conn.close()


def check_db(db_path: str) -> bool:
    """健康检查：能建立连接并执行简单查询即视为可用。"""
    try:
        conn = get_connection(db_path)
        try:
            conn.execute("SELECT 1").fetchone()
        finally:
            conn.close()
        return True
    except sqlite3.Error:
        return False
