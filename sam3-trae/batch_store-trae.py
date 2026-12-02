"""SQLite 任务仓储：保存批量任务、任务明细和事件日志。

只存元数据与文件路径，不存图片和掩膜二进制；默认 WAL 模式，允许多进程只读。
"""

from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS batch_job (
  id                   TEXT PRIMARY KEY,
  name                 TEXT NOT NULL,
  prompts_json         TEXT NOT NULL,
  confidence_threshold REAL NOT NULL DEFAULT 0.5,
  device               TEXT NOT NULL DEFAULT 'cuda',
  max_retries          INTEGER NOT NULL DEFAULT 2,
  save_overlay         INTEGER NOT NULL DEFAULT 1,
  recursive            INTEGER NOT NULL DEFAULT 1,
  source_type          TEXT NOT NULL CHECK (source_type IN ('dir', 'zip')),
  source_path          TEXT NOT NULL,
  output_dir           TEXT NOT NULL,
  status               TEXT NOT NULL CHECK (status IN (
                         'PENDING','QUEUED','RUNNING','SUCCEEDED',
                         'PARTIAL','FAILED','CANCELLED')),
  total_items          INTEGER NOT NULL DEFAULT 0,
  succeeded_items      INTEGER NOT NULL DEFAULT 0,
  failed_items         INTEGER NOT NULL DEFAULT 0,
  skipped_items        INTEGER NOT NULL DEFAULT 0,
  config_json          TEXT NOT NULL DEFAULT '{}',
  idempotency_key      TEXT,
  created_at           TEXT NOT NULL,
  started_at           TEXT,
  finished_at          TEXT,
  error_code           TEXT,
  error_message        TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_job_idempotency
  ON batch_job(idempotency_key) WHERE idempotency_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_job_status_created
  ON batch_job(status, created_at);

CREATE TABLE IF NOT EXISTS batch_item (
  id             TEXT PRIMARY KEY,
  job_id         TEXT NOT NULL,
  relative_path  TEXT NOT NULL,
  source_path    TEXT NOT NULL,
  status         TEXT NOT NULL CHECK (status IN (
                   'PENDING','RUNNING','RETRYING',
                   'SUCCEEDED','FAILED','SKIPPED','CANCELLED')),
  width          INTEGER,
  height         INTEGER,
  num_instances  INTEGER NOT NULL DEFAULT 0,
  mask_path      TEXT,
  overlay_path   TEXT,
  error_code     TEXT,
  error_message  TEXT,
  attempts       INTEGER NOT NULL DEFAULT 0,
  duration_ms    INTEGER,
  created_at     TEXT NOT NULL,
  started_at     TEXT,
  finished_at    TEXT,
  FOREIGN KEY (job_id) REFERENCES batch_job(id) ON DELETE CASCADE,
  UNIQUE (job_id, relative_path)
);

CREATE INDEX IF NOT EXISTS idx_item_job_status
  ON batch_item(job_id, status);

CREATE TABLE IF NOT EXISTS batch_event (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id     TEXT NOT NULL,
  item_id    TEXT,
  level      TEXT NOT NULL CHECK (level IN ('INFO','WARN','ERROR')),
  event_type TEXT NOT NULL,
  message    TEXT,
  created_at TEXT NOT NULL,
  FOREIGN KEY (job_id) REFERENCES batch_job(id) ON DELETE CASCADE,
  FOREIGN KEY (item_id) REFERENCES batch_item(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_event_job_created
  ON batch_event(job_id, created_at);
"""

JOB_COLUMNS = {
    "name",
    "prompts_json",
    "confidence_threshold",
    "device",
    "max_retries",
    "save_overlay",
    "recursive",
    "source_type",
    "source_path",
    "output_dir",
    "status",
    "total_items",
    "succeeded_items",
    "failed_items",
    "skipped_items",
    "config_json",
    "idempotency_key",
    "started_at",
    "finished_at",
    "error_code",
    "error_message",
}

ITEM_COLUMNS = {
    "status",
    "width",
    "height",
    "num_instances",
    "mask_path",
    "overlay_path",
    "error_code",
    "error_message",
    "attempts",
    "duration_ms",
    "started_at",
    "finished_at",
}


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_id():
    return str(uuid.uuid4())


class JobStore:
    """任务仓储。每次操作单独建连接，避免长事务占用 WAL 写锁。"""

    def __init__(self, db_path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA)

    def _connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    # ---------- 任务 ----------

    def create_job(self, job, items):
        """在同一事务里写入任务与全部明细，避免出现没有明细的空任务。"""
        now = utc_now()
        job_id = job.get("id") or new_id()
        columns = {
            "id": job_id,
            "name": job["name"],
            "prompts_json": job["prompts_json"],
            "confidence_threshold": job.get("confidence_threshold", 0.5),
            "device": job.get("device", "cuda"),
            "max_retries": job.get("max_retries", 2),
            "save_overlay": int(job.get("save_overlay", True)),
            "recursive": int(job.get("recursive", True)),
            "source_type": job["source_type"],
            "source_path": job["source_path"],
            "output_dir": job["output_dir"],
            "status": job.get("status", "QUEUED"),
            "total_items": len(items),
            "config_json": job.get("config_json", "{}"),
            "idempotency_key": job.get("idempotency_key"),
            "created_at": now,
        }
        placeholders = ", ".join("?" for _ in columns)
        with self._connect() as conn:
            # 列名来自上方固定字典，不是外部输入；值仍用占位符绑定
            conn.execute(
                f"INSERT INTO batch_job ({', '.join(columns)}) VALUES ({placeholders})",  # noqa: S608
                list(columns.values()),
            )
            conn.executemany(
                """INSERT INTO batch_item
                   (id, job_id, relative_path, source_path, status, created_at)
                   VALUES (?, ?, ?, ?, 'PENDING', ?)""",
                [
                    (new_id(), job_id, rel, str(path), now)
                    for rel, path in items
                ],
            )
        return job_id

    def get_job(self, job_id):
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM batch_job WHERE id = ?", (job_id,)
            ).fetchone()
        return dict(row) if row else None

    def find_by_idempotency(self, key):
        if not key:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM batch_job WHERE idempotency_key = ?", (key,)
            ).fetchone()
        return dict(row) if row else None

    def list_jobs(self, status=None, limit=20):
        sql = "SELECT * FROM batch_job"
        params = []
        if status:
            sql += " WHERE status = ?"
            params.append(status)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(int(limit))
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def update_job(self, job_id, **fields):
        allowed = {k: v for k, v in fields.items() if k in JOB_COLUMNS}
        if not allowed:
            return
        assignments = ", ".join(f"{key} = ?" for key in allowed)
        with self._connect() as conn:
            conn.execute(
                f"UPDATE batch_job SET {assignments} WHERE id = ?",  # noqa: S608
                [*allowed.values(), job_id],
            )

    def claim_next_job(self):
        """取最早入队的任务并原子置为 RUNNING，避免重复执行。"""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id FROM batch_job WHERE status = 'QUEUED' "
                "ORDER BY created_at LIMIT 1"
            ).fetchone()
            if not row:
                return None
            cursor = conn.execute(
                "UPDATE batch_job SET status = 'RUNNING', started_at = ? "
                "WHERE id = ? AND status = 'QUEUED'",
                (utc_now(), row["id"]),
            )
            if cursor.rowcount != 1:
                return None
        return row["id"]

    def recover_running(self):
        """进程重启后把中断的任务放回队列，已成功的明细不会重复处理。"""
        with self._connect() as conn:
            conn.execute("UPDATE batch_item SET status = 'PENDING' WHERE status = 'RUNNING'")
            cursor = conn.execute(
                "UPDATE batch_job SET status = 'QUEUED' WHERE status = 'RUNNING'"
            )
        return cursor.rowcount

    # ---------- 明细 ----------

    def get_items(self, job_id, status=None, limit=200, offset=0, order="id"):
        sql = "SELECT * FROM batch_item WHERE job_id = ?"
        params = [job_id]
        if status:
            statuses = status if isinstance(status, (list, tuple)) else [status]
            sql += f" AND status IN ({', '.join('?' for _ in statuses)})"
            params.extend(statuses)
        sql += f" ORDER BY {order} LIMIT ? OFFSET ?"
        params.extend([int(limit), int(offset)])
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def update_item(self, item_id, **fields):
        allowed = {k: v for k, v in fields.items() if k in ITEM_COLUMNS}
        if not allowed:
            return
        assignments = ", ".join(f"{key} = ?" for key in allowed)
        with self._connect() as conn:
            conn.execute(
                f"UPDATE batch_item SET {assignments} WHERE id = ?",  # noqa: S608
                [*allowed.values(), item_id],
            )

    def counts(self, job_id):
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS n FROM batch_item "
                "WHERE job_id = ? GROUP BY status",
                (job_id,),
            ).fetchall()
        return {row["status"]: row["n"] for row in rows}

    def reset_failed_items(self, job_id):
        with self._connect() as conn:
            cursor = conn.execute(
                "UPDATE batch_item SET status = 'PENDING', error_code = NULL, "
                "error_message = NULL WHERE job_id = ? AND status = 'FAILED'",
                (job_id,),
            )
        return cursor.rowcount

    # ---------- 事件 ----------

    def add_event(self, job_id, event_type, message=None, level="INFO", item_id=None):
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO batch_event (job_id, item_id, level, event_type, message, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (job_id, item_id, level, event_type, message, utc_now()),
            )

    def get_events(self, job_id, limit=100):
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM batch_event WHERE job_id = ? "
                "ORDER BY id DESC LIMIT ?",
                (job_id, int(limit)),
            ).fetchall()
        return [dict(row) for row in rows]
