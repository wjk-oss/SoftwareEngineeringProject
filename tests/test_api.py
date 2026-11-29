# AI 辅助生成（DeepSeek CodeBuddy）— 测试代码
"""API 集成测试：TestClient + 临时 SQLite，不启动摄像头线程。"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app.config import Settings
from app.services.detector import MockDetector
from app.services.tracker import iou


def _find_frame(min_boxes: int = 1, prefix: str = "api-test-frame") -> bytes:
    """MockDetector 对固定字节稳定输出，找一个至少检出 min_boxes 个框的输入。"""
    detector = MockDetector()
    for index in range(500):
        candidate = f"{prefix}-{index}".encode()
        if len(detector.detect(candidate)) >= min_boxes:
            return candidate
    raise AssertionError("找不到可检出目标的测试帧")


def _find_distinct_frame_pair() -> tuple[bytes, bytes]:
    """找两帧：第一帧的所有框与第二帧的所有框 IoU 都 < 0.3。

    用于制造“旧轨迹本帧 inactive、新轨迹 active”的场景，验证 /detect
    不会把历史 inactive 轨迹返回给调用方。
    """
    detector = MockDetector()
    candidates = []
    for index in range(300):
        candidate = f"api-active-frame-{index}".encode()
        detections = detector.detect(candidate)
        if detections:
            candidates.append((candidate, detections))
    for index, (frame_a, detections_a) in enumerate(candidates):
        for frame_b, detections_b in candidates[index + 1 :]:
            if all(
                iou(box_a["box"], box_b["box"]) < 0.3
                for box_a in detections_a
                for box_b in detections_b
            ):
                return frame_a, frame_b
    raise AssertionError("找不到两个框不重叠的测试帧")


def _create_camera(client: TestClient, name: str, rtsp_url: str = "mock://test") -> int:
    response = client.post(
        "/api/video/cameras",
        json={
            "name": name,
            "rtsp_url": rtsp_url,
            "location": "实验室",
            "enabled": True,
        },
    )
    body = response.json()
    assert response.status_code == 200
    assert body["code"] == 0
    assert body["data"]["status"] == "connecting"
    return int(body["data"]["camera_id"])


def _detect(client: TestClient, camera_id: int, frame: bytes) -> dict:
    response = client.post(
        f"/api/video/cameras/{camera_id}/detect",
        files={"image": ("frame.jpg", frame, "image/jpeg")},
    )
    body = response.json()
    assert response.status_code == 200
    assert body["code"] == 0
    return body["data"]


def test_health(client: TestClient) -> None:
    response = client.get("/api/health")
    body = response.json()

    assert response.status_code == 200
    assert body["code"] == 0
    assert body["data"] == {"ok": True, "db": "ok", "detector": "mock"}


def test_camera_detect_bind_timeline(client: TestClient) -> None:
    frame = _find_frame(min_boxes=1)

    # 1) 创建摄像头
    created = client.post(
        "/api/video/cameras",
        json={
            "name": "测试摄像头",
            "rtsp_url": "mock://test",
            "location": "实验室",
            "enabled": True,
        },
    )
    assert created.status_code == 200
    created_body = created.json()
    assert created_body["code"] == 0
    assert created_body["data"]["status"] == "connecting"
    camera_id = created_body["data"]["camera_id"]

    # 2) 摄像头列表
    listed = client.get("/api/video/cameras").json()
    assert listed["code"] == 0
    assert any(item["id"] == camera_id for item in listed["data"]["items"])

    # 3) 状态（未启动线程时应为离线）
    status = client.get(f"/api/video/cameras/{camera_id}/status").json()
    assert status["code"] == 0
    assert status["data"]["online"] is False
    assert status["data"]["queue_len"] == 0

    # 4) 上传一帧，同步完成检测/跟踪/行为，产生事件
    detected = client.post(
        f"/api/video/cameras/{camera_id}/detect",
        files={"image": ("frame.jpg", frame, "image/jpeg")},
    )
    detect_body = detected.json()
    assert detected.status_code == 200
    assert detect_body["code"] == 0
    data = detect_body["data"]
    assert data["boxes"]
    assert data["tracks"]
    assert data["events"]
    track_id = data["tracks"][0]["track_id"]
    assert data["tracks"][0]["camera_id"] == camera_id
    assert any(event["behavior_type"] == "loiter" for event in data["events"])

    # 5) 注册人员并绑定轨迹
    person = client.post(
        "/api/identity/persons",
        json={
            "name": "张三",
            "employee_no": "E001",
            "department": "研发部",
        },
    )
    assert person.status_code == 200
    person_id = person.json()["data"]["person_id"]

    binding = client.post(
        "/api/identity/bind",
        json={
            "person_id": person_id,
            "track_id": track_id,
            "method": "manual",
            "confidence": 1.0,
        },
    )
    binding_body = binding.json()
    assert binding.status_code == 200
    assert binding_body["code"] == 0
    assert binding_body["data"]["person_id"] == person_id
    assert binding_body["data"]["track_id"] == track_id

    # 6) 人员时间线查得到刚才的事件
    timeline = client.get(f"/api/identity/persons/{person_id}/timeline").json()
    assert timeline["code"] == 0
    assert timeline["data"]["person_id"] == person_id
    assert any(item["behavior_type"] == "loiter" for item in timeline["data"]["items"])

    # 7) 行为事件查询：分页字段与 type 过滤
    events = client.get(
        "/api/behavior/events",
        params={"page": 1, "page_size": 10, "type": "loiter"},
    ).json()
    assert events["code"] == 0
    assert events["data"]["page"] == 1
    assert events["data"]["page_size"] == 10
    assert events["data"]["total"] >= 1
    assert all(
        item["behavior_type"] == "loiter" for item in events["data"]["items"]
    )


def test_camera_update_and_stop_idempotent(client: TestClient) -> None:
    created = client.post(
        "/api/video/cameras",
        json={"name": "摄像头 A", "rtsp_url": "mock://a", "enabled": True},
    ).json()
    camera_id = created["data"]["camera_id"]

    updated = client.put(
        f"/api/video/cameras/{camera_id}",
        json={
            "name": "摄像头 B",
            "rtsp_url": "mock://b",
            "location": "门口",
            "enabled": False,
        },
    ).json()
    assert updated["code"] == 0
    assert updated["data"]["status"] == "offline"

    # 未启动过的摄像头 stop 也返回成功（幂等）
    stopped = client.post(f"/api/video/cameras/{camera_id}/stop").json()
    assert stopped["code"] == 0
    assert stopped["data"]["status"] == "stopped"


def test_error_envelope_and_validation(client: TestClient) -> None:
    not_found = client.get("/api/video/cameras/999/status")
    assert not_found.status_code == 404
    assert not_found.json() == {
        "code": 1001,
        "message": "摄像头不存在",
        "data": None,
    }

    invalid = client.post(
        "/api/video/cameras",
        json={"name": "", "rtsp_url": ""},
    )
    assert invalid.status_code == 422
    invalid_body = invalid.json()
    assert invalid_body["code"] == 1001
    assert invalid_body["data"] is None
    assert "参数校验失败" in invalid_body["message"]


def test_duplicate_employee_no_and_missing_bind_target(
    client: TestClient,
) -> None:
    payload = {"name": "李四", "employee_no": "E100"}
    first = client.post("/api/identity/persons", json=payload)
    assert first.json()["code"] == 0

    duplicated = client.post("/api/identity/persons", json=payload)
    assert duplicated.status_code == 400
    assert duplicated.json()["code"] == 1001

    missing = client.post(
        "/api/identity/bind",
        json={"person_id": 1, "track_id": 9999, "method": "manual"},
    )
    assert missing.status_code == 404
    assert missing.json()["code"] == 1001


def test_event_time_filter(client: TestClient) -> None:
    frame = _find_frame(min_boxes=1)
    camera = client.post(
        "/api/video/cameras",
        json={"name": "过滤测试", "rtsp_url": "mock://filter"},
    ).json()
    camera_id = camera["data"]["camera_id"]
    client.post(
        f"/api/video/cameras/{camera_id}/detect",
        files={"image": ("frame.jpg", frame, "image/jpeg")},
    )

    future = datetime(2099, 1, 1, tzinfo=timezone.utc).isoformat()
    result = client.get(
        "/api/behavior/events", params={"start": future}
    ).json()
    assert result["code"] == 0
    assert result["data"]["total"] == 0


def test_two_cameras_same_frame_both_produce_loiter(
    client: TestClient, settings: Settings
) -> None:
    """多摄像头隔离：同一张图分别给两个 camera，二者都应产生 loiter。"""
    frame = _find_frame(min_boxes=1)
    camera_ids = [
        _create_camera(client, "多摄像头 A", "mock://multi-a"),
        _create_camera(client, "多摄像头 B", "mock://multi-b"),
    ]

    response_start_times: dict[int, str] = {}
    for camera_id in camera_ids:
        data = _detect(client, camera_id, frame)
        assert data["tracks"]
        assert all(track["active"] is True for track in data["tracks"])
        assert all(track["camera_id"] == camera_id for track in data["tracks"])

        loiter_events = [
            event for event in data["events"] if event["behavior_type"] == "loiter"
        ]
        assert loiter_events, f"摄像头 {camera_id} 未产生 loiter 事件"
        assert {event["track_id"] for event in loiter_events} == {
            track["track_id"] for track in data["tracks"]
        }
        for track in data["tracks"]:
            response_start_times[track["track_id"]] = track["start_time"]

    # 直接查库，确认 track.camera_id / start_time 与响应一致且两条链路都有数据
    conn = sqlite3.connect(settings.db_path)
    conn.row_factory = sqlite3.Row
    try:
        track_rows = conn.execute(
            "SELECT id, camera_id, start_time FROM track ORDER BY id"
        ).fetchall()
        event_rows = conn.execute(
            "SELECT e.id, e.track_id, e.behavior_type, t.camera_id "
            "FROM behavior_event e JOIN track t ON t.id = e.track_id "
            "WHERE e.behavior_type = 'loiter'"
        ).fetchall()
    finally:
        conn.close()

    assert {row["camera_id"] for row in track_rows} == set(camera_ids)
    for row in track_rows:
        assert row["start_time"], "track.start_time 不应为空"
        assert datetime.fromisoformat(row["start_time"]).tzinfo is not None
        assert row["start_time"] == response_start_times[row["id"]]

    assert {row["camera_id"] for row in event_rows} == set(camera_ids)
    for camera_id in camera_ids:
        assert any(row["camera_id"] == camera_id for row in event_rows)


def test_detect_returns_only_active_tracks_and_binding_hits_event(
    client: TestClient, settings: Settings
) -> None:
    """第二帧会产生 inactive 历史轨迹，响应只能给 active 轨迹。"""
    frame_a, frame_b = _find_distinct_frame_pair()
    camera_id = _create_camera(client, "活跃轨迹过滤", "mock://active-filter")

    first = _detect(client, camera_id, frame_a)
    assert first["tracks"]

    second = _detect(client, camera_id, frame_b)
    expected_active = len(MockDetector().detect(frame_b))
    assert len(second["tracks"]) == expected_active
    assert all(track["active"] is True for track in second["tracks"])
    active_track_ids = {track["track_id"] for track in second["tracks"]}

    # 事件必须属于本帧 active 轨迹，不能指向历史轨迹
    assert second["events"]
    assert {event["track_id"] for event in second["events"]} <= active_track_ids

    # 数据库里确实存在历史轨迹（inactive 已被过滤，而不是根本没有）
    conn = sqlite3.connect(settings.db_path)
    try:
        db_track_count = conn.execute(
            "SELECT COUNT(*) FROM track WHERE camera_id = ?", (camera_id,)
        ).fetchone()[0]
    finally:
        conn.close()
    assert db_track_count == len(first["tracks"]) + expected_active

    # 用响应 tracks[0] 绑定时，时间线里应出现该轨迹的事件
    person = client.post(
        "/api/identity/persons",
        json={"name": "王五", "employee_no": "E200"},
    ).json()
    person_id = person["data"]["person_id"]
    bind_track_id = second["tracks"][0]["track_id"]
    bind = client.post(
        "/api/identity/bind",
        json={"person_id": person_id, "track_id": bind_track_id, "method": "manual"},
    )
    assert bind.json()["code"] == 0

    timeline = client.get(f"/api/identity/persons/{person_id}/timeline").json()
    assert timeline["code"] == 0
    bound_events = [
        item for item in timeline["data"]["items"] if item["track_id"] == bind_track_id
    ]
    assert bound_events


def test_api_argument_errors(client: TestClient) -> None:
    """非法时间、空图片、非法 threshold 都返回统一错误信封。"""
    bad_time = client.get("/api/behavior/events", params={"start": "not-a-time"})
    assert bad_time.status_code == 400
    assert bad_time.json()["code"] == 1001

    camera_id = _create_camera(client, "参数校验", "mock://validation")
    frame = _find_frame(min_boxes=1, prefix="api-validation-frame")

    empty_image = client.post(
        f"/api/video/cameras/{camera_id}/detect",
        files={"image": ("empty.jpg", b"", "image/jpeg")},
    )
    assert empty_image.status_code == 400
    assert empty_image.json()["code"] == 1001

    bad_threshold = client.post(
        f"/api/video/cameras/{camera_id}/detect",
        files={"image": ("frame.jpg", frame, "image/jpeg")},
        data={"threshold": "2"},
    )
    assert bad_threshold.status_code == 400
    assert bad_threshold.json()["code"] == 1001

    malformed_threshold = client.post(
        f"/api/video/cameras/{camera_id}/detect",
        files={"image": ("frame.jpg", frame, "image/jpeg")},
        data={"threshold": "abc"},
    )
    assert malformed_threshold.status_code == 422
    assert malformed_threshold.json()["code"] == 1001
    assert malformed_threshold.json()["data"] is None


def test_detect_rejects_oversized_frame(client: TestClient, monkeypatch) -> None:
    """超过 MAX_FRAME_BYTES 的请求应返回 413，而不是读进内存再处理。"""
    from app.api import cameras as cameras_api

    monkeypatch.setattr(cameras_api, "MAX_FRAME_BYTES", 4)
    camera_id = _create_camera(client, "上传限制", "mock://too-large")

    response = client.post(
        f"/api/video/cameras/{camera_id}/detect",
        files={"image": ("big.jpg", b"12345", "image/jpeg")},
    )
    assert response.status_code == 413
    body = response.json()
    assert body["code"] == 1001
    assert body["data"] is None
