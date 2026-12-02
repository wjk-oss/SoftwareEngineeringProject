"""批量分割的配置对象与参数校验。

本文件只负责“一次批量任务有哪些参数、参数是否合法、路径是否允许访问”，
不做扫描、不加载模型，便于被 CLI / 服务 / 测试复用。
"""

from __future__ import annotations

import os
from pathlib import Path

DEFAULT_DB_NAME = "batch_jobs.db"
DEFAULT_EXTRACT_DIR = "_input"


class ConfigError(ValueError):
    """参数不合法、路径越界或输入不存在时抛出。"""


class BatchConfig:
    """一次批量分割任务的静态配置。

    input_path : 输入图片目录，或一个 .zip 包
    output_dir : 结果根目录，掩膜、叠加图和任务数据库都放在这里
    prompts    : 文本提示词列表，例如 ["person", "car"]
    """

    def __init__(
        self,
        input_path,
        output_dir,
        prompts,
        threshold=0.5,
        device="cuda",
        max_retries=2,
        recursive=True,
        save_overlay=True,
        db_path=None,
        allowed_roots=None,
    ):
        self.input_path = Path(input_path).expanduser().resolve()
        self.output_dir = Path(output_dir).expanduser().resolve()
        self.prompts = list(prompts)
        self.threshold = float(threshold)
        self.device = str(device)
        self.max_retries = int(max_retries)
        self.recursive = bool(recursive)
        self.save_overlay = bool(save_overlay)
        self.db_path = (
            Path(db_path).expanduser().resolve()
            if db_path
            else self.output_dir / DEFAULT_DB_NAME
        )
        self._extra_roots = [Path(p).expanduser().resolve() for p in (allowed_roots or [])]
        self.validate()

    # ---------- 校验 ----------

    def validate(self):
        self.prompts = self._clean_prompts(self.prompts)
        if not self.prompts:
            raise ConfigError("至少需要一个非空文本提示词（--prompt）")
        if not 0.0 <= self.threshold <= 1.0:
            raise ConfigError(f"置信度阈值必须在 0~1 之间，当前为 {self.threshold}")
        if self.max_retries < 0:
            raise ConfigError("最大重试次数不能为负数")
        if self.device not in ("cuda", "cpu"):
            raise ConfigError(f"device 只能是 cuda 或 cpu，当前为 {self.device}")

        if not self.input_path.exists():
            raise ConfigError(f"输入路径不存在：{self.input_path}")
        if self.source_type == "unsupported":
            raise ConfigError(f"输入必须是图片目录或 .zip 包：{self.input_path}")

        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # 输出目录不能落在输入目录内部，否则扫描会把结果图当成输入反复处理
        if self.source_type == "dir" and self._is_inside(self.output_dir, self.input_path):
            raise ConfigError("输出目录不能位于输入目录内部，请换一个结果目录")
        if self.source_type == "dir" and self._is_inside(self.db_path, self.input_path):
            raise ConfigError("数据库文件不能位于输入目录内部")
        return self

    @staticmethod
    def _clean_prompts(prompts):
        cleaned = []
        for item in prompts:
            text = str(item).strip()
            if text and text not in cleaned:
                cleaned.append(text)
        return cleaned

    @staticmethod
    def _is_inside(path, parent):
        try:
            return path == parent or parent in path.parents
        except OSError:
            return False

    # ---------- 路径属性 ----------

    @property
    def source_type(self):
        if self.input_path.is_dir():
            return "dir"
        if self.input_path.is_file() and self.input_path.suffix.lower() == ".zip":
            return "zip"
        return "unsupported"

    @property
    def extract_dir(self):
        """zip 输入的解压目标目录，固定放在输出目录下，便于整任务清理。"""
        return self.output_dir / DEFAULT_EXTRACT_DIR / self.input_path.stem

    def allowed_roots(self):
        roots = [self.output_dir, self.db_path.parent, self.extract_dir]
        roots.append(self.input_path if self.source_type == "dir" else self.input_path.parent)
        roots.extend(self._extra_roots)
        return roots

    def ensure_allowed(self, path):
        """确认待处理文件位于白名单根目录内，防止路径穿越。"""
        target = Path(path).resolve()
        for root in self.allowed_roots():
            if target == root or root in target.parents:
                return target
        raise ConfigError(f"文件不在允许访问的目录内：{path}")

    # ---------- 序列化 ----------

    def as_dict(self):
        return {
            "prompts": list(self.prompts),
            "confidence_threshold": self.threshold,
            "device": self.device,
            "max_retries": self.max_retries,
            "recursive": self.recursive,
            "save_overlay": self.save_overlay,
        }


def sanitize_prompt(prompt, used):
    """把提示词转成安全的文件名片段，重名时追加序号。"""
    base = os.path.basename(str(prompt)).replace(" ", "_")
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in base).strip("_")
    safe = safe or "prompt"
    name = safe
    index = 2
    while name in used:
        name = f"{safe}_{index}"
        index += 1
    used.add(name)
    return name
