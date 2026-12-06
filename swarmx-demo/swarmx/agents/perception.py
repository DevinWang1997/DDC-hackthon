"""S100 感知 agent：mock 模式返回固定结果；真实模式走 BPU 推理（yolo11n_detect）。

真实模式依赖：
- 模型：/opt/hobot/model/s100/basic/yolo11n_detect_nashe_640x640_nv12.hbm（板端已确认存在）
- 类名表：/root/rdk_model_zoo/datasets/coco/coco_classes.names
- runtime：hbm_runtime（板端 /usr/local/lib/python3.10/dist-packages）

图片来源（真实模式）：args["image"] 优先，其次 config["image_path"]。
"""
from __future__ import annotations

import logging
import time
from typing import Any

from ..agent import Agent
from ..protocol import StepResult

log = logging.getLogger("swarmx.perception")


class PerceptionAgent(Agent):
    name = "perception"
    role = "S100 视觉感知：目标检测与交接复核"
    capabilities = ("detect_object", "verify_handover")

    def available(self) -> bool:
        if self.mock:
            return True
        import os

        path = self.config.get(
            "model", "/opt/hobot/model/s100/basic/yolo11n_detect_nashe_640x640_nv12.hbm"
        )
        return os.path.exists(path)

    def _connect(self) -> None:
        from ..perception_runtime import YoloBpuDetector

        self._det = YoloBpuDetector(
            model_path=self.config.get(
                "model", "/opt/hobot/model/s100/basic/yolo11n_detect_nashe_640x640_nv12.hbm"
            ),
            classes_path=self.config.get(
                "classes", "/root/rdk_model_zoo/datasets/coco/coco_classes.names"
            ),
            conf_thres=float(self.config.get("conf_thres", 0.35)),
            nms_iou=float(self.config.get("nms_iou", 0.45)),
        )
        self._connected = True

    # ---- 图片来源 -------------------------------------------------
    def _load_image(self, image: Any = None):
        import cv2

        path = image or self.config.get("image_path")
        if not path:
            raise FileNotFoundError(
                "真实感知需要图片：dispatch args 传 image=<路径>，或 config.perception.image_path"
            )
        img = cv2.imread(path)
        if img is None:
            raise FileNotFoundError(f"图片读取失败: {path}")
        return img

    def _detect(self, image: Any = None, label: str = "") -> StepResult:
        dets = self._det.detect_bgr(self._load_image(image))
        if label and label in (self._det.class_names or []):
            hits = [d for d in dets if d.label == label]
        else:
            hits = dets[:1]  # 泛指（如 "box"）或空 label：取最高分
        if not hits:
            return StepResult.failure(f"未检测到目标（label={label or '任意'}）", all=[str(d) for d in dets[:5]])
        top = hits[0]
        x1, y1, x2, y2 = top.bbox
        return StepResult.success(
            f"检测到 {len(hits)} 个目标，最高分 {top.label} {top.score:.2f}",
            label=top.label,
            count=len(hits),
            confidence=round(top.score, 3),
            bbox=[round(x1), round(y1), round(x2), round(y2)],
            pose={"x": round((x1 + x2) / 2), "y": round((y1 + y2) / 2)},
        )

    def _do(self, action: str, **args: Any) -> StepResult:
        if self.mock:
            return self._mock(action, **args)
        return self._real(action, **args)

    # ---- mock -----------------------------------------------------
    def _mock(self, action: str, **args: Any) -> StepResult:
        time.sleep(0.6)
        if action == "detect_object":
            label = args.get("label", "object")
            return StepResult.success(
                f"检测到 1 个 {label}",
                label=label,
                count=1,
                bbox=[320, 240, 180, 120],
                pose={"x": 1.8, "y": 0.2, "z": 0.75},
                confidence=0.91,
            )
        if action == "verify_handover":
            point = args.get("point", "unknown")
            return StepResult.success(f"{point} 交接区双方到位", point=point, clear=True)
        return StepResult.success(f"{action} 完成")

    # ---- 真实推理 -------------------------------------------------
    def _real(self, action: str, **args: Any) -> StepResult:
        if action == "detect_object":
            return self._detect(args.get("image"), label=args.get("label", ""))
        if action == "verify_handover":
            # 交接复核：确认画面里有人形目标（G1 / vbot 均为 humanoid 外形）
            res = self._detect(args.get("image"), label="person")
            if res.ok and res.data.get("count", 0) >= 1:
                res.detail = f"{args.get('point', '')} 交接区发现人形目标，复核通过"
            elif res.ok is False:
                res.detail = f"复核失败：{res.detail}"
            return res
        return StepResult.failure(f"感知未实现真实动作: {action}")