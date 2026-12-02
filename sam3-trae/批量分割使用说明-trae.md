# SAM3 批量分割功能（-trae 新增文件说明）

在原有 `run_sam3_visualize.py`（单图、单次交互）之上增加批量能力：一次提交一个图片目录或 zip 包，
逐图分割并把掩膜、叠加图和任务状态落盘。模型结构、分割算法与权重加载方式均未改动。

## 1 新增文件

| 文件 | 作用 |
| --- | --- |
| `batch_config-trae.py` | 批量配置对象、参数校验、路径白名单（防止输出写进输入目录） |
| `batch_scan-trae.py` | 扫描目录 / 安全解压 zip，得到待处理图片清单 |
| `batch_segmenter-trae.py` | 复用 `Sam3Processor` 逐图分割，保存掩膜与叠加图 |
| `batch_store-trae.py` | SQLite 任务仓储（任务、明细、事件三张表，WAL 模式） |
| `batch_service-trae.py` | 任务服务：创建、执行、进度、取消、重试、断点续跑 |
| `batch_cli-trae.py` | 命令行入口（唯一入口，负责加载上面 5 个模块） |

模块文件名带 `-trae` 后缀，不是合法包名，所以由 `batch_cli-trae.py` 用 `importlib` 按依赖顺序
注册到 `sys.modules`；请通过该入口运行，不要直接 `import batch_config`。

## 2 运行环境

沿用项目现有依赖：`torch`、`torchvision`、`timm`、`Pillow`、`opencv-python`、已安装的 `sam3` 包。
无需新增第三方依赖，数据库使用标准库 `sqlite3`。

## 3 快速开始

```powershell
# 1) 处理整个目录，提示词可以给多个
python batch_cli-trae.py run --input D:/data/images --output D:/data/out --prompt person car

# 2) 处理 zip 包（自动解压到 <输出目录>/_input/ 下）
python batch_cli-trae.py run --input D:/data/imgs.zip --output D:/data/out --prompt person

# 3) 只看流程是否跑通：不加载权重，结果无意义
python batch_cli-trae.py run --input D:/data/images --output D:/data/out_demo --prompt person --random-weights
```

`run` 会依次打印 `job_id`、模型加载耗时、`[3/10 30.0%] ok  a.jpg` 形式的进度，最后打印任务汇总。

## 4 输出结构

```
D:/data/out/
  batch_jobs.db              # 任务数据库
  _input/<zip名>/            # 仅 zip 输入时出现
  <原相对目录>/<图片名>/
    person__mask.png         # 16 位单通道 PNG，0 为背景，1..N 为实例编号
    person__overlay.jpg      # 半透明掩膜 + 轮廓 + 检测框 + 置信度
    car__mask.png
    car__overlay.jpg
```

同一张图片只做一次图像编码，多个提示词复用 backbone 特征；`--no-overlay` 可关闭叠加图。

## 5 命令一览

| 命令 | 说明 |
| --- | --- |
| `run` | 创建并执行任务；`--no-worker` 只建任务 |
| `status --job-id ID --db DB` | 查看状态与进度；`--items FAILED` 打印明细，`--json` 输出 JSON |
| `list --db DB [--status S]` | 列出任务 |
| `cancel --job-id ID --db DB` | 取消任务，当前图片处理完后停止 |
| `retry --job-id ID --db DB` | 把失败明细重置为待处理并重新执行，`--no-worker` 只重置 |
| `work --db DB` | 处理队列中所有待执行任务（进程重启后的断点续跑） |

常用参数：`--threshold` 置信度阈值（默认 0.5）、`--device cuda|cpu`、`--max-retries` 单图重试次数
（默认 2）、`--no-recursive` 不递归子目录、`--idempotency-key` 幂等键（重复提交返回原任务）、
`--ckpt` 本地权重、`--db` 自定义数据库路径（默认 `<输出目录>/batch_jobs.db`）。

退出码：`0` 成功、`2` 参数错误、`3` 任务失败或部分失败、`4` 任务不存在或状态冲突。

## 6 任务状态

任务：`QUEUED → RUNNING → SUCCEEDED | PARTIAL | FAILED | CANCELLED`；
明细：`PENDING → RUNNING → SUCCEEDED | FAILED`，失败重试时短暂进入 `RETRYING`。
`PARTIAL` 表示部分图片失败，可用 `retry` 只重跑失败项。

进程被中断时任务停在 `RUNNING`，下次 `work` 会自动把中断任务放回队列，已成功的图片不会重复处理。

## 7 失败情形与排查

| 情形 | 表现 | 处理 |
| --- | --- | --- |
| 权重下载被拒（最常见） | `模型加载失败：403 ... Cannot access gated repo` | `facebook/sam3` 是受限仓库：先用 `hf auth login` 登录并申请权限，或直接指定本地权重 `--ckpt path/to/sam3.pt` |
| 权重文件不存在 | `模型加载失败：No such file or directory` | 检查 `--ckpt` 路径 |
| 显存不足 | `模型加载失败：CUDA out of memory` | 关闭其他占显存进程，或改用 `--device cpu`（很慢） |
| 图片损坏或格式伪装 | `FAILED ... 图片无法读取` | 删除或转换该图片后 `retry` |
| 输出目录不可写 / 磁盘满 | `FAILED ... Permission denied` 或写文件异常 | 换输出目录，清理磁盘 |
| 任务被取消 | 状态 `CANCELLED` | 重新 `run`，或 `retry` 后 `work` |

模型加载失败属于不可恢复错误，会立即把该张标记失败、其余明细标记跳过并结束任务（退出码 3），
不会逐张重复下载。逐张失败可用 `status --job-id ID --db DB --items FAILED` 查看具体 `error_message`。

## 8 已知限制

- 模型输入分辨率由权重固定为 1008，未开放为命令行参数（改小会和位置编码断言冲突）。
- 单进程、单卡顺序执行，默认按图片逐张处理以适配 8GB 显存；不做多 Worker 并发。
- 不提供图形界面，也不导出 COCO / YOLO / JSON 等格式化数据集，只输出掩膜与叠加图。
- 任务元数据保留在 SQLite 中，未实现按保留期自动清理（可自行删除过期任务目录与记录）。

## 9 与设计文档的对应关系

`SAM3批量分割功能项目设计说明书.docx` 中的 `BatchConfig`、`BatchSegmenter`、`BatchJobService`、
`JobRepository`、`BatchWorker`、CLI 组件分别对应本目录的
`batch_config-trae.py`、`batch_segmenter-trae.py`、`batch_service-trae.py`、`batch_store-trae.py`
（Worker 逻辑合并在 `batch_service-trae.py` 内）、`batch_cli-trae.py`；
数据库三张表与文档第 7 章的 `batch_job`、`batch_item`、`batch_event` 一致。
