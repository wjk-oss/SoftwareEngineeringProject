"""单图分割适配器：把 Sam3Processor 的单图链路包装成批量可调用的形式。

模型只在第一次真正分割时加载，因此查询任务状态、取消任务不会占用显存；
每张图片只做一次图像编码，同一张图的多个提示词共用这份特征。
"""

from __future__ import annotations

import importlib.util
import time
from contextlib import nullcontext
from pathlib import Path

import numpy as np
import torch
from PIL import Image

from batch_config import sanitize_prompt
from sam3.model.sam3_image_processor import Sam3Processor
from sam3.model_builder import build_sam3_image_model


def _load_draw_overlay():
    """取原单图脚本里的绘制函数；脚本被重命名为 *-trae.py 时按文件加载。"""
    target = Path(__file__).resolve().with_name("run_sam3_visualize.py")
    if not target.exists():
        target = Path(__file__).resolve().with_name("run_sam3_visualize-trae.py")
    spec = importlib.util.spec_from_file_location("run_sam3_visualize", target)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.draw_overlay


draw_overlay = _load_draw_overlay()


class SegmentError(RuntimeError):
    """单图分割失败；模型加载失败时 fatal=True，整任务应立即停止。"""

    def __init__(self, message, fatal=False):
        super().__init__(message)
        self.fatal = fatal


class BatchSegmenter:
    """复用同一个模型实例逐图分割，结果写到输出目录。"""

    def __init__(self, config, load_weights=True, checkpoint=None):
        self.config = config
        self.load_weights = load_weights
        self.checkpoint = checkpoint
        self.model = None
        self.processor = None

    # ---------- 模型 ----------

    def _ensure_ready(self):
        if self.processor is not None:
            return
        try:
            t0 = time.time()
            self.model = build_sam3_image_model(
                device=self.config.device,
                load_from_HF=self.load_weights,
                checkpoint_path=self.checkpoint,
                enable_segmentation=True,
            )
            self.processor = Sam3Processor(
                self.model,
                device=self.config.device,
                confidence_threshold=self.config.threshold,
            )
            print(f"[batch] 模型就绪，耗时 {time.time() - t0:.1f}s", flush=True)
        except Exception as exc:  # 权重下载失败、显存不足等都归到同一类错误
            raise SegmentError(f"模型加载失败：{exc}", fatal=True) from exc

    def _autocast(self):
        # SAM3 的 ViT 内部按 bfloat16 做矩阵乘，CUDA 下整体跑 bf16 autocast
        if self.config.device == "cuda":
            torch.backends.cuda.matmul.allow_tf32 = True
            torch.backends.cudnn.allow_tf32 = True
            return torch.autocast(device_type="cuda", dtype=torch.bfloat16)
        return nullcontext()

    # ---------- 分割 ----------

    def segment_image(self, image_path, prompts=None):
        """对一张图片按多个提示词分割，返回 (原图数组, 每个提示词的结果列表)。"""
        prompts = prompts or self.config.prompts
        self._ensure_ready()
        try:
            image = Image.open(image_path).convert("RGB")
        except Exception as exc:
            raise SegmentError(f"图片无法读取：{exc}") from exc
        image_rgb = np.array(image)

        results = []
        with self._autocast():
            # 图像编码只做一次，多个提示词复用 backbone 特征
            state = self.processor.set_image(image)
            for prompt in prompts:
                out = self.processor.set_text_prompt(state=state, prompt=prompt)
                masks = [
                    m.squeeze().float().cpu().numpy().astype(bool) for m in out["masks"]
                ]
                boxes = out["boxes"].float().cpu().numpy().reshape(-1, 4)
                scores = out["scores"].float().cpu().numpy().reshape(-1)
                results.append(
                    {"prompt": prompt, "masks": masks, "boxes": boxes, "scores": scores}
                )
        return image_rgb, results

    # ---------- 落盘 ----------

    def save_results(self, rel_path, image_rgb, results):
        """把掩膜和叠加图写到 <输出目录>/<相对目录>/<图片名>/ 下。"""
        rel = Path(rel_path)
        out_dir = self.config.output_dir / rel.parent / rel.stem
        out_dir.mkdir(parents=True, exist_ok=True)
        used = set()
        mask_paths = []
        overlay_paths = []
        total = 0

        for result in results:
            masks = result["masks"]
            boxes = result["boxes"]
            scores = result["scores"]
            total += len(masks)
            name = sanitize_prompt(result["prompt"], used)

            # 掩膜用单通道 16 位 PNG 保存：0 为背景，1~N 为实例编号
            label_map = np.zeros(image_rgb.shape[:2], dtype=np.uint16)
            for index, mask in enumerate(masks):
                label_map[mask] = index + 1
            mask_path = out_dir / f"{name}__mask.png"
            # 走 Pillow 保存，避免 OpenCV 在含中文的路径上静默写文件失败
            Image.fromarray(label_map).save(mask_path)
            mask_paths.append(str(mask_path))

            if self.config.save_overlay:
                canvas = draw_overlay(image_rgb, masks, boxes, scores, result["prompt"])
                overlay_path = out_dir / f"{name}__overlay.jpg"
                Image.fromarray(canvas).save(overlay_path, quality=92)
                overlay_paths.append(str(overlay_path))

        return {
            "num_instances": total,
            "mask_path": mask_paths[0] if mask_paths else None,
            "overlay_path": overlay_paths[0] if overlay_paths else None,
            "output_dir": str(out_dir),
        }
