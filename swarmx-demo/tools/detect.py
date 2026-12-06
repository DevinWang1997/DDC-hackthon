#!/usr/bin/env python3
"""单张图片的真实检测 CLI：加载 BPU 模型 -> 推理 -> 打印 + 可选画框保存。

用法（板端）：
    python3 tools/detect.py /app/res/assets/bus.jpg
    python3 tools/detect.py /app/res/assets/bus.jpg --save /tmp/bus_det.jpg --conf 0.5
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from swarmx.perception_runtime import YoloBpuDetector  # noqa: E402

COLORS = [(60, 76, 231), (76, 180, 60), (40, 40, 220), (200, 120, 40), (140, 40, 180)]


def draw(img, dets):
    for i, d in enumerate(dets):
        x1, y1, x2, y2 = map(int, d.bbox)
        color = COLORS[i % len(COLORS)]
        cv2.rectangle(img, (x1, y1), (x2, y2), color, 2)
        tag = f"{d.label or d.cls_id} {d.score:.2f}"
        (tw, th), _ = cv2.getTextSize(tag, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 1)
        cv2.rectangle(img, (x1, y1 - th - 6), (x1 + tw + 4, y1), color, -1)
        cv2.putText(img, tag, (x1 + 2, y1 - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1)
    return img


def main() -> int:
    ap = argparse.ArgumentParser(description="SwarmX 真实感知 CLI")
    ap.add_argument("image")
    ap.add_argument("--model", default="/opt/hobot/model/s100/basic/yolo11n_detect_nashe_640x640_nv12.hbm")
    ap.add_argument("--classes", default="/root/rdk_model_zoo/datasets/coco/coco_classes.names")
    ap.add_argument("--conf", type=float, default=0.35)
    ap.add_argument("--save", default="")
    args = ap.parse_args()

    img = cv2.imread(args.image)
    if img is None:
        print(f"图片读取失败: {args.image}")
        return 1

    det = YoloBpuDetector(model_path=args.model, classes_path=args.classes, conf_thres=args.conf)

    t0 = time.time()
    dets = det.detect_bgr(img)
    dt = (time.time() - t0) * 1000

    print(f"{args.image}  {img.shape[1]}x{img.shape[0]}  推理+解码 {dt:.0f}ms  检出 {len(dets)}")
    for d in dets[:15]:
        print(f"  {d}")
    if not dets:
        print("  （无检出；试试调低 --conf）")

    if args.save:
        cv2.imwrite(args.save, draw(img, dets))
        print(f"可视化已保存: {args.save}")
    return 0 if dets else 2


if __name__ == "__main__":
    raise SystemExit(main())