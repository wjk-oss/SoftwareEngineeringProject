# 视频行为识别 Demo（F1 + F2）

> 本项目是课程设计 Demo：SPEC、app/config.py、app/models.py 为人工提供；
> 其余实现代码由 AI 编程助手辅助生成，归属说明见 docs/AI_USAGE.md；静态分析与修复记录见 docs/CODE_REVIEW.md。

## 1. 项目简介

在单台普通电脑上（无 GPU、无网络、无摄像头）演示两件事：

- **F1 视频流接入与关键帧检测**：摄像头配置、模拟视频源、抽帧、关键帧检测、检测结果入库。
- **F2 人-行为-数字身份绑定**：人员档案、IoU 跟踪、滞留/聚集/越界规则、人工绑定、事件与时间线查询。

技术栈刻意保持简单：**SQLite + FastAPI + Pydantic + httpx**，不引入 SQLAlchemy / Redis / PostgreSQL。
默认检测器是 MockDetector，真实 RTSP 与 HTTP 检测器都留了适配入口。

## 2. 已实现功能

| 模块 | 能力 |
|---|---|
| 摄像头 | 新增、列表、修改、启动/停止（幂等）、状态查询、上传单帧同步检测 |
| 检测 | MockDetector（哈希生成 0~3 个稳定框）；HttpDetector（可选，5 秒超时） |
| 跟踪 | IoUTracker：IoU 贪心匹配、max_age 过期删除 |
| 行为 | loiter 滞留、gather 聚集、intrusion 越界；事件冷却去重 |
| 身份 | 人员档案、track↔person 绑定、人员时间线 |
| 事件 | 按人员/类型/时间范围分页查询 |
| 健康 | /api/health |

所有接口统一返回：

```json
{"code": 0, "message": "ok", "data": ...}
```

业务错误返回 HTTP 4xx + 同样的信封，其中 `code=1001`、`data=null`。

## 3. 目录结构

```text
video_behavior/
  app/
    __init__.py
    config.py           # 人工提供：环境变量配置
    models.py           # 人工提供：领域 dataclass
    schemas.py          # Pydantic 请求模型 + 成功响应封装
    utils.py            # UTC 时间工具（额外的小文件）
    db.py               # SQLite 连接、建表、健康检查
    schema.sql          # 建表语句
    repository.py       # 全部参数化 SQL 读写
    services/
      detector.py       # MockDetector / HttpDetector / build_detector
      tracker.py        # IoUTracker
      behavior.py       # BehaviorEngine 规则与去重
      video_gateway.py  # VideoService / CameraWorker / 帧源
      identity.py       # FaceMatcher 占位
    api/
      cameras.py        # 摄像头接口
      persons.py        # 人员、绑定、时间线接口
      behavior.py       # 行为事件查询接口
    main.py             # FastAPI 应用装配与统一异常处理
    demo/
      simulate.py       # 模拟流程（run_demo.py 使用）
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
    CODE_REVIEW.md
  requirements.txt
  pytest.ini
  .gitignore
```

## 4. 环境准备

推荐 Python：`D:/miniforge/main/25.3/envs/slickscout/python.exe`（已装 fastapi/pydantic/httpx/pytest 等）。

```powershell
cd D:/work_spase/papers/SAM3Demo/video_behavior
D:/miniforge/main/25.3/envs/slickscout/python.exe -m pip install -r requirements.txt
```

默认数据库是 `data/app.db`，可用环境变量 `APP_DB_PATH` 改到别处。
所有时间在应用内部使用 **带时区的 UTC datetime**；数据库存 ISO-8601 字符串。

## 5. 快速开始

### 5.1 运行测试（不依赖 GPU/网络/摄像头）

```powershell
D:/miniforge/main/25.3/envs/slickscout/python.exe -m pytest -q
```

测试使用 `tests/.tmp/` 下的临时 SQLite，不会污染 `data/app.db`。

### 5.2 无摄像头模拟演示

```powershell
D:/miniforge/main/25.3/envs/slickscout/python.exe run_demo.py
```

脚本会创建示例摄像头，按 6 秒间隔喂入 4 个模拟帧，打印产生的滞留/聚集事件。

### 5.3 启动 API 服务

```powershell
D:/miniforge/main/25.3/envs/slickscout/python.exe -m uvicorn app.main:app --reload --reload-dir app --port 8000
```

打开接口文档：http://127.0.0.1:8000/docs

### 5.4 curl 示例

健康检查：

```bash
curl http://127.0.0.1:8000/api/health
```

创建摄像头：

```bash
curl -X POST http://127.0.0.1:8000/api/video/cameras \
  -H "Content-Type: application/json" \
  -d '{"name":"演示摄像头","rtsp_url":"mock://demo","location":"门口","enabled":true}'
```

上传单帧（同步执行 检测→跟踪→行为→事件）：

```bash
curl -X POST http://127.0.0.1:8000/api/video/cameras/1/detect \
  -F "image=@demo.jpg" \
  -F "threshold=0.3"
```

> MockDetector 不对图片解码，只根据字节哈希生成稳定框，因此任意本地图片文件都能用。
> 真实图片检测请设置 `DETECTOR_MODE=http` 与 `DETECT_BASE_URL`。

注册人员、绑定、时间线：

