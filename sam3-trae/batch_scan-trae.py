"""输入扫描：把目录或 zip 包展开成待分割的图片清单。

输出统一为 [(相对路径, 绝对路径), ...]，相对路径用于在输出目录里保持原有的
目录层级；zip 会被安全解压到 <输出目录>/_input/<zip 名>/ 下再扫描。
"""

from __future__ import annotations

import zipfile
from pathlib import Path

from batch_config import ConfigError

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif", ".tiff"}
MAX_ZIP_ENTRIES = 20000


def is_image(path: Path):
    return path.is_file() and path.suffix.lower() in IMAGE_EXTS


def iter_dir_images(root: Path, recursive=True):
    """遍历目录，返回排序后的图片列表；跳过隐藏文件和输出目录。"""
    pattern = "**/*" if recursive else "*"
    files = []
    for path in sorted(root.glob(pattern)):
        if not path.is_file():
            continue
        if any(part.startswith(".") for part in path.relative_to(root).parts):
            continue
        if path.suffix.lower() in IMAGE_EXTS:
            files.append(path)
    return files


def safe_extract_zip(zip_path: Path, dest: Path):
    """解压 zip，拒绝绝对路径、.. 与符号链接，避免 zip-slip。"""
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as package:
        members = package.infolist()
        if len(members) > MAX_ZIP_ENTRIES:
            raise ConfigError(
                f"zip 内条目过多（{len(members)}），上限为 {MAX_ZIP_ENTRIES}"
            )
        for member in members:
            name = member.filename.replace("\\", "/")
            if name.startswith("/") or ".." in name.split("/"):
                raise ConfigError(f"zip 内含非法路径：{member.filename}")
            target = (dest / name).resolve()
            if dest.resolve() not in target.parents and target != dest.resolve():
                raise ConfigError(f"zip 条目越界：{member.filename}")
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with package.open(member) as src, open(target, "wb") as out:
                out.write(src.read())
    return dest


def scan_inputs(config):
    """按配置扫描输入，返回 [(相对路径, 绝对路径), ...]。"""
    if config.source_type == "dir":
        root = config.input_path
        images = iter_dir_images(root, config.recursive)
        pairs = [(img.relative_to(root).as_posix(), img) for img in images]
    elif config.source_type == "zip":
        root = safe_extract_zip(config.input_path, config.extract_dir)
        images = iter_dir_images(root, recursive=True)
        pairs = [(img.relative_to(root).as_posix(), img) for img in images]
    else:
        raise ConfigError(f"不支持的输入类型：{config.input_path}")

    if not pairs:
        raise ConfigError(
            f"输入中没有找到图片（支持 {'、'.join(sorted(IMAGE_EXTS))}）：{config.input_path}"
        )
    for _, path in pairs:
        config.ensure_allowed(path)
    return pairs
