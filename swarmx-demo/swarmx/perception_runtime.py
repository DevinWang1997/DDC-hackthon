"""BPU 真实推理引擎：yolo11n_detect_nashe 的加载、NV12 预处理与解码。

所有张量结构与量化参数均来自板端实测（2025-08，RDK S100, SDK 4.0.5-Beta）：
    输入  images_y  (1, 640, 640, 1)  U8   — Y 平面
    输入  images_uv (1, 320, 320, 2)  U8   — U/V 平面各自缩到 320x320 后拼成
    三个检测尺度（NHWC, anchor-free）:
      stride  8: DFL 节点 '499'    (1,80,80,64) int32 per-ch scale / cls 'output0' (1,80,80,80) f32
      stride 16: DFL 节点 '521'    (1,40,40,64) int32 per-ch scale / cls '513'      (1,40,40,80) f32
      stride 32: DFL 节点 '543'    (1,20,20,64) int32 per-ch scale / cls '535'      (1,20,20,80) f32
    DFL 64 通道 = 4 边 x 16 bin；量化 scale 从 m.output_quants 动态读取，不写死。

依赖：hbm_runtime（板端已装 /usr/local/lib/python3.10/dist-packages）、
     numpy、cv2。只在真实模式 import，mock 模式不受影响。
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

log = logging.getLogger("swarmx.perception_runtime")

DEFAULT_MODEL = "/opt/hobot/model/s100/basic/yolo11n_detect_nashe_640x640_nv12.hbm"
DEFAULT_CLASSES = "/root/rdk_model_zoo/datasets/coco/coco_classes.names"
INPUT_SIZE = 640
REG_MAX = 16
DFL_NODES = {8: "499", 16: "521", 32: "543"}   # stride -> DFL 输出节点名
CLS_NODES = {8: "output0", 16: "513", 32: "535"}  # stride -> cls 输出节点名


@dataclass
class Detection:
    bbox: Tuple[float, float, float, float]  # 原图坐标 x1,y1,x2,y2
    score: float
    cls_id: int
    label: str = ""

    def __repr__(self) -> str:  # pragma: no cover
        return f"Detection({self.label or self.cls_id} {self.score:.2f} {tuple(round(v,1) for v in self.bbox)})"


def _load_class_names(path: str) -> Optional[List[str]]:
    """从 model_zoo 的 coco 类名表读 80 类；读不到就返回 None（用数字标签）。"""
    try:
        with open(path, encoding="utf-8") as f:
            names = [ln.strip() for ln in f if ln.strip()]
        return names or None
    except OSError:
        return None


def letterbox_bgr(img: "np.ndarray", size: int = INPUT_SIZE) -> Tuple["np.ndarray", float, int, int]:
    """等比缩放 + 居中填充到 size x size，返回 (画布, 缩放比, 左 pad, 上 pad)。"""
    import cv2

    h, w = img.shape[:2]
    r = min(size / h, size / w)
    nh, nw = round(h * r), round(w * r)
    resized = cv2.resize(img, (nw, nh))
    canvas = np.full((size, size, 3), 114, np.uint8)
    top, left = (size - nh) // 2, (size - nw) // 2
    canvas[top:top + nh, left:left + nw] = resized
    return canvas, r, left, top


def bgr_to_nv12(canvas: "np.ndarray") -> Tuple["np.ndarray", "np.ndarray"]:
    """BGR -> 模型所需的 Y (1,640,640,1) + UV (1,320,320,2)。"""
    import cv2

    yuv = cv2.cvtColor(canvas, cv2.COLOR_BGR2YUV)
    y = yuv[:, :, 0]
    half = yuv.shape[0] // 2
    u = cv2.resize(yuv[:, :, 1], (half, half))
    v = cv2.resize(yuv[:, :, 2], (half, half))
    uv = cv2.merge([u, v])
    return (
        np.ascontiguousarray(y.reshape(1, yuv.shape[0], yuv.shape[1], 1)),
        np.ascontiguousarray(uv.reshape(1, half, half, 2)),
    )


class YoloBpuDetector:
    """yolo11n_detect 的板端推理器。一次加载，反复推理。"""

    def __init__(
        self,
        model_path: str = DEFAULT_MODEL,
        classes_path: str = DEFAULT_CLASSES,
        conf_thres: float = 0.35,
        nms_iou: float = 0.45,
        max_det: int = 100,
    ):
        self.model_path = model_path
        self.classes_path = classes_path
        self.conf_thres = conf_thres
        self.nms_iou = nms_iou
        self.max_det = max_det
        self._rt: Any = None
        self._dfl_scale: Dict[int, "np.ndarray"] = {}
        self.class_names = _load_class_names(classes_path)

    # ---- 生命周期 -------------------------------------------------
    def _load(self) -> None:
        if self._rt is not None:
            return
        if not os.path.exists(self.model_path):
            raise FileNotFoundError(f"模型不存在: {self.model_path}")
        from hbm_runtime import HB_HBMRuntime  # 板端 SDK，延迟导入

        rt = HB_HBMRuntime(self.model_path)
        model = list(rt.model_names)[0]
        quants = rt.output_quants[model]
        for stride, node in DFL_NODES.items():
            qp = quants[node]
            if qp.quant_type.name == "SCALE" and qp.scale.size:
                self._dfl_scale[stride] = np.asarray(qp.scale, dtype=np.float32)
        self._rt = rt
        log.info("模型已加载: %s", self.model_path)

    @property
    def loaded(self) -> bool:
        return self._rt is not None

    # ---- 推理 -----------------------------------------------------
    def infer_raw(self, bgr: "np.ndarray") -> Dict[int, Dict[str, "np.ndarray"]]:
        """返回 {stride: {"dfl": (H,W,64), "cls": (H,W,80)}}，框已反量化。"""
        self._load()
        canvas, _, _, _ = letterbox_bgr(bgr)
        y, uv = bgr_to_nv12(canvas)
        input_key = list(self._rt.input_names)[0]
        outs = self._rt.run({input_key: {"images_y": y, "images_uv": uv}})[input_key]
        result: Dict[int, Dict[str, "np.ndarray"]] = {}
        for stride in DFL_NODES:
            dfl = np.asarray(outs[DFL_NODES[stride]], dtype=np.float32)[0]  # (H,W,64)
            scale = self._dfl_scale.get(stride)
            if scale is not None:
                dfl = dfl * scale  # per-channel 反量化（axis=3 广播）
            result[stride] = {"dfl": dfl, "cls": np.asarray(outs[CLS_NODES[stride]], dtype=np.float32)[0]}
        return result

    def detect_bgr(self, bgr: "np.ndarray") -> List[Detection]:
        """完整链路：预处理 -> BPU 推理 -> DFL 解码 -> sigmoid + NMS -> 原图坐标。"""
        canvas, r, left, top = letterbox_bgr(bgr)
        raw = self.infer_raw(canvas)
        boxes: List[List[float]] = []
        scores: List[float] = []
        cls_ids: List[int] = []
        for stride, tensors in raw.items():
            det = self._decode_scale(tensors["dfl"], tensors["cls"], stride)
            for bb, sc, ci in det:
                boxes.append(bb)
                scores.append(sc)
                cls_ids.append(ci)
        keep = self._nms(boxes, scores)
        out: List[Detection] = []
        names = self.class_names or []
        for i in keep[: self.max_det]:
            x1, y1, x2, y2 = boxes[i]
            # letterbox 反算回原图
            bx = (
                max(0.0, (x1 - left) / r),
                max(0.0, (y1 - top) / r),
                min(bgr.shape[1], (x2 - left) / r),
                min(bgr.shape[0], (y2 - top) / r),
            )
            cid = cls_ids[i]
            out.append(Detection(bbox=bx, score=float(scores[i]), cls_id=cid,
                                 label=names[cid] if cid < len(names) else str(cid)))
        out.sort(key=lambda d: d.score, reverse=True)
        return out

    # ---- 解码 -----------------------------------------------------
    def _decode_scale(
        self, dfl: "np.ndarray", cls: "np.ndarray", stride: int
    ) -> List[Tuple[List[float], float, int]]:
        h, w, _ = dfl.shape
        # DFL: (H,W,64) -> (H,W,4,16) -> softmax(bin) -> 加权和 = l,t,r,b
        dist = dfl.reshape(h, w, 4, REG_MAX)
        e = np.exp(dist - dist.max(-1, keepdims=True))
        prob = e / e.sum(-1, keepdims=True)
        ltrb = (prob * np.arange(REG_MAX, dtype=np.float32)).sum(-1)  # (H,W,4)
        l, t, r, b = ltrb[..., 0], ltrb[..., 1], ltrb[..., 2], ltrb[..., 3]

        gx = np.arange(w, dtype=np.float32)[None, :]  # (1,W)
        gy = np.arange(h, dtype=np.float32)[:, None]  # (H,1)
        x1 = (gx + 0.5 - l) * stride
        y1 = (gy + 0.5 - t) * stride
        x2 = (gx + 0.5 + r) * stride
        y2 = (gy + 0.5 + b) * stride

        # cls: sigmoid，取 top-1 类
        logits = cls
        conf = 1.0 / (1.0 + np.exp(-logits))
        cls_id = conf.argmax(-1)
        score = conf.max(-1)
        mask = score >= self.conf_thres
        ys, xs = np.nonzero(mask)
        result: List[Tuple[List[float], float, int]] = []
        for yy, xx in zip(ys, xs):
            result.append((
                [float(x1[yy, xx]), float(y1[yy, xx]), float(x2[yy, xx]), float(y2[yy, xx])],
                float(score[yy, xx]),
                int(cls_id[yy, xx]),
            ))
        return result

    @staticmethod
    def _nms(boxes: List[List[float]], scores: List[float], iou_thres: float = 0.45) -> List[int]:
        """贪心 NMS，返回按分数降序的索引。"""
        order = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)
        iou_thres = iou_thres
        keep: List[int] = []
        while order:
            cur = order.pop(0)
            keep.append(cur)
            order = [i for i in order if YoloBpuDetector._iou(boxes[cur], boxes[i]) < iou_thres]
        return keep

    @staticmethod
    def _iou(a: List[float], b: List[float]) -> float:
        ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
        ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
        iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
        inter = iw * ih
        if inter <= 0:
            return 0.0
        area_a = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
        area_b = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
        return inter / (area_a + area_b - inter + 1e-9)