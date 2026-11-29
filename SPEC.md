# 视频行为识别 Demo — 实现规格（SPEC）

> 本文件是编码实现的唯一契约。实现时不要改本文件；如需偏离，先记录到 docs/IMPLEMENTATION.md。

## 1. 目标与边界

把设计方案中的两项功能做成**可本地运行的课程 Demo**：

- F1 视频流接入与关键帧检测：摄像头配置、模拟视频源、抽帧、关键帧检测、检测结果入库。
- F2 人-行为-数字身份绑定：人员档案、IoU 跟踪、滞留/聚集/越界规则、人工绑定、事件与时间线查询。

不要求真实 RTSP/PostgreSQL/Redis 才能跑；默认使用 SQLite + 模拟视频源 + 模拟检测器，另留 HTTP 检测器与 OpenCV 视频源适配。

## 2. 运行环境

- Python 3.10+；推荐使用 D:/miniforge/main/25.3/envs/slickscout/python.exe（已装 fastapi/uvicorn/pydantic/httpx/pytest/numpy/cv2）。
- 依赖见 requirements.txt。
- 默认数据库 data/app.db（SQLite）；可用环境变量 APP_DB_PATH 覆盖。
- 默认检测器 mock；设置 DETECTOR_MODE=http 时调用 DETECT_BASE_URL（默认 http://127.0.0.1:3000）。

## 3. 目录结构

    video_behavior/
      app/
        __init__.py
        config.py
        models.py          # 领域 dataclass
        schemas.py         # Pydantic 请求/响应
        db.py              # SQLite 连接、建表
        schema.sql
        repository.py      # 所有 SQL 读写
        services/
          __init__.py
          detector.py      # MockDetector / HttpDetector
          tracker.py       # IoUTracker
          behavior.py      # BehaviorEngine
          video_gateway.py # CameraWorker / process_frame
          identity.py      # FaceMatcher 占位
        api/
          __init__.py
          cameras.py
          persons.py
          behavior.py
        main.py
        demo/
          __init__.py
          simulate.py
      tests/
        conftest.py
        test_tracker.py
        test_behavior.py
        test_api.py
      run_demo.py
      README.md
      docs/
        AI_USAGE.md
        IMPLEMENTATION.md
      requirements.txt
      .gitignore

## 4. 数据库（SQLite；字段与设计方案一致）

所有时间用 ISO-8601 字符串（UTC 或 +08:00 均可），由应用层生成。

- camera(id INTEGER PK AUTOINCREMENT, name TEXT NOT NULL, rtsp_url TEXT NOT NULL, location TEXT, status INTEGER DEFAULT 0, created_at TEXT NOT NULL)
- person(id INTEGER PK, name TEXT NOT NULL, employee_no TEXT UNIQUE, department TEXT, photo_path TEXT, face_feature BLOB, status INTEGER DEFAULT 1, created_at TEXT NOT NULL)
- track(id INTEGER PK, camera_id INTEGER NOT NULL, person_id INTEGER, start_time TEXT NOT NULL, end_time TEXT, status INTEGER DEFAULT 1)
- behavior_event(id INTEGER PK, track_id INTEGER, person_id INTEGER, behavior_type TEXT NOT NULL, start_time TEXT NOT NULL, end_time TEXT, confidence REAL, snapshot_path TEXT, status INTEGER DEFAULT 0, created_at TEXT NOT NULL)
- identity_binding(id INTEGER PK, person_id INTEGER NOT NULL, track_id INTEGER NOT NULL, method TEXT NOT NULL, confidence REAL, confirmed_by TEXT, created_at TEXT NOT NULL, UNIQUE(person_id, track_id))

索引：camera(status)、track(camera_id,start_time)、behavior_event(person_id,start_time)、behavior_event(behavior_type,start_time)、identity_binding(track_id)。

db.py 启动时执行 schema.sql；repository.py 必须参数化 SQL，避免注入。

## 5. API（统一前缀 /api）

统一响应：{"code":0,"message":"ok","data":...}；业务错误用 HTTP 4xx + {"code":1001,...,"data":null}。
分页：page 从 1 开始，page_size 默认 20。

### 摄像头
- POST /api/video/cameras
  body: {name, rtsp_url, location?, enabled?}
  data: {camera_id, status:"connecting"|"offline"}
- GET /api/video/cameras  data: {items:[camera...]}
- PUT /api/video/cameras/{id}  body 同 POST
- POST /api/video/cameras/{id}/start  data:{camera_id,status:"running"}
- POST /api/video/cameras/{id}/stop   data:{camera_id,status:"stopped"}
- GET /api/video/cameras/{id}/status data:{camera_id,online,fps,last_frame_at,queue_len}
- POST /api/video/cameras/{id}/detect  multipart: image(file) + threshold?
  作用：上传一帧，同步走检测→跟踪→行为→事件，返回该帧产生的 events 与 boxes；用于无 RTSP 的演示与测试。

