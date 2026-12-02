# AI 辅助生成（DeepSeek CodeBuddy）— 测试代码
"""HttpDetector 解析与异常兜底测试（不访问网络）。"""
from __future__ import annotations

import httpx

from app.services import detector as detector_module
from app.services.detector import HttpDetector


class FakeResponse:
    def __init__(self, payload=None, error: Exception | None = None) -> None:
        self.payload = payload
        self.error = error

    def raise_for_status(self) -> None:
        if self.error is not None:
            raise self.error

    def json(self):
        return self.payload


def _install_fake_client(monkeypatch, response: FakeResponse | Exception) -> None:
    class FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args) -> bool:
            return False

        def post(self, *args, **kwargs):
            if isinstance(response, Exception):
                raise response
            return response

    monkeypatch.setattr(detector_module.httpx, "Client", FakeClient)


def test_http_detector_parses_valid_objects(monkeypatch) -> None:
    payload = {
        "objects": [
            {"box": [1, 2, 3, 4], "score": 0.9},
            "not-a-dict",
            {"box": [1, 2], "score": 0.5},
        ]
    }
    _install_fake_client(monkeypatch, FakeResponse(payload))

    detections = HttpDetector("http://127.0.0.1:3000").detect(b"frame")

    assert detections == [
        {"box": [1.0, 2.0, 3.0, 4.0], "score": 0.9, "label": "person"}
    ]


def test_http_detector_non_dict_payload_returns_empty(monkeypatch) -> None:
    _install_fake_client(monkeypatch, FakeResponse([1, 2, 3]))

    # 修复前这里会抛 AttributeError；现在应安静返回 []
    assert HttpDetector("http://127.0.0.1:3000").detect(b"frame") == []


def test_http_detector_timeout_returns_empty(monkeypatch) -> None:
    _install_fake_client(monkeypatch, httpx.TimeoutException("timeout"))

    assert HttpDetector("http://127.0.0.1:3000", timeout=0.01).detect(b"frame") == []
