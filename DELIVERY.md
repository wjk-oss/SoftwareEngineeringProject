# 交付说明

## 1. 分支与提交

- 仓库：`video_behavior/.git`
- 当前分支：`feature/video-behavior`
- 提交：以 `feature/video-behavior` 分支 HEAD 为准（功能实现提交后另有文档修订）
- 基线分支：`main`（仅有 SPEC、手动配置与数据结构）

## 2. 运行与验证

```powershell
cd video_behavior
D:/miniforge/main/25.3/envs/slickscout/python.exe -m pytest -q
D:/miniforge/main/25.3/envs/slickscout/python.exe run_demo.py
D:/miniforge/main/25.3/envs/slickscout/python.exe -m uvicorn app.main:app --port 8000
```

- 测试结果：`22 passed`（2 条依赖侧弃用 warning，不影响）。
- 演示脚本：无 GPU、无网络、无摄像头即可产生滞留/聚集事件。
- 接口文档：启动后访问 http://127.0.0.1:8000/docs

## 3. 功能范围

- F1：摄像头配置、模拟/RTSP 帧源、抽帧、关键帧检测、轨迹与事件入库。
- F2：人员档案、IoU 跟踪、滞留/聚集/越界规则、人工绑定、人员时间线、事件分页查询。
- 默认 SQLite + MockDetector；可通过环境变量切换 HTTP 检测器。

## 4. AI 编程说明

见 `docs/AI_USAGE.md`。简要说明：

- 人工：SPEC、`app/config.py`、`app/models.py`、包声明、依赖与打包、最终走查。
- AI 辅助：跟踪器、行为引擎、视频网关、检测器、Repository/API、测试与 README 初稿。
- 每个代码文件头都有 `手动编写` 或 `AI 辅助生成` 标注。

## 5. 已知限制

- SQLite 代替 PostgreSQL，单机 Demo。
- 规则行为代替 ST-GCN 等模型；人脸识别为占位。
- 越界区使用归一化坐标；HTTP 检测器返回像素框需调用方归一化。
- 未做鉴权、前端和真实 RTSP 的长时间稳定性测试。

## 6. 压缩包内容

`video_behavior.zip` 包含 `app/`、`tests/`、`docs/`、`README.md`、`SPEC.md`、`DELIVERY.md`、`requirements.txt`、`run_demo.py`、`pytest.ini`；不包含 `.git`、`__pycache__`、`tests/.tmp` 和本地数据库。
