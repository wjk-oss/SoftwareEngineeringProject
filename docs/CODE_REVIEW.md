# 代码审查与静态分析报告（3.2）

## 1. 审查对象与环境

- 对象：`video_behavior/`（本次新增代码，不包含原 SAM3 项目）
- 语言/框架：Python 3.12、FastAPI、SQLite、Pydantic
- 静态分析工具：**Ruff 0.17.6**（集成 Pyflakes、pycodestyle、flake8-bugbear、flake8-bandit（S 规则）、pyupgrade、RUF 等规则）
- 补充检查：`python -m compileall`、`pytest`、**OSV.dev** 依赖漏洞查询、人工安全走查
- 说明：当前机器没有安装 SonarQube Server、SonarScanner、CodeQL CLI（`Get-Command` 均未找到，且无 Docker），因此没有生成 SonarQube/CodeQL 原始报告；改用 Ruff 的 S（安全）规则 + OSV + 人工审查作为等价检查，并在第 6 节明确说明未覆盖项。

## 2. 扫描命令

```powershell
cd D:/work_spase/SoftWareEngineering/code/video_behavior
D:/work_spase/SoftWareEngineering/code/.tools/ruff/ruff-0.17.6.data/scripts/ruff.exe ^
  check app tests --output-format concise

D:/miniforge/main/25.3/envs/slickscout/python.exe -m compileall -q app
D:/miniforge/main/25.3/envs/slickscout/python.exe -m pytest -q
```

`ruff.toml` 中启用的规则：

```toml
select = ["E", "F", "W", "B", "S", "C4", "UP", "SIM", "RUF"]
ignore = ["E501", "B008", "S101", "RUF001", "RUF002", "RUF003"]
```

忽略项均为“明确不适用”的规则：B008 是 FastAPI 的 `Depends/File` 惯用法；S101 是 pytest 的 assert；RUF001-003 是中文注释/字符串标点误报；E501 为行宽，本项目不强制。

## 3. 首轮扫描结果

- 首轮 `--select S,B,F,E9`：**140 条**
  - B008：FastAPI 依赖注入默认值（框架惯用法，误报）
  - S101：测试中的 assert（测试代码正常写法）
  - F401：2 条未使用导入
  - S608：3 条 SQL 字符串拼接告警
  - S110：1 条 `try/except/pass`
- 打开完整规则后：314 条，其中绝大多数是 RUF001-003 对中文标点的误报；排除后剩余 10 条真实/可修问题。

## 4. 修复清单

| # | 规则 | 位置 | 问题 | 修复 |
|---|---|---|---|---|
| 1 | S608 | `app/repository.py` | 事件查询用 f-string/字符串拼接 WHERE | 改为**固定 SQL + 可选参数**（`? IS NULL OR ...`），不再拼接 SQL；3 处查询全部改造 |
| 2 | 人工审查 | `app/api/cameras.py` | `/detect` 无上传大小上限，可能被大文件拖垮内存 | 增加 `MAX_FRAME_BYTES = 10 MB`，超限返回 413 + 统一错误信封；补测试 |
| 3 | 人工审查 | `app/services/video_gateway.py` | `/detect` 与 CameraWorker 可能并发修改 tracker/映射 | 给 `VideoService.process_frame` 加 `RLock` 串行化；注释说明 Demo 取舍 |
| 4 | S110 | `app/services/video_gateway.py` | 释放帧源失败被静默吞掉 | 改为 `logger.warning(..., exc_info=True)` |
| 5 | F401 | `app/config.py`、`app/models.py` | 导入未使用的 `dataclasses.field` | 删除未使用导入 |
| 6 | UP012 | 多处 | `.encode("utf-8")` 冗余 | 改为 `.encode()`（6 处） |
| 7 | W292 | 3 个文件 | 文件末尾缺换行 | 补换行 |
| 8 | E402 | `tests/conftest.py` | 为设置 `APP_DB_PATH` 必须先 import 环境变量再 import app | 加 `# noqa: E402` 并写明原因，属于有意为之 |
| 9 | B008/S101 | `app/api/*`、`tests/*` | FastAPI 依赖注入、pytest assert | 在 `ruff.toml` 中按项目约定忽略，并注释说明 |

修复后关键代码变化：

```python
# 修复前：动态拼接 SQL
where_sql = " WHERE " + " AND ".join(conditions)
conn.execute(f"SELECT COUNT(*) FROM behavior_event{where_sql}", params)

# 修复后：固定 SQL + 可选参数，无字符串拼接
sql_total = """
    SELECT COUNT(*) FROM behavior_event
    WHERE (? IS NULL OR person_id = ?)
      AND (? IS NULL OR behavior_type = ?)
      AND (? IS NULL OR start_time >= ?)
      AND (? IS NULL OR start_time <= ?)
"""
conn.execute(sql_total, [person_id, person_id, behavior_type, behavior_type,
                         start, start, end, end])
```

## 5. 依赖漏洞检查（OSV）

对当前运行环境中的 8 个直接依赖查询 OSV.dev（PyPI 生态），结果：

| 包 | 版本 | 已知漏洞 |
|---|---|---|
| fastapi | 0.141.1 | 无 |
| starlette | 1.6.0 | 无 |
| uvicorn | 0.53.0 | 无 |
| pydantic | 2.13.5 | 无 |
| httpx | 0.28.1 | 无 |
| requests | 2.34.2 | 无 |
| numpy | 1.26.4 | 无 |
| pytest | 9.1.1 | 无 |

说明：`requirements.txt` 使用版本范围而不是锁文件；本表是当前演示环境的结果，生产部署应生成 lock 文件并纳入 CI 定期扫描。

## 6. 人工安全走查与已知限制

| 检查项 | 结论 |
|---|---|
| SQL 注入 | 已修复；Repository 全部使用参数化 SQL |
| 上传 DoS | 已加 10 MB 限制；仍建议在网关层限制请求体大小 |
| 认证/鉴权 | **未实现**。这是课程 Demo 的明确限制；生产应在网关加 Token/OAuth，并限制 `/api/video/*/detect` |
| 密钥/密码硬编码 | 未发现 |
| 异常信息泄露 | 统一 500 兜底，不返回堆栈；日志记录详细异常 |
| SSRF | `HttpDetector` 的 base URL 只来自环境变量，不能由请求参数控制 |
| 路径遍历 | 上传图片只读入内存，不落盘；`photo_path` 仅作为字符串存储 |
| 线程安全 | `process_frame` 已加锁；多 GPU/多进程场景需改为按 camera 分片 |
| 人脸隐私 | `FaceMatcher` 为占位，不实际提取/比对人脸；生产需单独做合规评估 |

## 7. 最终结果

- `ruff check app tests`：**All checks passed!**（0 条）
- `python -m compileall -q app`：通过
- `pytest -q`：**23 passed**（2 条依赖侧 warning）
- 报告结论：新增代码无已知静态分析告警；仍保留“无认证、Mock 检测器、规则行为”等课程 Demo 限制，已在 `docs/IMPLEMENTATION.md` 记录。

## 8. 复现

```powershell
cd D:/work_spase/SoftWareEngineering/code/video_behavior
D:/work_spase/SoftWareEngineering/code/.tools/ruff/ruff-0.17.6.data/scripts/ruff.exe check app tests
D:/miniforge/main/25.3/envs/slickscout/python.exe -m pytest -q
```
