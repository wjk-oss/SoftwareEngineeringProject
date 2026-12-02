"""批量任务服务：创建任务、执行任务、进度统计、取消与失败重试。

服务层不知道 HTTP，也不关心命令行长什么样；CLI 与后续 API 都调用这里。
任务状态机：PENDING/QUEUED → RUNNING → (SUCCEEDED | PARTIAL | FAILED | CANCELLED)。
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

from batch_scan import scan_inputs
from batch_segmenter import BatchSegmenter, SegmentError
from batch_store import JobStore, utc_now

ACTIVE_STATUSES = ("PENDING", "QUEUED", "RUNNING")
TERMINAL_STATUSES = ("SUCCEEDED", "PARTIAL", "FAILED", "CANCELLED")


class JobNotFound(LookupError):
    """任务不存在。"""


class JobConflict(RuntimeError):
    """任务当前状态不允许该操作，例如取消已结束的任务。"""


def runtime_config(job):
    """从数据库记录还原出执行期需要的配置字段。"""
    return SimpleNamespace(
        output_dir=Path(job["output_dir"]),
        prompts=json.loads(job["prompts_json"]),
        threshold=float(job["confidence_threshold"]),
        device=job["device"],
        max_retries=int(job["max_retries"]),
        save_overlay=bool(job["save_overlay"]),
    )


class BatchJobService:
    def __init__(self, config=None, store=None, load_weights=True, checkpoint=None):
        self.config = config
        self.store = store or JobStore(config.db_path)
        self.load_weights = load_weights
        self.checkpoint = checkpoint
        self._segmenters = {}

    # ---------- 任务生命周期 ----------

    def create_job(self, name=None, idempotency_key=None):
        """扫描输入并写入任务与明细，返回 (job_id, 是否新建)。"""
        if self.config is None:
            raise RuntimeError("未提供 BatchConfig，无法创建任务")
        if idempotency_key:
            existing = self.store.find_by_idempotency(idempotency_key)
            if existing:
                return existing["id"], False

        pairs = scan_inputs(self.config)
        job = {
            "name": name or self.config.input_path.stem,
            "prompts_json": json.dumps(self.config.prompts, ensure_ascii=False),
            "confidence_threshold": self.config.threshold,
            "device": self.config.device,
            "max_retries": self.config.max_retries,
            "save_overlay": self.config.save_overlay,
            "recursive": self.config.recursive,
            "source_type": self.config.source_type,
            "source_path": str(self.config.input_path),
            "output_dir": str(self.config.output_dir),
            "status": "QUEUED",
            "config_json": json.dumps(self.config.as_dict(), ensure_ascii=False),
            "idempotency_key": idempotency_key,
        }
        job_id = self.store.create_job(job, pairs)
        self.store.add_event(
            job_id,
            "job.created",
            f"输入 {self.config.source_type}，共 {len(pairs)} 张图片",
        )
        return job_id, True

    def cancel_job(self, job_id):
        job = self._require_job(job_id)
        if job["status"] in TERMINAL_STATUSES:
            raise JobConflict(f"任务已是终态 {job['status']}，无法取消")
        self.store.update_job(
            job_id, status="CANCELLED", finished_at=utc_now(), error_code="CANCELLED"
        )
        self.store.add_event(job_id, "job.cancelled", "用户取消任务", level="WARN")
        return True

    def retry_job(self, job_id):
        """把失败明细重置为待处理，任务重新入队。"""
        job = self._require_job(job_id)
        if job["status"] not in ("PARTIAL", "FAILED", "CANCELLED"):
            raise JobConflict(f"任务状态 {job['status']} 不需要重试")
        count = self.store.reset_failed_items(job_id)
        if count == 0:
            raise JobConflict("任务没有失败明细，无需重试")
        self.store.update_job(
            job_id,
            status="QUEUED",
            finished_at=None,
            error_code=None,
            error_message=None,
            failed_items=0,
        )
        self.store.add_event(job_id, "job.retried", f"重置 {count} 条失败明细")
        return count

    def progress(self, job_id):
        job = self._require_job(job_id)
        counts = self.store.counts(job_id)
        total = job["total_items"]
        finished = sum(
            counts.get(status, 0)
            for status in ("SUCCEEDED", "FAILED", "SKIPPED", "CANCELLED")
        )
        percent = round(finished * 100.0 / total, 1) if total else 0.0
        return {
            "job": job,
            "counts": counts,
            "finished": finished,
            "percent": percent,
        }

    # ---------- 执行 ----------

    def run_queue(self, on_progress=None):
        """顺序处理队列中的所有任务，返回 [(job_id, 结束状态), ...]。"""
        recovered = self.store.recover_running()
        if recovered:
            print(f"[batch] 回收 {recovered} 个中断任务，重新入队", flush=True)
        processed = []
        while True:
            job_id = self.store.claim_next_job()
            if not job_id:
                break
            job = self.run_job(job_id, on_progress=on_progress)
            processed.append((job_id, job["status"]))
        return processed

    def run_job(self, job_id, on_progress=None):
        job = self._require_job(job_id)
        if job["status"] == "CANCELLED":
            raise JobConflict("任务已取消，无法执行")
        if job["status"] != "RUNNING":
            self.store.update_job(job_id, status="RUNNING", started_at=utc_now())
            job = self._require_job(job_id)
        cfg = runtime_config(job)
        segmenter = self._segmenter_for(job, cfg)
        items = self.store.get_items(
            job_id, status=["PENDING", "RETRYING", "RUNNING"], limit=1_000_000
        )
        total = job["total_items"]
        done = total - len(items)
        print(
            f"[batch] 开始任务 {job_id}（{len(items)} 张待处理 / 共 {total} 张）",
            flush=True,
        )

        for item in items:
            current = self.store.get_job(job_id)
            if current["status"] == "CANCELLED":
                self.store.update_item(item["id"], status="CANCELLED", finished_at=utc_now())
                done += 1
                continue

            try:
                ok = self._process_item(job_id, item, cfg, segmenter)
            except SegmentError as exc:
                # 模型加载失败等不可恢复错误：本张失败，其余明细跳过，任务立即结束
                self._abort_job(job_id, item, exc)
                break
            done += 1
            self._sync_counters(job_id)
            if on_progress:
                on_progress(job_id, done, total, item["relative_path"], ok)

        self._finalize(job_id)
        return self.store.get_job(job_id)

    def _process_item(self, job_id, item, cfg, segmenter):
        """处理单张图片，失败按租约重试，最终写回 SUCCEEDED / FAILED。"""
        attempts = item["attempts"]
        while True:
            attempts += 1
            started = time.time()
            self.store.update_item(
                item["id"],
                status="RUNNING",
                attempts=attempts,
                started_at=utc_now(),
            )
            try:
                image_rgb, results = segmenter.segment_image(
                    item["source_path"], cfg.prompts
                )
                saved = segmenter.save_results(item["relative_path"], image_rgb, results)
            except (SegmentError, OSError) as exc:
                message = str(exc)
                if isinstance(exc, SegmentError) and exc.fatal:
                    # 模型不可用，重试没有意义，交给 run_job 统一收尾
                    self.store.update_item(
                        item["id"],
                        status="FAILED",
                        error_code="MODEL_LOAD_FAILED",
                        error_message=message,
                        duration_ms=int((time.time() - started) * 1000),
                        finished_at=utc_now(),
                    )
                    raise
                if attempts <= cfg.max_retries:
                    wait = min(2 ** (attempts - 1), 5)
                    self.store.update_item(
                        item["id"], status="RETRYING", error_message=message
                    )
                    self.store.add_event(
                        job_id,
                        "item.retrying",
                        f"{item['relative_path']} 第 {attempts} 次失败：{message}",
                        level="WARN",
                        item_id=item["id"],
                    )
                    time.sleep(wait)
                    continue
                self.store.update_item(
                    item["id"],
                    status="FAILED",
                    error_code="SEGMENT_FAILED",
                    error_message=message,
                    duration_ms=int((time.time() - started) * 1000),
                    finished_at=utc_now(),
                )
                self.store.add_event(
                    job_id,
                    "item.failed",
                    f"{item['relative_path']}：{message}",
                    level="ERROR",
                    item_id=item["id"],
                )
                return False

            height, width = image_rgb.shape[:2]
            self.store.update_item(
                item["id"],
                status="SUCCEEDED",
                width=width,
                height=height,
                num_instances=saved["num_instances"],
                mask_path=saved["mask_path"],
                overlay_path=saved["overlay_path"],
                duration_ms=int((time.time() - started) * 1000),
                finished_at=utc_now(),
            )
            return True

    def _abort_job(self, job_id, item, exc):
        """模型不可用时中止任务：其余明细标记跳过，避免逐张重复尝试。"""
        remaining = self.store.get_items(
            job_id, status=["PENDING", "RETRYING", "RUNNING"], limit=1_000_000
        )
        for other in remaining:
            self.store.update_item(
                other["id"],
                status="SKIPPED",
                error_code="MODEL_UNAVAILABLE",
                error_message="任务因模型加载失败中止",
                finished_at=utc_now(),
            )
        self.store.update_job(
            job_id, error_code="MODEL_LOAD_FAILED", error_message=str(exc)
        )
        self.store.add_event(
            job_id,
            "job.aborted",
            f"{item['relative_path']} 触发中止：{exc}",
            level="ERROR",
        )

    def _segmenter_for(self, job, cfg):
        key = job["device"]
        segmenter = self._segmenters.get(key)
        if segmenter is None:
            segmenter = BatchSegmenter(
                cfg, load_weights=self.load_weights, checkpoint=self.checkpoint
            )
            self._segmenters[key] = segmenter
        else:
            # 同一进程内复用模型，但输出目录、提示词和阈值跟随当前任务
            segmenter.config = cfg
            if segmenter.processor is not None:
                segmenter.processor.confidence_threshold = cfg.threshold
        return segmenter

    def _sync_counters(self, job_id):
        counts = self.store.counts(job_id)
        self.store.update_job(
            job_id,
            succeeded_items=counts.get("SUCCEEDED", 0),
            failed_items=counts.get("FAILED", 0),
            skipped_items=counts.get("SKIPPED", 0),
        )

    def _finalize(self, job_id):
        job = self.store.get_job(job_id)
        counts = self.store.counts(job_id)
        succeeded = counts.get("SUCCEEDED", 0)
        failed = counts.get("FAILED", 0)
        cancelled = counts.get("CANCELLED", 0)

        if job["status"] == "CANCELLED" or cancelled:
            status = "CANCELLED"
        elif failed and not succeeded:
            status = "FAILED"
        elif failed:
            status = "PARTIAL"
        else:
            status = "SUCCEEDED"

        self.store.update_job(
            job_id,
            status=status,
            succeeded_items=succeeded,
            failed_items=failed,
            skipped_items=counts.get("SKIPPED", 0),
            finished_at=utc_now(),
        )
        self.store.add_event(
            job_id,
            "job.finished",
            f"任务结束：{status}，成功 {succeeded}，失败 {failed}",
        )
        return status

    def _require_job(self, job_id):
        job = self.store.get_job(job_id)
        if not job:
            raise JobNotFound(f"任务不存在：{job_id}")
        return job
