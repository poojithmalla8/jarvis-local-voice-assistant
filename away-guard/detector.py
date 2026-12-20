"""Local YOLOv8n (ONNX) person detector. CPU only, no network, no cloud."""
from __future__ import annotations

import io
from pathlib import Path

import numpy as np
import onnxruntime as ort
from PIL import Image, ImageDraw

PERSON_CLASS = 0


class PersonDetector:
    def __init__(self, model_path: str | Path, threads: int = 4) -> None:
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = threads
        opts.inter_op_num_threads = 1
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.sess = ort.InferenceSession(str(model_path), opts, providers=["CPUExecutionProvider"])
        self.iname = self.sess.get_inputs()[0].name
        _, _, self.h, self.w = self.sess.get_inputs()[0].shape

    def _letterbox(self, img: Image.Image):
        w0, h0 = img.size
        s = min(self.w / w0, self.h / h0)
        nw, nh = int(round(w0 * s)), int(round(h0 * s))
        resized = img.resize((nw, nh), Image.BILINEAR)
        canvas = Image.new("RGB", (self.w, self.h), (114, 114, 114))
        px, py = (self.w - nw) // 2, (self.h - nh) // 2
        canvas.paste(resized, (px, py))
        x = np.asarray(canvas, dtype=np.float32) / 255.0
        return np.ascontiguousarray(x.transpose(2, 0, 1)[None]), s, px, py

    def detect(self, img: Image.Image, conf: float = 0.45, iou: float = 0.5):
        """Return list of (score, (x1, y1, x2, y2)) for people, in original pixels."""
        img = img.convert("RGB")
        x, s, px, py = self._letterbox(img)
        out = self.sess.run(None, {self.iname: x})[0][0]  # (84, 8400)
        scores = out[4 + PERSON_CLASS]
        keep = scores >= conf
        if not keep.any():
            return []
        boxes = out[:4, keep].T
        scores = scores[keep]
        cx, cy, bw, bh = boxes[:, 0], boxes[:, 1], boxes[:, 2], boxes[:, 3]
        xyxy = np.stack([(cx - bw / 2 - px) / s, (cy - bh / 2 - py) / s,
                         (cx + bw / 2 - px) / s, (cy + bh / 2 - py) / s], 1)
        order = scores.argsort()[::-1]
        picked = []
        while order.size:
            i = order[0]
            picked.append(i)
            if order.size == 1:
                break
            rest = order[1:]
            xx1 = np.maximum(xyxy[i, 0], xyxy[rest, 0]); yy1 = np.maximum(xyxy[i, 1], xyxy[rest, 1])
            xx2 = np.minimum(xyxy[i, 2], xyxy[rest, 2]); yy2 = np.minimum(xyxy[i, 3], xyxy[rest, 3])
            inter = np.clip(xx2 - xx1, 0, None) * np.clip(yy2 - yy1, 0, None)
            a = (xyxy[i, 2] - xyxy[i, 0]) * (xyxy[i, 3] - xyxy[i, 1])
            b = (xyxy[rest, 2] - xyxy[rest, 0]) * (xyxy[rest, 3] - xyxy[rest, 1])
            order = rest[inter / (a + b - inter + 1e-9) <= iou]
        W, H = img.size
        res = []
        for i in picked:
            x1, y1, x2, y2 = xyxy[i]
            res.append((float(scores[i]), (max(0, float(x1)), max(0, float(y1)), min(W, float(x2)), min(H, float(y2)))))
        return res


def annotate(img: Image.Image, dets, label: str = "") -> Image.Image:
    im = img.convert("RGB").copy()
    d = ImageDraw.Draw(im)
    for score, (x1, y1, x2, y2) in dets:
        d.rectangle([x1, y1, x2, y2], outline=(255, 40, 40), width=4)
        d.text((x1 + 4, max(0, y1 - 14)), f"person {score:.2f}", fill=(255, 40, 40))
    if label:
        d.rectangle([0, 0, 8 * len(label) + 8, 18], fill=(0, 0, 0))
        d.text((4, 3), label, fill=(255, 255, 0))
    return im


def decode(jpeg: bytes) -> Image.Image:
    return Image.open(io.BytesIO(jpeg)).convert("RGB")
