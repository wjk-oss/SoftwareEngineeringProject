# AI 辅助生成（DeepSeek CodeBuddy）— 复杂业务模块
"""检测器：默认 MockDetector（无网络可跑），可选 HttpDetector。

统一输出：[{"box": [x0, y0, x1, y1], "score": 0.9, "label": "person"}]
MockDetector 输出归一化坐标 [0, 1]，方便在没有真实图像尺寸时演示越界规则。
"""
from __future__ import annotations

import hashlib
import logging

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)


class MockDetector:
    """根据图片字节的哈希稳定地生成 0~3 个行人框，同一输入结果稳定。"""

    def detect(self, frame_bytes: bytes) -> list[dict]:
        digest = hashlib.sha256(frame_bytes).digest()
        count = digest[0] % 4  # 0 ~ 3
        detections: list[dict] = []
        for index in range(count):
            x = 0.05 + (digest[1 + index * 2] % 60) / 100.0
            y = 0.05 + (digest[2 + index * 2] % 60) / 100.0
            width = 0.05 + (digest[10 + index] % 10) / 100.0
            height = 0.10 + (digest[13 + index] % 15) / 100.0
            x1 = min(x + width, 0.99)
            y1 = min(y + height, 0.99)
            score = 0.80 + (digest[16 + index] % 16) / 100.0  # 0.80 ~ 0.95
            detections.append(
                {
                    "box": [round(x, 4), round(y, 4), round(x1, 4), round(y1, 4)],
                    "score": round(score, 2),
                    "label": "person",
                }
            )
        return detections


class HttpDetector:
    """调用外部检测服务：POST {base_url}/api/detect。

    超时、网络错误、返回格式异常都只记录日志并返回 []，不影响主流程。
    """

    def __init__(
        self,
        base_url: str,
        timeout: float = 5.0,
        threshold: float = 0.3,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.threshold = threshold

    def detect(self, frame_bytes: bytes) -> list[dict]:
        url = self.base_url + "/api/detect"
        try:
            with httpx.Client(timeout=self.timeout) as client:
                response = client.post(
                    url,
                    files={"image": ("frame.jpg", frame_bytes, "image/jpeg")},
                    data={"prompt": "person", "threshold": str(self.threshold)},
                )
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("HTTP 检测失败（%s），本次返回空结果", exc)
            return []

        if not isinstance(payload, dict):
            logger.warning(
                "HTTP 检测返回的 JSON 不是对象（实际为 %s），本次返回空结果",
                type(payload).__name__,
            )
            return []

        objects = payload.get("objects", [])
        if not isinstance(objects, list):
            logger.warning("HTTP 检测返回的 objects 不是数组，本次返回空结果")
            return []

        detections: list[dict] = []
        for item in objects:
            if not isinstance(item, dict):
                continue
            box = item.get("box")
            if not isinstance(box, (list, tuple)) or len(box) != 4:
                continue
            try:
                parsed_box = [float(value) for value in box]
                score = float(item.get("score", 0.0))
            except (TypeError, ValueError):
                continue
            detections.append(
                {"box": parsed_box, "score": score, "label": "person"}
            )
        return detections


def build_detector(settings: Settings) -> MockDetector | HttpDetector:
    """按配置选择检测器；默认 mock，设置 DETECTOR_MODE=http 时走 HTTP。"""
    if settings.detector_mode == "http":
        return HttpDetector(
            settings.detect_base_url,
            timeout=settings.detect_timeout,
        )
    return MockDetector()
