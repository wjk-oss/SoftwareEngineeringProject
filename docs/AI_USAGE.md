# AI 编程使用说明

> 本文件用于说明哪些代码/文档由人工完成，哪些由 AI 编程助手辅助生成。项目实际开发在本地分支 `feature/video-behavior` 上进行。

## 一、工具与方式

- AI 编程助手：DeepSeek CodeBuddy / DeepSeek Harness 子代理（backend-dev）。
- 使用方式：由项目负责人编写实现规格（SPEC.md）、基础配置与数据结构，再把“核心业务模块”的实现任务交给 AI 子代理；AI 生成后由负责人运行测试、检查接口和文档。
- 没有把整个仓库直接丢给 AI；AI 只在 `video_behavior/` 新项目内生成代码，不改动原 SlickScout 源码。

## 二、人工完成的部分（手动编程）

| 文件/工作 | 说明 |
|---|---|
| `SPEC.md` | 需求、接口、表结构、行为规则、测试要求的实现契约，人工编写 |
| `app/config.py` | 环境变量读取与默认阈值，简单配置，人工编写 |
| `app/models.py` | Detection / Track / BehaviorEvent 三个 dataclass，人工编写 |
| `app/__init__.py`、各 `__init__.py` | 包声明，人工编写 |
| `requirements.txt`、`.gitignore` | 依赖与忽略规则，人工整理 |
| git 分支、提交、打包、备份 | 人工执行 |
| 最终代码走查与测试复核 | 人工执行 |

## 三、AI 辅助生成的部分

| 文件/模块 | 复杂程度 | 说明 |
|---|---|---|
| `app/services/tracker.py` | 复杂 | IoU 贪心匹配、轨迹生命周期，AI 生成后人工复核 |
| `app/services/behavior.py` | 复杂 | 滞留/聚集/越界规则与事件去重，AI 生成 |
| `app/services/video_gateway.py` | 复杂 | 摄像头线程、抽帧、关键帧调度，AI 生成 |
| `app/services/detector.py` | 中等 | Mock/HTTP 检测器适配，AI 生成 |
| `app/repository.py`、`app/db.py`、`schema.sql` | 中等 | SQLite 建表与参数化 CRUD，AI 生成 |
| `app/schemas.py`、`app/utils.py` | 简单 | 请求模型、统一响应封装、UTC 时间工具，AI 生成 |
| `app/api/*.py`、`app/main.py` | 简单 CRUD/装配 | AI 生成，人工检查响应格式 |
| `app/services/identity.py` | 简单占位 | FaceMatcher 空实现，真正人脸识别未接入 |
| `app/demo/simulate.py`、`run_demo.py` | 中等 | 无摄像头模拟脚本，AI 生成 |
| `tests/*.py` | 中等 | 跟踪、行为、API 测试，AI 生成后人工运行 |
| `README.md`、`docs/IMPLEMENTATION.md` | 文档 | AI 起草，人工校对 |
| `pytest.ini` | 简单配置 | 指定测试目录并关闭 pytest 缓存，AI 生成 |

## 四、如何区分

- 代码文件头有一行归属注释：
  - `# 手动编写（简单配置/数据结构）`
  - `# AI 辅助生成（DeepSeek CodeBuddy）— 复杂业务模块`
  - `# AI 辅助生成（DeepSeek CodeBuddy）— 简单 CRUD`
- 本文档与 `docs/IMPLEMENTATION.md` 的“实现说明”一起构成作业要求的说明材料。

## 五、复核记录

- 人工运行 `pytest -q`，全部用例通过后才会打包。
- 人工用 curl/TestClient 检查：创建摄像头 → 上传一帧 → 产生事件 → 注册人员 → 绑定 → 时间线查询。
- 对 AI 生成的 SQL、线程退出、时间比较逻辑做重点走查。
