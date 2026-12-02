# 实现说明（IMPLEMENTATION）

> 文档归属：AI 辅助生成（DeepSeek CodeBuddy），由项目负责人复核。
> 本文件记录“SPEC 没写死的地方”如何做最简合理实现，以及和设计方案的差异。

## 1. 总体对应关系

| SPEC 模块 | 实现文件 | 说明 |
|---|---|---|
| 配置 | app/config.py | 人工提供，未修改 |
| 领域模型 | app/models.py | 人工提供，未修改 |
| 请求/响应 | app/schemas.py | Pydantic 请求模型 + `success()` 信封 |
| 数据库 | app/db.py + app/schema.sql | SQLite 建表；`init_db` 可重复执行 |
| 数据访问 | app/repository.py | 全部参数化 SQL；不 commit，事务由调用方控制 |
| 检测 | app/services/detector.py | MockDetector / HttpDetector / build_detector |
| 跟踪 | app/services/tracker.py | IoU 贪心匹配 + max_age |
| 行为 | app/services/behavior.py | 三条规则 + 内存去重 |
| 视频网关 | app/services/video_gateway.py | VideoService + CameraWorker + 帧源 + 管理器 |
| 人脸占位 | app/services/identity.py | FaceMatcher 空实现 |
| API | app/api/*.py | 摄像头、人员/绑定/时间线、事件查询 |
| 应用装配 | app/main.py | lifespan、统一异常处理、路由注册 |
| 演示 | app/demo/simulate.py + run_demo.py | 固定字节连续喂帧，触发滞留/聚集 |

数据流（/detect 与 CameraWorker 共用）：

```text
图片字节
  -> detector.detect()            得到 boxes
  -> tracker.update(boxes, now)   得到 tracks
  -> behavior.evaluate()          得到行为事件（内存去重）
  -> VideoService 写 track / event
  -> 返回 {boxes, tracks, events}
```

## 2. 关键实现细节

### 2.1 检测器

- **MockDetector**：`sha256(frame_bytes)[0] % 4` 决定 0~3 个框，其余字节决定位置与 0.80~0.95 的分数。相同输入结果完全稳定，满足“同一输入稳定”的要求。
- 框使用**归一化坐标 [0, 1]**，方便在不知道原图尺寸时演示越界规则。
- **HttpDetector**：`POST {base_url}/api/detect`，multipart 字段 `image`、`prompt=person`、`threshold`；解析 `objects[].box/score`；超时/网络错误/JSON 错误、payload 不是 JSON 对象、`objects` 不是数组等情况都记日志并返回空列表，不影响 API。
- 阈值处理：`/detect` 的 `threshold` 在检测完成后按 `score` 过滤，不修改检测器接口。

### 2.2 跟踪器与 track_id 映射

- IoUTracker 只在内存维护 `Track`；`track_id` 由跟踪器自增（可注入 `id_factory`）。
- **每个 camera 一份独立 IoUTracker**：VideoService 用 `self.trackers: dict[camera_id, IoUTracker]` 懒加载，`process_frame` 只把本 camera 的框交给本 camera 的跟踪器。否则两个摄像头会把对方轨迹当成自己的，且第二个摄像头的相同 track_id 会永远被行为去重掉。
- 数据库 `track.id` 是 SQLite 自增；VideoService 用 `(camera_id, tracker_track_id) -> (db_track_id, last_seen)` 映射，清理映射时也只处理当前 camera 的 key。
- **对外返回的 track_id 是数据库 id**，这样 `/identity/bind` 可以直接使用 `/detect` 返回的 track_id。
- 跟踪器删除轨迹后，VideoService 会把对应数据库 track 的 `status` 置 0、`end_time` 写成最后出现时间，并清理映射。
- Track dataclass 没有 active 字段（models.py 不可改），跟踪器动态赋值；BehaviorEngine 用 `getattr(track, "active", True)` 兼容测试中直接构造的 Track。

### 2.3 行为规则

| 规则 | 触发条件 | 去重 |
|---|---|---|
| loiter | 同一 track 的 `last_seen - start_time >= loiter_seconds`（默认 10s） | 每个 camera 内的 track 一次 |
| gather | 活跃 track 数 `>= gather_count` 且连续持续 `>= gather_seconds` | 每个 camera 在 `event_cooldown` 内一次 |
| intrusion | 框中心落在归一化禁入矩形 | 每个 camera 内的 track 一次 |

- 聚集事件的 `track_id` 取当前活跃轨迹中 `start_time` 最早的一条；`person_id` 固定为 `None`。
- 聚集计时：人数首次达到阈值的时刻记为 `start_time`；人数掉下去后清零，需要重新累计。
- 通用兜底：同一 `(camera_id, track_id, behavior_type)` 在 `event_cooldown` 内不重复产生；`_loiter_done` / `_intrusion_done` / `_last_event` 均带 camera_id。SPEC 中 gather 冷却写的是 30 秒，这里统一复用 `EVENT_COOLDOWN`（默认 30s），因此默认行为一致；若把 `EVENT_COOLDOWN` 调小，gather 冷却也会跟着变短。
- 禁入区来自 `DEFAULT_INTRUSION_ZONE`，camera 表没有 zone 字段，所以**不支持按摄像头单独配置**（SPEC 允许）。全 0 视为关闭。
- 框中心按归一化坐标判断；如果换成像素框的 HttpDetector，需要调用方先归一化，见“已知限制”。

### 2.4 事件写库与人员绑定

- 事件写入 `behavior_event` 时 `status=0`、`snapshot_path=NULL`（未实现抓拍）。
- 写入前会查 `identity_binding`：如果该 track 已绑定人员，新事件自动带 `person_id`。
- `/identity/bind` 成功后做两件事：更新 `track.person_id`；回填该 track 已有 `behavior_event.person_id`，保证绑定后立刻能查到时间线。
- 同一 `(person_id, track_id)` 重复绑定不报错，复用原 `binding_id` 并更新 method/confidence。

### 2.5 摄像头状态与工作线程

- 数据库 `camera.status`：0=offline，1=connecting，2=running；API 返回字符串 `offline/connecting/running`（create 接口 SPEC 明确要字符串）。
- CameraWorker 采用“组合 Thread”而不是继承 Thread，start/stop 都加锁且幂等。
- `stop(timeout)` 会 `join(timeout)` 后检查线程是否仍存活：未退出时返回 `False`，保留 `_thread` 引用与 `online=True` 并记录 warning；只有确认退出才清空引用。Manager 只有收到成功停止才从字典移除 worker；API 遇到停止超时返回 409，不会把数据库状态改成 offline。
- 关键帧：每 `keyframe_interval` 秒处理一帧，其余帧只刷新 `last_frame_at`；`queue_len` 用 0/1 表示当前是否有帧在处理（简单演示）。
- 帧源选择：`rtsp_url` 为空或以 `mock` 开头用 MockFrameSource，其他交给 OpenCVFrameSource；未安装 cv2 或打不开源时抛 RuntimeError，API 转成 400。
- PUT 修改 rtsp_url 不会自动重启已在运行的线程；需要先 stop 再 start 才应用新地址（演示简化）。

### 2.6 响应与错误

- 成功统一：`{"code":0,"message":"ok","data":...}`。
- 业务错误抛 `ApiError(message, status_code=..., code=1001)`，由 main.py 统一转 JSON。
- Pydantic 校验错误也包装成同样的信封（HTTP 422，code=1001，message 以“参数校验失败”开头）；未知路由/HTTP 错误同理；未捕获异常返回 500 信封并写日志。
- 分页参数 `page>=1`、`1<=page_size<=200`。
- `/detect` 的 `tracks` 只返回本帧 `active=True` 的轨迹；被短暂遮挡的历史轨迹仍会在数据库保留（status=1/active=False），但不会返回给调用方，避免 `tracks[0]` 绑到旧轨迹。

### 2.7 时间

- 所有时间使用 `datetime.now(timezone.utc)`（`app/utils.py:utc_now`），数据库存 ISO-8601 字符串。
- VideoService、BehaviorEngine 的 `now` 都可注入；测试和模拟脚本通过注入时间验证 10 秒/5 秒规则，不 mock 系统时钟。

### 2.8 多摄像头隔离

- 跟踪器：`VideoService.trackers[camera_id]` 各自维护轨迹，互不匹配。
- 数据库映射：`_track_state` 的 key 是 `(camera_id, tracker_track_id)`；清理时只遍历当前 camera。
- 行为去重：`BehaviorEngine` 的所有去重集合都带 `camera_id`，因此两个摄像头即使内部 track_id 同为 1，也能各自产生 loiter/intrusion。
- 聚集规则本来就按 camera 统计，不受影响。
- 测试 `test_two_cameras_same_frame_both_produce_loiter` 用同一张图分别请求两个 camera，断言两边都产生 loiter，并直接查库校验 `track.camera_id/start_time` 与响应一致。

## 3. 对 SPEC 的偏差 / 简化

SPEC 要求的功能、文件、接口、表、规则均已实现。下面是 SPEC 未写死或主动简化的点：

1. **数据库**：SQLite（`check_same_thread=False`）代替 PostgreSQL；没有 Redis 队列，/detect 同步处理。
2. **track_id**：跟踪器内部 id 与数据库 id 不同，对外统一用数据库 id。SPEC 未规定两者关系；这样绑定接口才能直接使用检测返回的 track_id。
3. **camera.status**：数据库是整数，API 是字符串；SPEC 只对 create 返回的 `"connecting"|"offline"` 做了规定。
4. **越界坐标**：使用归一化坐标，而不是像素坐标；因为 `detect` 接口没有传原图宽高。MockDetector 输出归一化框。
5. **聚集冷却**：复用 `EVENT_COOLDOWN`；默认 30 秒与 SPEC 一致。
6. **gather 的 start_time**：取“首次达到人数阈值”的时间，便于时间线看出聚集持续起点。
7. **snapshot_path**：未实现抓拍，写 NULL。
8. **人脸**：FaceMatcher 占位，不提取特征；绑定以 manual 为主。
9. **track 状态**：只有跟踪器删除轨迹时才置 0；被短暂遮挡但仍未超过 max_age 的轨迹保持 status=1、active=False。
10. **PUT 摄像头**：不自动重启工作线程。
11. **额外文件**：新增 `app/utils.py`（时间工具）与 `pytest.ini`（指定 tests 目录并关闭 pytest 自身缓存，避免本机沙箱写缓存目录产生无关警告）。其余文件与 SPEC 目录结构一致。
12. **测试临时库位置**：本机沙箱不允许写系统 Temp 目录，`tests/conftest.py` 把临时 SQLite 放在 `tests/.tmp/`（已 gitignore），每个用例后删除。
13. **多摄像头隔离**：每个 camera 一个 IoUTracker；行为去重键加 camera_id。SPEC 只要求 track 表带 camera_id，没有明确说明跟踪器和去重状态如何隔离，这里选择“物理隔离”，避免 track_id 冲突。
14. **/detect 只返回活跃轨迹**：历史 inactive 轨迹仍在库中，但响应只给本帧 active 轨迹；响应中的每条轨迹也带 `active` 字段（当前恒为 true）。
15. **线程停止超时**：`CameraWorker.stop` 返回 bool，Manager 只在确认退出后移除；API 停止失败返回 409，而不是假装成功。

## 4. 测试策略

| 文件 | 覆盖点 |
|---|---|
| test_tracker.py | 同框保持 track、移动后 IoU 匹配、超过 max_age 删除、新框新建 track |
| test_behavior.py | 11 秒触发 loiter、3 人 6 秒触发 gather、禁入区触发 intrusion、重复 evaluate 不重复产生事件 |
| test_api.py | 健康检查、创建摄像头、/detect 产生事件、人员注册、绑定、时间线、事件分页/过滤、错误信封、多摄像头同图各自触发 loiter、只返回 active 轨迹、非法参数 |
| test_video_gateway.py | 慢 process_frame 时 stop 超时返回 False 且保留线程引用，放行后 stop 确认退出 |
| test_detector.py | HttpDetector 正常解析、非 dict payload 返回 []、超时返回 []（monkeypatch，不联网） |

- 每个测试用独立临时 SQLite；API 测试不启动 CameraWorker 线程；`test_video_gateway.py` 为验证线程生命周期会启动一个短生命周期线程。
- 测试把 `loiter_seconds` 调到 0，保证单帧 /detect 就能产生可断言的事件；gather 阈值调高避免干扰。
- HTTP 检测器用 monkeypatch 覆盖 `httpx.Client`，不访问真实网络。
