# AI 辅助生成（DeepSeek CodeBuddy）— 简单 CRUD
"""人脸匹配占位实现。

本 Demo 不做真实人脸识别（没有 GPU / 模型即可运行）。
真实项目可在这里接入 ArcFace/FaceNet，把特征写入 person.face_feature。
"""
from __future__ import annotations

from collections.abc import Iterable


class FaceMatcher:
    """人脸特征提取与比对占位类。"""

    def __init__(self, threshold: float = 0.6) -> None:
        self.threshold = threshold

    def extract_feature(self, image_bytes: bytes) -> bytes | None:
        """占位：真实实现应返回人脸特征向量，这里返回 None。"""
        return None

    def match(
        self,
        face_feature: bytes | None,
        candidates: Iterable[tuple[int, bytes | None]],
    ) -> tuple[int, float] | None:
        """占位：真实实现应计算余弦相似度并返回 (person_id, score)。"""
        return None
