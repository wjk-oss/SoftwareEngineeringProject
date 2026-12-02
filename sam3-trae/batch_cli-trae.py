"""批量分割命令行入口。

用法示例：
    python batch_cli-trae.py run --input D:/data/images --output D:/data/out --prompt person car
    python batch_cli-trae.py status --job-id <job_id>
    python batch_cli-trae.py list --status PARTIAL
    python batch_cli-trae.py cancel --job-id <job_id>
    python batch_cli-trae.py retry --job-id <job_id>
    python batch_cli-trae.py work --db D:/data/out/batch_jobs.db

说明：本目录下的模块文件名带 -trae 后缀，不是合法的 Python 包名，
因此由本文件按依赖顺序用 importlib 注册到 sys.modules，其余模块再用普通 import 引用。
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

_MODULES = [
    "batch_config",
    "batch_scan",
    "batch_segmenter",
    "batch_store",
    "batch_service",
]


def _load_local_modules():
    base = Path(__file__).resolve().parent
    for name in _MODULES:
        if name in sys.modules:
            continue
        path = base / f"{name}-trae.py"
        if not path.exists():
            raise SystemExit(f"缺少模块文件：{path}")
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)


_load_local_modules()

from batch_config import BatchConfig, ConfigError  # noqa: E402
from batch_service import BatchJobService, JobConflict, JobNotFound  # noqa: E402
from batch_store import JobStore  # noqa: E402

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_JOB_FAILED = 3
EXIT_CONFLICT = 4


def _progress(job_id, done, total, relative_path, ok):
    percent = done * 100.0 / total if total else 0.0
    flag = "ok  " if ok else "FAIL"
    print(f"[{done}/{total} {percent:5.1f}%] {flag} {relative_path}", flush=True)


def _print_status(payload):
    job = payload["job"]
    counts = payload["counts"]
    print(f"job_id   : {job['id']}")
    print(f"name     : {job['name']}")
    print(f"status   : {job['status']}")
    print(f"source   : {job['source_type']} {job['source_path']}")
    print(f"output   : {job['output_dir']}")
    print(f"prompts  : {', '.join(json.loads(job['prompts_json']))}")
    print(
        "progress : "
        f"{payload['finished']}/{job['total_items']} ({payload['percent']}%)  "
        f"成功 {counts.get('SUCCEEDED', 0)}，失败 {counts.get('FAILED', 0)}，"
        f"跳过 {counts.get('SKIPPED', 0)}"
    )
    if job.get("error_message"):
        print(f"error    : {job['error_code']} {job['error_message']}")


def cmd_run(args):
    config = BatchConfig(
        input_path=args.input,
        output_dir=args.output,
        prompts=args.prompt,
        threshold=args.threshold,
        device=args.device,
        max_retries=args.max_retries,
        recursive=not args.no_recursive,
        save_overlay=not args.no_overlay,
        db_path=args.db,
    )
    service = BatchJobService(
        config, load_weights=not args.random_weights, checkpoint=args.ckpt
    )
    job_id, created = service.create_job(
        name=args.name, idempotency_key=args.idempotency_key
    )
    print(f"job_id   : {job_id}{'' if created else '（幂等命中，复用已有任务）'}", flush=True)

    if args.no_worker:
        return EXIT_OK
    if not created and service.store.get_job(job_id)["status"] in (
        "SUCCEEDED",
        "PARTIAL",
        "CANCELLED",
    ):
        _print_status(service.progress(job_id))
        return EXIT_OK

    service.run_job(job_id, on_progress=_progress)
    payload = service.progress(job_id)
    _print_status(payload)
    return EXIT_OK if payload["job"]["status"] == "SUCCEEDED" else EXIT_JOB_FAILED


def cmd_status(args):
    service = BatchJobService(store=JobStore(args.db))
    payload = service.progress(args.job_id)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return EXIT_OK
    _print_status(payload)
    if args.items:
        for item in service.store.get_items(args.job_id, status=args.items, limit=50):
            print(
                f"  {item['status']:<9} {item['relative_path']} "
                f"instances={item['num_instances']} attempts={item['attempts']} "
                f"{item['error_message'] or ''}"
            )
    return EXIT_OK


def cmd_list(args):
    store = JobStore(args.db)
    jobs = store.list_jobs(status=args.status, limit=args.limit)
    if not jobs:
        print("没有匹配的任务")
        return EXIT_OK
    for job in jobs:
        print(
            f"{job['id']}  {job['status']:<9} {job['created_at']}  "
            f"{job['succeeded_items']}/{job['total_items']}  {job['name']}"
        )
    return EXIT_OK


def cmd_cancel(args):
    service = BatchJobService(store=JobStore(args.db))
    service.cancel_job(args.job_id)
    print(f"已取消任务 {args.job_id}（正在处理的图片完成后生效）")
    return EXIT_OK


def cmd_retry(args):
    store = JobStore(args.db)
    service = BatchJobService(
        store=store, load_weights=not args.random_weights, checkpoint=args.ckpt
    )
    count = service.retry_job(args.job_id)
    print(f"已重置 {count} 条失败明细，任务重新入队")
    if args.no_worker:
        return EXIT_OK
    service.run_queue(on_progress=_progress)
    payload = service.progress(args.job_id)
    _print_status(payload)
    return EXIT_OK if payload["job"]["status"] == "SUCCEEDED" else EXIT_JOB_FAILED


def cmd_work(args):
    service = BatchJobService(
        store=JobStore(args.db),
        load_weights=not args.random_weights,
        checkpoint=args.ckpt,
    )
    results = service.run_queue(on_progress=_progress)
    print(f"已处理 {len(results)} 个任务")
    failed = [job_id for job_id, status in results if status != "SUCCEEDED"]
    return EXIT_JOB_FAILED if failed else EXIT_OK


def build_parser():
    parser = argparse.ArgumentParser(
        prog="batch_cli-trae.py", description="SAM3 批量图像分割（CLI）"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="创建并执行一个批量分割任务")
    run.add_argument("--input", required=True, help="图片目录或 .zip 包")
    run.add_argument("--output", required=True, help="结果输出目录")
    run.add_argument(
        "--prompt", nargs="+", required=True, help="一个或多个文本提示词"
    )
    run.add_argument("--threshold", type=float, default=0.5, help="置信度阈值")
    run.add_argument("--device", default="cuda", choices=["cuda", "cpu"])
    run.add_argument("--max-retries", type=int, default=2, help="单图失败重试次数")
    run.add_argument("--no-recursive", action="store_true", help="不递归子目录")
    run.add_argument("--no-overlay", action="store_true", help="不保存叠加图")
    run.add_argument("--db", default=None, help="数据库路径，默认 <output>/batch_jobs.db")
    run.add_argument("--name", default=None, help="任务名称，默认取输入目录名")
    run.add_argument("--idempotency-key", default=None, help="幂等键，重复提交返回原任务")
    run.add_argument("--no-worker", action="store_true", help="只创建任务，不立即执行")
    run.add_argument("--ckpt", default=None, help="本地权重路径")
    run.add_argument(
        "--random-weights",
        action="store_true",
        help="不加载权重，仅用于跑通流程的冒烟测试",
    )
    run.set_defaults(func=cmd_run)

    status = sub.add_parser("status", help="查询任务状态与进度")
    status.add_argument("--job-id", required=True)
    status.add_argument("--db", required=True)
    status.add_argument("--items", default=None, help="同时打印指定状态的明细")
    status.add_argument("--json", action="store_true", help="以 JSON 输出")
    status.set_defaults(func=cmd_status)

    list_cmd = sub.add_parser("list", help="列出任务")
    list_cmd.add_argument("--db", required=True)
    list_cmd.add_argument("--status", default=None)
    list_cmd.add_argument("--limit", type=int, default=20)
    list_cmd.set_defaults(func=cmd_list)

    cancel = sub.add_parser("cancel", help="取消任务")
    cancel.add_argument("--job-id", required=True)
    cancel.add_argument("--db", required=True)
    cancel.set_defaults(func=cmd_cancel)

    retry = sub.add_parser("retry", help="重试失败明细")
    retry.add_argument("--job-id", required=True)
    retry.add_argument("--db", required=True)
    retry.add_argument("--no-worker", action="store_true", help="只重置状态，不立即执行")
    retry.add_argument("--ckpt", default=None)
    retry.add_argument("--random-weights", action="store_true", help="不加载权重，仅冒烟测试")
    retry.set_defaults(func=cmd_retry)

    work = sub.add_parser("work", help="处理队列中所有待执行任务（断点续跑）")
    work.add_argument("--db", required=True)
    work.add_argument("--ckpt", default=None)
    work.add_argument("--random-weights", action="store_true", help="不加载权重，仅冒烟测试")
    work.set_defaults(func=cmd_work)

    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ConfigError as exc:
        print(f"参数错误：{exc}", file=sys.stderr)
        return EXIT_USAGE
    except (JobNotFound, JobConflict) as exc:
        print(f"操作失败：{exc}", file=sys.stderr)
        return EXIT_CONFLICT
    except KeyboardInterrupt:
        print("\n已中断，任务保留在数据库中，可用 work 断点续跑", file=sys.stderr)
        return EXIT_ERROR
    except Exception as exc:  # 兜底：避免命令行直接抛栈，退出码可被脚本识别
        print(f"执行失败：{exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
