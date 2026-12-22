"""CPU inference for the two optional Table Transformer ONNX models."""

from functools import lru_cache
from pathlib import Path
from threading import Lock

import numpy as np
import onnxruntime as rt


def open_model(path):
    options = rt.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    options.enable_cpu_mem_arena = False
    return rt.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])


def resized(img, edge):
    # Bilinear interpolation at pixel centres.
    h, w = img.shape
    scale = edge / max(w, h)

    def axis(n):
        pos = np.clip(
            (np.arange(round(n * scale), dtype=np.float32) + 0.5) / scale - 0.5,
            0,
            n - 1,
        )
        a = pos.astype(np.int32)
        return a, np.minimum(n - 1, a + 1), (pos - a).astype(np.float32)

    y, v, dy = axis(h)
    x, u, dx = axis(w)
    first = img[y, :] * (1 - dy[:, None]) + img[v, :] * dy[:, None]
    return (first[:, x] * (1 - dx) + first[:, u] * dx) / 255


def predict(session, gray, edge):
    h, w = gray.shape
    img = resized(gray, edge)
    tensor = np.stack(
        [(img - m) / s for m, s in ((0.485, 0.229), (0.456, 0.224), (0.406, 0.225))]
    )[None].astype(np.float32)
    logits, boxes = session.run(["logits", "pred_boxes"], {"pixel_values": tensor})
    prob = np.exp(logits[0] - logits[0].max(axis=1, keepdims=True))
    prob /= prob.sum(axis=1, keepdims=True)
    found = []
    for scores, (cx, cy, bw, bh) in zip(prob, boxes[0], strict=True):
        label = int(scores.argmax())
        score = float(scores[label])
        if score < 0.5 or label == len(scores) - 1:
            continue
        box = [
            max(0, round(float((cx - bw / 2) * w))),
            max(0, round(float((cy - bh / 2) * h))),
            min(w, round(float((cx + bw / 2) * w))),
            min(h, round(float((cy + bh / 2) * h))),
        ]
        found.append([label, score, *box])
    return found


def page(pgm):
    _, dims, _, body = pgm.split(b"\n", 3)
    w, h = map(int, dims.split())
    return np.frombuffer(body, dtype=np.uint8).reshape(h, w)


def _same_table(a, b):
    # Multiple detector queries can describe the same physical table.
    # A distinct or rotated region is never discarded.
    if a[0] != 0 or b[0] != 0:
        return False
    overlap = max(0, min(a[4], b[4]) - max(a[2], b[2])) * max(
        0, min(a[5], b[5]) - max(a[3], b[3])
    )
    union = (a[4] - a[2]) * (a[5] - a[3]) + (b[4] - b[2]) * (b[5] - b[3]) - overlap
    return union > 0 and overlap >= 0.8 * union


class Recognizer:
    def __init__(self, root):
        self.det = open_model(Path(root) / "detection/model.onnx")
        self.tab = open_model(Path(root) / "structure-recognition/model.onnx")

    def analyze(self, img):
        det = predict(self.det, img, 800)
        if len(det) > 1:
            best = max(det, key=lambda b: b[1])
            if all(_same_table(best, box) for box in det):
                det = [best]
        structure = []
        if len(det) == 1 and det[0][0] == 0 and det[0][1] >= 0.9:
            _, _, x, y, r, b = det[0]
            x, y = max(0, x - 30), max(0, y - 30)
            crop = img[y : b + 30, x : r + 30]
            if min(crop.shape) >= 60:
                for k, s, l, t, u, v in predict(self.tab, crop, 1000):
                    structure.append([k, s, l + x, t + y, u + x, v + y])
        return structure


# Limit both the cold load and the transient inference buffers to one page.
_lock = Lock()


@lru_cache(maxsize=1)
def _load(root):
    return Recognizer(root)


def locate(root, gray):
    with _lock:
        return _load(root).analyze(page(gray))
