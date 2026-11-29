# AI 辅助生成（DeepSeek CodeBuddy）— 简单 CRUD
"""命令行演示入口：不需要摄像头/GPU/网络，直接跑一遍模拟流程。

用法：
    python run_demo.py
"""
from __future__ import annotations

import json

from app.demo.simulate import simulate


def main() -> None:
    result = simulate()
    print(f"创建摄像头 camera_id={result['camera_id']}")
    for frame in result["frames"]:
        print(
            f"  帧 {frame['frame']} @ {frame['time']} "
            f"boxes={frame['boxes']} tracks={frame['tracks']} events={frame['events']}"
        )
    print("产生的事件：")
    print(json.dumps(result["events"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