### 人员与绑定
- POST /api/identity/persons body:{name, employee_no, department?, photo_path?} data:{person_id}
- GET /api/identity/persons data:{items:[...]}
- POST /api/identity/bind body:{person_id, track_id, method:"manual"|"face", confidence?}
  data:{binding_id, person_id, track_id}
- GET /api/identity/persons/{id}/timeline?start=&end= data:{person_id, items:[event...]}

### 行为
- GET /api/behavior/events?person_id=&type=&start=&end=&page=&page_size=
  data:{total,page,page_size,items:[event...]}

### 健康
- GET /api/health data:{ok:true, db:"ok", detector:"mock"|"http"}

## 6. 行为规则（默认阈值，可被 config 覆盖）

- 滞留 loiter：同一 track 连续存在 >= 10 秒（演示值；生产 60 秒）→ 每个 track 只产生一次。
- 聚集 gather：同一 camera 当前活跃 track 数 >= 3 且持续 >= 5 秒 → 每个 camera 在冷却 30 秒内只产生一次；person_id 为空，track_id 取最早的一条。
- 越界 intrusion：track 框中心落在摄像头配置的禁入矩形内（camera 表没有 zone 字段时，用 env DEFAULT_INTRUSION_ZONE="x1,y1,x2,y2" 的归一化坐标；默认 0,0,0,0 表示不启用）→ 每个 track 只产生一次。
- 事件去重：同一 (track_id, behavior_type) 在 cooldown 秒内只写一次。事件创建后写 behavior_event，status=0。

## 7. 跟踪器

- IoUTracker(iou_threshold=0.3, max_age=30)。
- update(boxes, now) 输入当前帧 boxes（list[list[float]]），返回 Track 列表。
- 已有 track 与当前框做 IoU 贪心匹配；未匹配 track 超过 max_age 秒删除；新框创建新 track。
- Track dataclass: track_id, box, start_time, last_seen, hits, active。
- 必须可注入 id 生成器/时钟，便于单测；或使用 now 参数。

## 8. 检测器

- MockDetector.detect(frame_bytes) -> list[dict]：根据图片字节长度/哈希生成 0~3 个稳定框（person），score 0.8~0.95；同一输入结果稳定。
- HttpDetector.detect(frame_bytes) -> list[dict]：POST {DETECT_BASE_URL}/api/detect，multipart image + prompt=person + threshold，解析 objects[].box/score；超时 5 秒；失败返回 [] 并记录日志。
- 统一返回 [{"box":[x0,y0,x1,y1],"score":0.9,"label":"person"}]。
- 工厂 build_detector(config)。

## 9. 视频网关

- process_frame(camera_id, frame_bytes, now=None) -> dict：
  1) detector.detect(frame_bytes) → boxes；
  2) tracker.update(boxes, now) → tracks；
  3) behavior.evaluate(camera_id, tracks, now) → events；
  4) repository 写 track upsert / event / 可选绑定；
  5) 返回 {boxes, tracks, events}。
- CameraWorker：线程循环读取帧源（MockFrameSource 或 OpenCVFrameSource），按 fps 抽帧，关键帧间隔 keyframe_interval 秒；关键帧调用 process_frame；维护 last_frame_at、queue_len、online；start/stop 幂等。
- MockFrameSource 生成递增的模拟帧字节（如 b"mock-frame-<n>"），并让 MockDetector 产生稳定框。
- 生产适配：OpenCVFrameSource 用 cv2.VideoCapture(rtsp_url)；没装 cv2 时给出清晰错误。

## 10. 测试要求

- test_tracker：两个框连续两帧保持同一 track；框移动后 IoU 匹配；超过 max_age 后 track 消失。
- test_behavior：构造 track 持续 11 秒触发 loiter；同 camera 3 个 track 持续 6 秒触发 gather；中心点在禁入区触发 intrusion；重复 evaluate 不重复写事件。
- test_api：用 TestClient + 临时 SQLite；创建摄像头、上传一帧（/detect）产生事件、注册人员、绑定 track、查询时间线；断言 code=0 与字段。
- 全部测试可在无 GPU、无网络下运行；HTTP 检测器用 monkeypatch/mock 测超时/解析可选。

## 11. 文档

- README.md：项目简介、功能、安装运行（两条路径：pytest；uvicorn + curl 示例）、目录结构、已知限制。
- docs/IMPLEMENTATION.md：实现与设计方案的对应关系、简化的地方（SQLite 代替 PostgreSQL、Mock 检测器、规则行为代替模型）。
- docs/AI_USAGE.md：AI 生成部分 vs 手动编写部分的清单；不要写“全部人工”。