```bash
curl -X POST http://127.0.0.1:8000/api/identity/persons \
  -H "Content-Type: application/json" \
  -d '{"name":"张三","employee_no":"E001","department":"研发部"}'

curl -X POST http://127.0.0.1:8000/api/identity/bind \
  -H "Content-Type: application/json" \
  -d '{"person_id":1,"track_id":1,"method":"manual","confidence":1.0}'

curl "http://127.0.0.1:8000/api/identity/persons/1/timeline"
```

查询行为事件：

```bash
curl "http://127.0.0.1:8000/api/behavior/events?page=1&page_size=20&type=loiter"
```

启动/停止模拟摄像头线程：

```bash
curl -X POST http://127.0.0.1:8000/api/video/cameras/1/start
curl http://127.0.0.1:8000/api/video/cameras/1/status
curl -X POST http://127.0.0.1:8000/api/video/cameras/1/stop
```

## 6. 接口一览

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | /api/video/cameras | 新增摄像头 |
| GET | /api/video/cameras | 摄像头列表 |
| PUT | /api/video/cameras/{id} | 修改摄像头 |
| POST | /api/video/cameras/{id}/start | 启动工作线程（幂等） |
| POST | /api/video/cameras/{id}/stop | 停止工作线程（幂等） |
| GET | /api/video/cameras/{id}/status | online/fps/last_frame_at/queue_len |
| POST | /api/video/cameras/{id}/detect | multipart 图片，同步检测并返回 boxes/tracks/events |
| POST | /api/identity/persons | 新增人员 |
| GET | /api/identity/persons | 人员列表 |
| POST | /api/identity/bind | 绑定 track 与 person |
| GET | /api/identity/persons/{id}/timeline | 人员时间线 |
| GET | /api/behavior/events | 事件分页查询 |
| GET | /api/health | 健康检查 |

## 7. 配置项（环境变量）

| 变量 | 默认值 | 说明 |
|---|---|---|
| APP_DB_PATH | data/app.db | SQLite 文件路径 |
| DETECTOR_MODE | mock | `mock` 或 `http` |
| DETECT_BASE_URL | http://127.0.0.1:3000 | HTTP 检测服务地址 |
| DETECT_TIMEOUT | 5.0 | HTTP 检测超时秒数 |
| VIDEO_FPS | 2.0 | 工作线程抽帧频率 |
| KEYFRAME_INTERVAL | 5.0 | 关键帧间隔秒数 |
| LOITER_SECONDS | 10.0 | 滞留阈值（演示值） |
| GATHER_COUNT | 3 | 聚集人数阈值 |
| GATHER_SECONDS | 5.0 | 聚集持续秒数 |
| EVENT_COOLDOWN | 30.0 | 事件冷却秒数 |
| DEFAULT_INTRUSION_ZONE | 0,0,0,0 | 归一化禁入区 x1,y1,x2,y2；全 0 表示关闭 |

## 8. 已知限制

1. **SQLite 代替 PostgreSQL**：单文件、无连接池，适合单机 Demo，不适合高并发。
2. **行为规则代替行为识别模型**：滞留/聚集/越界都是几何+计时规则，不是 ST-GCN 之类的模型。
3. **MockDetector 不是真实检测**：按字节哈希生成归一化框，只用于流程演示；真实检测需 `DETECTOR_MODE=http`。
4. **跟踪器只在内存**：每个 camera 拥有独立 IoUTracker（`VideoService.trackers`），进程重启后内部 track_id 从头开始；数据库 track.id 与跟踪器内部 id 通过 `(camera_id, track_id)` 映射，对外返回数据库 id。
   `/detect` 只返回本帧 active 轨迹，历史 inactive 轨迹仍在库中但不返回。
5. **越界区域使用归一化坐标**：MockDetector 输出归一化框；HttpDetector 返回的像素框若要配合禁区，需要先自行归一化。
6. **不保存抓拍图**：`behavior_event.snapshot_path` 目前写 NULL。
7. **人脸识别为占位**：FaceMatcher 不提取特征，绑定以 manual 为主。
8. **未实现鉴权/多用户**：课程 Demo，不涉及登录与权限。
9. **行为去重状态在内存**：`BehaviorEngine` 的 loiter/intrusion/gather 去重状态随进程重启清空，重启后同一 track 可能重新产生事件。

更细的取舍见 docs/IMPLEMENTATION.md。

## 9. 批量分割模块（sam3-trae）

`sam3-trae/` 是叠加在 SAM3 单图可视化脚本之上的批量分割能力：输入图片目录或 zip 包，
逐图分割并输出掩膜、叠加图，任务状态写入 SQLite，支持进度、取消、重试与断点续跑。
用法与环境要求见 [sam3-trae/批量分割使用说明-trae.md](sam3-trae/批量分割使用说明-trae.md)。

- 运行批量测试需要 `torch` 与 SAM3 权重，因此 **CI 只对该目录执行 Ruff 静态检查**，不执行其 64 个单元测试。
- 该目录文件名带 `-trae` 后缀，不是合法包名，统一由 `batch_cli-trae.py` 用 `importlib` 加载，请通过该入口运行。
- `pytest.ini` 的 `testpaths = tests` 保证 `pytest` 不会误收集 `pytest-trae.py`。
