-- AI 辅助生成（DeepSeek CodeBuddy）— 简单 CRUD
-- 建表语句：字段与 SPEC.md 第 4 节保持一致；由 app/db.py 启动时执行。

CREATE TABLE IF NOT EXISTS camera (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    rtsp_url TEXT NOT NULL,
    location TEXT,
    status INTEGER DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS person (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    employee_no TEXT UNIQUE,
    department TEXT,
    photo_path TEXT,
    face_feature BLOB,
    status INTEGER DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS track (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    camera_id INTEGER NOT NULL,
    person_id INTEGER,
    start_time TEXT NOT NULL,
    end_time TEXT,
    status INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS behavior_event (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    track_id INTEGER,
    person_id INTEGER,
    behavior_type TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT,
    confidence REAL,
    snapshot_path TEXT,
    status INTEGER DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS identity_binding (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id INTEGER NOT NULL,
    track_id INTEGER NOT NULL,
    method TEXT NOT NULL,
    confidence REAL,
    confirmed_by TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (person_id, track_id)
);

CREATE INDEX IF NOT EXISTS idx_camera_status ON camera (status);
CREATE INDEX IF NOT EXISTS idx_track_camera_start ON track (camera_id, start_time);
CREATE INDEX IF NOT EXISTS idx_event_person_start ON behavior_event (person_id, start_time);
CREATE INDEX IF NOT EXISTS idx_event_type_start ON behavior_event (behavior_type, start_time);
CREATE INDEX IF NOT EXISTS idx_binding_track ON identity_binding (track_id);
