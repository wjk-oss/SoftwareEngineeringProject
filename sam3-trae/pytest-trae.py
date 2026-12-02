"""sam3-trae 批量分割功能的单元测试，用于生成覆盖率报告。

运行方式（在本文件所在目录执行）：
    coverage run --source=. -m pytest pytest-trae.py -q
    coverage xml -o coverage.xml
    coverage report -m

说明：
1. 文件名带 -trae，不是合法的 import 名，所以统一由 importlib 按路径加载，
   batch_cli-trae.py 会把其余模块注册进 sys.modules，测试直接复用。
2. 测试不加载真实权重，也不访问网络；模型相关部分用假对象替换，
   因此可在 CPU、无 GPU 的机器上跑完。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import zipfile
from pathlib import Path

import numpy as np
import pytest
import torch
from PIL import Image

BASE = Path(__file__).resolve().parent


def _load_cli():
    """按路径加载 CLI，它会把 5 个业务模块注册到 sys.modules。"""
    if "batch_cli" in sys.modules:
        return sys.modules["batch_cli"]
    spec = importlib.util.spec_from_file_location("batch_cli", BASE / "batch_cli-trae.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["batch_cli"] = module
    spec.loader.exec_module(module)
    return module


CLI = _load_cli()
batch_config = sys.modules["batch_config"]
batch_scan = sys.modules["batch_scan"]
batch_segmenter = sys.modules["batch_segmenter"]
batch_store = sys.modules["batch_store"]
batch_service = sys.modules["batch_service"]

BatchConfig = batch_config.BatchConfig
ConfigError = batch_config.ConfigError
JobStore = batch_store.JobStore
BatchJobService = batch_service.BatchJobService
SegmentError = batch_segmenter.SegmentError


# ---------- 公共夹具 ----------


def make_image(path: Path, size=(8, 6), color=(120, 60, 30)):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)
    return path


@pytest.fixture
def image_dir(tmp_path):
    root = tmp_path / "images"
    make_image(root / "a.jpg")
    make_image(root / "sub" / "b.png")
    (root / "note.txt").write_text("not an image", encoding="utf-8")
    (root / ".hidden").mkdir()
    make_image(root / ".hidden" / "c.jpg")
    return root


@pytest.fixture
def config(tmp_path, image_dir):
    return BatchConfig(
        input_path=image_dir,
        output_dir=tmp_path / "out",
        prompts=["person", "car"],
        threshold=0.4,
        device="cpu",
        max_retries=0,
    )


@pytest.fixture
def store(tmp_path):
    return JobStore(tmp_path / "db" / "jobs.db")


@pytest.fixture
def service(config, store):
    return BatchJobService(config, store=store)


class FakeProcessor:
    """冒充 Sam3Processor：返回固定的一张掩膜和框。"""

    confidence_threshold = 0.5

    def set_image(self, image):
        return {"image": image}

    def set_text_prompt(self, state, prompt):
        mask = torch.zeros((1, 1, 8, 8), dtype=torch.bool)
        mask[..., 2:6, 2:6] = True
        return {
            "masks": mask,
            "boxes": torch.tensor([[2.0, 2.0, 6.0, 6.0]]),
            "scores": torch.tensor([0.9]),
        }


class FakeSegmenter:
    """替换 BatchSegmenter，避免加载真实模型。"""

    def __init__(self, fail_times=0, fatal=False):
        self.fail_times = fail_times
        self.fatal = fatal

    def segment_image(self, image_path, prompts=None):
        if self.fail_times > 0:
            self.fail_times -= 1
            raise SegmentError("模拟分割失败", fatal=self.fatal)
        image = np.zeros((6, 8, 3), dtype=np.uint8)
        mask = np.zeros((6, 8), dtype=bool)
        mask[1:5, 2:6] = True
        results = []
        for prompt in prompts or ["person"]:
            results.append(
                {
                    "prompt": prompt,
                    "masks": [mask],
                    "boxes": np.array([[2, 1, 6, 5]], dtype=float),
                    "scores": np.array([0.9], dtype=float),
                }
            )
        return image, results

    def save_results(self, rel_path, image_rgb, results):
        return {"num_instances": 1, "mask_path": "m.png", "overlay_path": "o.jpg"}


# ---------- batch_config ----------


class TestBatchConfig:
    def test_valid_config(self, config, image_dir):
        assert config.source_type == "dir"
        assert config.prompts == ["person", "car"]
        assert config.threshold == 0.4
        assert config.db_path.parent.exists()
        data = config.as_dict()
        assert data["prompts"] == ["person", "car"]
        assert data["confidence_threshold"] == 0.4
        assert data["save_overlay"] is True

    def test_empty_prompt_rejected(self, tmp_path, image_dir):
        with pytest.raises(ConfigError, match="提示词"):
            BatchConfig(image_dir, tmp_path / "out", ["   "])

    def test_bad_threshold(self, tmp_path, image_dir):
        with pytest.raises(ConfigError, match="阈值"):
            BatchConfig(image_dir, tmp_path / "out", ["person"], threshold=1.5)

    def test_negative_retries(self, tmp_path, image_dir):
        with pytest.raises(ConfigError, match="重试"):
            BatchConfig(image_dir, tmp_path / "out", ["person"], max_retries=-1)

    def test_bad_device(self, tmp_path, image_dir):
        with pytest.raises(ConfigError, match="device"):
            BatchConfig(image_dir, tmp_path / "out", ["person"], device="tpu")

    def test_missing_input(self, tmp_path):
        with pytest.raises(ConfigError, match="不存在"):
            BatchConfig(tmp_path / "nope", tmp_path / "out", ["person"])

    def test_unsupported_input(self, tmp_path):
        bad = tmp_path / "data.txt"
        bad.write_text("x", encoding="utf-8")
        with pytest.raises(ConfigError, match=r"图片目录或 \.zip"):
            BatchConfig(bad, tmp_path / "out", ["person"])

    def test_output_inside_input(self, image_dir):
        with pytest.raises(ConfigError, match="输出目录"):
            BatchConfig(image_dir, image_dir / "out", ["person"])

    def test_db_inside_input(self, image_dir):
        with pytest.raises(ConfigError, match="数据库"):
            BatchConfig(
                image_dir,
                image_dir.parent / "out",
                ["person"],
                db_path=image_dir / "jobs.db",
            )

    def test_ensure_allowed(self, config, image_dir):
        assert config.ensure_allowed(image_dir / "a.jpg")
        outside = Path("C:/Windows") / "system.ini"
        with pytest.raises(ConfigError, match="不在允许"):
            config.ensure_allowed(outside)

    def test_zip_source_type(self, tmp_path, image_dir):
        zip_path = tmp_path / "imgs.zip"
        with zipfile.ZipFile(zip_path, "w") as package:
            package.write(image_dir / "a.jpg", "a.jpg")
        cfg = BatchConfig(zip_path, tmp_path / "out", ["person"])
        assert cfg.source_type == "zip"
        assert cfg.extract_dir.name == "imgs"

    def test_prompt_sanitize(self):
        used = set()
        assert batch_config.sanitize_prompt("person car", used) == "person_car"
        assert batch_config.sanitize_prompt("person car", used) == "person_car_2"
        assert batch_config.sanitize_prompt("!!!", used)
        assert batch_config.sanitize_prompt("", used)


# ---------- batch_scan ----------


class TestBatchScan:
    def test_is_image(self, image_dir):
        assert batch_scan.is_image(image_dir / "a.jpg")
        assert not batch_scan.is_image(image_dir / "note.txt")

    def test_iter_dir_images_skips_hidden_and_non_image(self, image_dir):
        found = batch_scan.iter_dir_images(image_dir)
        names = sorted(p.name for p in found)
        assert names == ["a.jpg", "b.png"]

    def test_iter_dir_images_non_recursive(self, image_dir):
        found = batch_scan.iter_dir_images(image_dir, recursive=False)
        assert [p.name for p in found] == ["a.jpg"]

    def test_scan_dir(self, config):
        pairs = batch_scan.scan_inputs(config)
        assert [rel for rel, _ in pairs] == ["a.jpg", "sub/b.png"]

    def test_scan_dir_without_images(self, tmp_path, config):
        empty = tmp_path / "empty"
        empty.mkdir()
        cfg = BatchConfig(empty, tmp_path / "out2", ["person"])
        with pytest.raises(ConfigError, match="没有找到图片"):
            batch_scan.scan_inputs(cfg)

    def test_safe_extract_zip(self, tmp_path, image_dir):
        zip_path = tmp_path / "ok.zip"
        with zipfile.ZipFile(zip_path, "w") as package:
            package.write(image_dir / "a.jpg", "a.jpg")
            package.writestr("dir/", "")
            package.writestr("dir/b.png", b"fake")
        dest = batch_scan.safe_extract_zip(zip_path, tmp_path / "extract")
        assert (dest / "a.jpg").exists()
        assert (dest / "dir" / "b.png").exists()

    def test_zip_slip_rejected(self, tmp_path):
        zip_path = tmp_path / "evil.zip"
        with zipfile.ZipFile(zip_path, "w") as package:
            package.writestr("../evil.txt", "x")
        with pytest.raises(ConfigError, match="非法路径"):
            batch_scan.safe_extract_zip(zip_path, tmp_path / "extract")

    def test_zip_absolute_path_rejected(self, tmp_path):
        zip_path = tmp_path / "abs.zip"
        with zipfile.ZipFile(zip_path, "w") as package:
            package.writestr("/abs.txt", "x")
        with pytest.raises(ConfigError, match="非法路径"):
            batch_scan.safe_extract_zip(zip_path, tmp_path / "extract")

    def test_zip_too_many_entries(self, tmp_path, monkeypatch):
        zip_path = tmp_path / "big.zip"
        with zipfile.ZipFile(zip_path, "w") as package:
            package.writestr("a.txt", "x")
            package.writestr("b.txt", "y")
        monkeypatch.setattr(batch_scan, "MAX_ZIP_ENTRIES", 1)
        with pytest.raises(ConfigError, match="条目过多"):
            batch_scan.safe_extract_zip(zip_path, tmp_path / "extract")

    def test_scan_zip(self, tmp_path, image_dir):
        zip_path = tmp_path / "imgs.zip"
        with zipfile.ZipFile(zip_path, "w") as package:
            package.write(image_dir / "a.jpg", "a.jpg")
        cfg = BatchConfig(zip_path, tmp_path / "out", ["person"])
        pairs = batch_scan.scan_inputs(cfg)
        assert [rel for rel, _ in pairs] == ["a.jpg"]
        assert cfg.extract_dir.exists()


# ---------- batch_store ----------


class TestJobStore:
    def _job(self, **kwargs):
        job = {
            "name": "demo",
            "prompts_json": json.dumps(["person"]),
            "confidence_threshold": 0.5,
            "device": "cpu",
            "max_retries": 0,
            "save_overlay": True,
            "recursive": True,
            "source_type": "dir",
            "source_path": "D:/images",
            "output_dir": "D:/out",
            "config_json": "{}",
        }
        job.update(kwargs)
        return job

    def test_create_and_get_job(self, store):
        job_id = store.create_job(self._job(), [("a.jpg", "D:/images/a.jpg")])
        job = store.get_job(job_id)
        assert job["status"] == "QUEUED"
        assert job["total_items"] == 1
        assert store.get_job("missing") is None

    def test_idempotency(self, store):
        store.create_job(self._job(idempotency_key="k1"), [("a.jpg", "p")])
        found = store.find_by_idempotency("k1")
        assert found["idempotency_key"] == "k1"
        assert store.find_by_idempotency(None) is None
        assert store.find_by_idempotency("nope") is None

    def test_update_job_filters_unknown_columns(self, store):
        job_id = store.create_job(self._job(), [("a.jpg", "p")])
        store.update_job(job_id, status="RUNNING", unknown="x")
        assert store.get_job(job_id)["status"] == "RUNNING"
        store.update_job(job_id, unknown="only")
        assert store.get_job(job_id)["status"] == "RUNNING"

    def test_list_jobs(self, store):
        store.create_job(self._job(), [("a.jpg", "p")])
        job_id = store.create_job(self._job(name="second"), [("b.jpg", "q")])
        store.update_job(job_id, status="FAILED")
        assert len(store.list_jobs()) == 2
        assert [j["name"] for j in store.list_jobs(status="FAILED")] == ["second"]

    def test_claim_next_job(self, store):
        first = store.create_job(self._job(name="first"), [("a.jpg", "p")])
        store.create_job(self._job(name="second"), [("b.jpg", "q")])
        claimed = store.claim_next_job()
        assert claimed == first
        assert store.get_job(first)["status"] == "RUNNING"
        store.update_job(first, status="RUNNING")
        assert store.claim_next_job() is not None
        assert store.claim_next_job() is None

    def test_recover_running(self, store):
        job_id = store.create_job(self._job(), [("a.jpg", "p")])
        store.update_job(job_id, status="RUNNING")
        item = store.get_items(job_id)[0]
        store.update_item(item["id"], status="RUNNING")
        assert store.recover_running() == 1
        assert store.get_job(job_id)["status"] == "QUEUED"
        assert store.get_items(job_id)[0]["status"] == "PENDING"

    def test_get_items_and_counts(self, store):
        job_id = store.create_job(self._job(), [("a.jpg", "p"), ("b.jpg", "q")])
        items = store.get_items(job_id)
        assert len(items) == 2
        store.update_item(items[0]["id"], status="SUCCEEDED")
        store.update_item(items[1]["id"], status="FAILED")
        assert store.counts(job_id) == {"SUCCEEDED": 1, "FAILED": 1}
        assert len(store.get_items(job_id, status="FAILED")) == 1
        assert len(store.get_items(job_id, status=("FAILED", "SUCCEEDED"))) == 2

    def test_update_item_filters_unknown_columns(self, store):
        job_id = store.create_job(self._job(), [("a.jpg", "p")])
        item_id = store.get_items(job_id)[0]["id"]
        store.update_item(item_id, num_instances=3, unknown="x")
        assert store.get_items(job_id)[0]["num_instances"] == 3
        store.update_item(item_id, unknown="only")

    def test_reset_failed_items(self, store):
        job_id = store.create_job(self._job(), [("a.jpg", "p")])
        item_id = store.get_items(job_id)[0]["id"]
        store.update_item(item_id, status="FAILED", error_code="E", error_message="bad")
        assert store.reset_failed_items(job_id) == 1
        item = store.get_items(job_id)[0]
        assert item["status"] == "PENDING"
        assert item["error_code"] is None

    def test_events(self, store):
        job_id = store.create_job(self._job(), [("a.jpg", "p")])
        store.add_event(job_id, "job.created", "hello")
        store.add_event(job_id, "job.error", "bad", level="WARN")
        events = store.get_events(job_id)
        assert len(events) == 2
        assert events[0]["level"] == "WARN"

    def test_utc_now_and_new_id(self):
        assert batch_store.utc_now().endswith("Z")
        assert batch_store.new_id() != batch_store.new_id()


# ---------- batch_segmenter ----------


class TestSegmenter:
    def test_segment_image_with_fake_processor(self, config, image_dir):
        segmenter = batch_segmenter.BatchSegmenter(config)
        segmenter.processor = FakeProcessor()
        image_rgb, results = segmenter.segment_image(image_dir / "a.jpg", ["person"])
        assert image_rgb.shape[2] == 3
        assert results[0]["prompt"] == "person"
        assert results[0]["boxes"].shape == (1, 4)

    def test_segment_image_unreadable(self, config, tmp_path):
        segmenter = batch_segmenter.BatchSegmenter(config)
        segmenter.processor = FakeProcessor()
        bad = tmp_path / "bad.jpg"
        bad.write_text("not an image", encoding="utf-8")
        with pytest.raises(SegmentError, match="无法读取"):
            segmenter.segment_image(bad)

    def test_model_load_failure_is_fatal(self, config, monkeypatch):
        def boom(**kwargs):
            raise RuntimeError("权重下载失败")

        monkeypatch.setattr(batch_segmenter, "build_sam3_image_model", boom)
        segmenter = batch_segmenter.BatchSegmenter(config)
        with pytest.raises(SegmentError) as excinfo:
            segmenter._ensure_ready()
        assert excinfo.value.fatal is True

    def test_autocast_cpu(self, config):
        segmenter = batch_segmenter.BatchSegmenter(config)
        with segmenter._autocast():
            assert True

    def test_save_results(self, config, image_dir):
        segmenter = batch_segmenter.BatchSegmenter(config)
        image_rgb = np.zeros((6, 8, 3), dtype=np.uint8)
        mask = np.zeros((6, 8), dtype=bool)
        mask[1:4, 2:5] = True
        results = [
            {
                "prompt": "person car",
                "masks": [mask],
                "boxes": np.array([[2, 1, 5, 4]], dtype=float),
                "scores": np.array([0.8]),
            }
        ]
        saved = segmenter.save_results("sub/a.jpg", image_rgb, results)
        assert saved["num_instances"] == 1
        assert Path(saved["mask_path"]).exists()
        assert Path(saved["overlay_path"]).exists()
        assert Path(saved["output_dir"]).name == "a"

    def test_save_results_without_overlay(self, tmp_path, image_dir):
        cfg = BatchConfig(
            image_dir, tmp_path / "out", ["person"], device="cpu", save_overlay=False
        )
        segmenter = batch_segmenter.BatchSegmenter(cfg)
        saved = segmenter.save_results(
            "a.jpg",
            np.zeros((6, 8, 3), dtype=np.uint8),
            [
                {
                    "prompt": "person",
                    "masks": [],
                    "boxes": np.empty((0, 4)),
                    "scores": np.empty((0,)),
                }
            ],
        )
        assert saved["num_instances"] == 0
        assert saved["overlay_path"] is None


# ---------- batch_service ----------


class TestBatchService:
    def test_runtime_config(self, service):
        job_id, _ = service.create_job()
        cfg = batch_service.runtime_config(service.store.get_job(job_id))
        assert cfg.prompts == ["person", "car"]
        assert cfg.max_retries == 0
        assert cfg.save_overlay is True

    def test_create_job_and_progress(self, service):
        job_id, created = service.create_job(name="demo")
        assert created is True
        payload = service.progress(job_id)
        assert payload["job"]["total_items"] == 2
        assert payload["percent"] == 0.0

    def test_create_job_idempotent(self, service):
        first, _ = service.create_job(idempotency_key="k")
        second, created = service.create_job(idempotency_key="k")
        assert first == second
        assert created is False

    def test_create_without_config(self, store):
        with pytest.raises(RuntimeError, match="BatchConfig"):
            BatchJobService(store=store).create_job()

    def test_run_job_success(self, service, monkeypatch):
        job_id, _ = service.create_job()
        monkeypatch.setattr(service, "_segmenter_for", lambda job, cfg: FakeSegmenter())
        job = service.run_job(job_id)
        assert job["status"] == "SUCCEEDED"
        assert job["succeeded_items"] == 2
        assert service.progress(job_id)["percent"] == 100.0

    def test_run_job_with_progress_callback(self, service, monkeypatch):
        job_id, _ = service.create_job()
        monkeypatch.setattr(service, "_segmenter_for", lambda job, cfg: FakeSegmenter())
        seen = []
        service.run_job(job_id, on_progress=lambda *args: seen.append(args))
        assert len(seen) == 2

    def test_run_job_item_failure(self, service, monkeypatch):
        job_id, _ = service.create_job()
        monkeypatch.setattr(
            service, "_segmenter_for", lambda job, cfg: FakeSegmenter(fail_times=99)
        )
        job = service.run_job(job_id)
        assert job["status"] == "FAILED"
        assert job["failed_items"] == 2
        events = [e["event_type"] for e in service.store.get_events(job_id)]
        assert "item.failed" in events

    def test_run_job_retry_then_success(self, tmp_path, image_dir, store, monkeypatch):
        cfg = BatchConfig(
            image_dir, tmp_path / "out", ["person"], device="cpu", max_retries=1
        )
        service = BatchJobService(cfg, store=store)
        job_id, _ = service.create_job()
        monkeypatch.setattr(batch_service.time, "sleep", lambda seconds: None)
        monkeypatch.setattr(
            service, "_segmenter_for", lambda job, cfg: FakeSegmenter(fail_times=1)
        )
        job = service.run_job(job_id)
        assert job["status"] == "SUCCEEDED"

    def test_run_job_fatal_aborts_remaining(self, service, monkeypatch):
        job_id, _ = service.create_job()
        monkeypatch.setattr(
            service,
            "_segmenter_for",
            lambda job, cfg: FakeSegmenter(fail_times=99, fatal=True),
        )
        job = service.run_job(job_id)
        assert job["status"] == "FAILED"
        assert job["error_code"] == "MODEL_LOAD_FAILED"
        counts = service.store.counts(job_id)
        assert counts.get("SKIPPED") == 1
        assert counts.get("FAILED") == 1

    def test_run_job_cancelled(self, service):
        job_id, _ = service.create_job()
        service.cancel_job(job_id)
        with pytest.raises(batch_service.JobConflict):
            service.run_job(job_id)

    def test_cancel_and_conflict(self, service):
        job_id, _ = service.create_job()
        assert service.cancel_job(job_id) is True
        assert service.store.get_job(job_id)["status"] == "CANCELLED"
        with pytest.raises(batch_service.JobConflict, match="终态"):
            service.cancel_job(job_id)

    def test_cancel_skips_pending_items(self, service, monkeypatch):
        job_id, _ = service.create_job()

        class CancellingSegmenter(FakeSegmenter):
            def segment_image(self, image_path, prompts=None):
                service.cancel_job(job_id)
                return super().segment_image(image_path, prompts)

        monkeypatch.setattr(
            service, "_segmenter_for", lambda job, cfg: CancellingSegmenter()
        )
        job = service.run_job(job_id)
        assert job["status"] == "CANCELLED"

    def test_retry_job(self, service, monkeypatch):
        job_id, _ = service.create_job()
        items = service.store.get_items(job_id)
        service.store.update_item(items[0]["id"], status="FAILED")
        service.store.update_job(job_id, status="PARTIAL")
        assert service.retry_job(job_id) == 1
        assert service.store.get_job(job_id)["status"] == "QUEUED"

    def test_retry_conflicts(self, service):
        job_id, _ = service.create_job()
        with pytest.raises(batch_service.JobConflict, match="不需要重试"):
            service.retry_job(job_id)
        items = service.store.get_items(job_id)
        service.store.update_item(items[0]["id"], status="FAILED")
        service.store.update_job(job_id, status="FAILED")
        service.store.update_item(items[0]["id"], status="SUCCEEDED")
        with pytest.raises(batch_service.JobConflict, match="没有失败明细"):
            service.retry_job(job_id)

    def test_run_queue(self, service, monkeypatch):
        first, _ = service.create_job(name="one")
        second, _ = service.create_job(name="two")
        monkeypatch.setattr(service, "_segmenter_for", lambda job, cfg: FakeSegmenter())
        results = service.run_queue()
        assert [job_id for job_id, _ in results] == [first, second]
        assert all(status == "SUCCEEDED" for _, status in results)

    def test_run_queue_empty(self, service):
        assert service.run_queue() == []

    def test_finalize_status_matrix(self, service):
        job_id, _ = service.create_job()
        items = service.store.get_items(job_id)
        service.store.update_item(items[0]["id"], status="SUCCEEDED")
        service.store.update_item(items[1]["id"], status="FAILED")
        assert service._finalize(job_id) == "PARTIAL"

        service.store.update_item(items[0]["id"], status="FAILED")
        assert service._finalize(job_id) == "FAILED"

        service.store.update_item(items[0]["id"], status="CANCELLED")
        assert service._finalize(job_id) == "CANCELLED"

    def test_job_not_found(self, service):
        with pytest.raises(batch_service.JobNotFound):
            service.progress("missing")
        with pytest.raises(batch_service.JobNotFound):
            service.cancel_job("missing")


# ---------- batch_cli ----------


class TestCli:
    def _run(self, argv):
        return CLI.main(argv)

    def test_build_parser(self):
        parser = CLI.build_parser()
        help_text = parser.format_help()
        assert "run" in help_text and "status" in help_text

    def test_progress_print(self, capsys):
        CLI._progress("job", 1, 2, "a.jpg", True)
        CLI._progress("job", 2, 2, "b.jpg", False)
        out = capsys.readouterr().out
        assert "50.0%" in out and "FAIL" in out

    def test_run_status_list_cancel_flow(self, tmp_path, image_dir, capsys):
        out_dir = tmp_path / "out"
        db = out_dir / "batch_jobs.db"
        code = self._run(
            [
                "run",
                "--input",
                str(image_dir),
                "--output",
                str(out_dir),
                "--prompt",
                "person",
                "--no-worker",
            ]
        )
        assert code == CLI.EXIT_OK
        job_id = JobStore(db).list_jobs()[0]["id"]

        assert self._run(["status", "--job-id", job_id, "--db", str(db)]) == 0
        assert (
            self._run(["status", "--job-id", job_id, "--db", str(db), "--json"]) == 0
        )
        assert (
            self._run(
                ["status", "--job-id", job_id, "--db", str(db), "--items", "FAILED"]
            )
            == 0
        )
        assert self._run(["list", "--db", str(db)]) == 0
        assert self._run(["cancel", "--job-id", job_id, "--db", str(db)]) == 0
        assert self._run(["cancel", "--job-id", job_id, "--db", str(db)]) == CLI.EXIT_CONFLICT
        assert (
            self._run(["retry", "--job-id", job_id, "--db", str(db), "--no-worker"])
            == CLI.EXIT_CONFLICT
        )
        assert self._run(["status", "--job-id", "missing", "--db", str(db)]) == CLI.EXIT_CONFLICT
        assert self._run(["work", "--db", str(db)]) == CLI.EXIT_OK

    def test_run_idempotency(self, tmp_path, image_dir):
        out_dir = tmp_path / "out"
        argv = [
            "run",
            "--input",
            str(image_dir),
            "--output",
            str(out_dir),
            "--prompt",
            "person",
            "--no-worker",
            "--idempotency-key",
            "k1",
        ]
        assert self._run(argv) == CLI.EXIT_OK
        assert self._run(argv) == CLI.EXIT_OK
        assert len(JobStore(out_dir / "batch_jobs.db").list_jobs()) == 1

    def test_run_config_error(self, tmp_path):
        code = self._run(
            [
                "run",
                "--input",
                str(tmp_path / "nope"),
                "--output",
                str(tmp_path / "out"),
                "--prompt",
                "person",
            ]
        )
        assert code == CLI.EXIT_USAGE

    def test_list_empty(self, tmp_path):
        db = tmp_path / "empty.db"
        assert self._run(["list", "--db", str(db)]) == CLI.EXIT_OK

    def test_retry_without_worker(self, tmp_path, image_dir):
        out_dir = tmp_path / "out"
        db = out_dir / "batch_jobs.db"
        self._run(
            [
                "run",
                "--input",
                str(image_dir),
                "--output",
                str(out_dir),
                "--prompt",
                "person",
                "--no-worker",
            ]
        )
        store = JobStore(db)
        job_id = store.list_jobs()[0]["id"]
        item = store.get_items(job_id)[0]
        store.update_item(item["id"], status="FAILED")
        store.update_job(job_id, status="PARTIAL")

        assert (
            self._run(["retry", "--job-id", job_id, "--db", str(db), "--no-worker"]) == 0
        )
        assert store.get_job(job_id)["status"] == "QUEUED"
