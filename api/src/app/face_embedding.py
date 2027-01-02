"""Human face *recognition* embeddings: turns one detected face into a vector
recognition.py can compare (the pet counterpart is pet_embedding.py).

The models are InsightFace's `buffalo_l` pair, run with onnxruntime: SCRFD
(`det_10g.onnx`) finds the five landmarks (eyes, nose, mouth corners) of the
face in a stored box, the face is warped so they sit where the model expects
them, and ArcFace (`w600k_r50.onnx`) embeds it. **These weights are licensed
for non-commercial research use only** (InsightFace's model licence).

Alignment needs the surroundings of the face and full resolution, so the input
is the *original* photo, not the stored crop. A face whose landmarks can't be
found has no embedding: it is never matched and never used as a reference.
Detection of faces itself stays face_detection.py's MTCNN.

download_models.py puts the two files in `config.get_face_model_dir()`.
"""

import logging
import math
import os
import threading
from typing import Optional

import numpy as np
from PIL import Image

from .config import get_face_model_dir, get_max_concurrency

logger = logging.getLogger(__name__)

# Names the embedder behind a cached embedding (faces.embedding_model). Change
# it whenever the models or the alignment below change.
EMBEDDER_ID = "arcface:buffalo_l:1"
DIMENSIONS = 512

DETECTOR_FILE = "det_10g.onnx"
RECOGNIZER_FILE = "w600k_r50.onnx"

_VIEW_SIZE = 480  # longest side of the cut-out given to the detector
_INPUT_SIZE = 640  # the detector's input
_MIN_SCORE = 0.4
_MIN_IOU = 0.3  # between the detector's box and the stored one
# Where the five landmarks belong in ArcFace's 112x112 input.
_TEMPLATE = ((38.29, 51.70), (73.53, 51.50), (56.03, 71.74), (41.55, 92.37), (70.73, 92.20))

_lock = threading.Lock()
_sessions = None


class FaceRecognitionNotConfigured(Exception):
    """Raised when onnxruntime or the model files aren't available -- mirrors
    chat.ChatNotConfigured."""


def _load_sessions():
    """(detector, recognizer), loaded once under a lock on first use."""
    global _sessions
    with _lock:
        if _sessions is not None:
            return _sessions
        try:
            import onnxruntime
        except ImportError as exc:
            raise FaceRecognitionNotConfigured("Face recognition requires onnxruntime to be installed.") from exc

        directory = get_face_model_dir()
        options = onnxruntime.SessionOptions()
        # The job already runs MAX_CONCURRENCY photos at once.
        options.intra_op_num_threads = max(1, (os.cpu_count() or 1) // get_max_concurrency())
        sessions = []
        for name in (DETECTOR_FILE, RECOGNIZER_FILE):
            path = os.path.join(directory, name)
            if not os.path.isfile(path):
                raise FaceRecognitionNotConfigured(
                    f"Face recognition model {path} is missing (see download_models.py)."
                )
            sessions.append(onnxruntime.InferenceSession(path, options, providers=["CPUExecutionProvider"]))
        logger.info("Face recognition models ready")
        _sessions = tuple(sessions)
        return _sessions


def _view(image: Image.Image, box: dict) -> tuple[Optional[Image.Image], list[float]]:
    """The face with half a box of surroundings on each side, scaled to
    _VIEW_SIZE, and the box in that view's pixels."""
    width, height = box["x2"] - box["x1"], box["y2"] - box["y1"]
    if width <= 0 or height <= 0:
        return None, []
    left = max(0, int(box["x1"] - width / 2))
    top = max(0, int(box["y1"] - height / 2))
    right = min(image.width, math.ceil(box["x2"] + width / 2))
    bottom = min(image.height, math.ceil(box["y2"] + height / 2))
    if right <= left or bottom <= top:
        return None, []
    view = image.crop((left, top, right, bottom)).convert("RGB")
    scale = _VIEW_SIZE / max(view.size)
    view = view.resize((max(1, round(view.width * scale)), max(1, round(view.height * scale))))
    moved = [(box["x1"] - left), (box["y1"] - top), (box["x2"] - left), (box["y2"] - top)]
    return view, [value * scale for value in moved]


def _iou(a, b) -> float:
    width = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    height = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    shared = width * height
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - shared
    return shared / union if union > 0 else 0.0


def _landmarks(detector, view: Image.Image, box: list[float]) -> Optional[np.ndarray]:
    """The five points of the detected face that best overlaps `box`."""
    canvas = np.zeros((_INPUT_SIZE, _INPUT_SIZE, 3), np.float32)
    canvas[: view.height, : view.width] = np.asarray(view)
    blob = ((canvas - 127.5) / 128).transpose(2, 0, 1)[None]
    # SCRFD's nine outputs: scores, boxes, points, each at strides 8, 16, 32;
    # two anchors per grid cell.
    outputs = detector.run(None, {detector.get_inputs()[0].name: blob})
    best, best_iou = None, _MIN_IOU
    for level, stride in enumerate((8, 16, 32)):
        scores = outputs[level].reshape(-1)
        distances = outputs[level + 3].reshape(-1, 4) * stride
        offsets = outputs[level + 6].reshape(-1, 10) * stride
        cells = _INPUT_SIZE // stride
        grid_y, grid_x = np.mgrid[0:cells, 0:cells]
        centres = np.repeat(np.stack([grid_x, grid_y], -1).reshape(-1, 2) * stride, 2, axis=0)
        for i in np.where(scores > _MIN_SCORE)[0]:
            centre = centres[i]
            found = (*(centre - distances[i, :2]), *(centre + distances[i, 2:]))
            overlap = _iou(found, box)
            if overlap >= best_iou:
                best, best_iou = offsets[i].reshape(5, 2) + centre, overlap
    return best


def _align(view: Image.Image, points: np.ndarray) -> np.ndarray:
    """The 112x112 face, rotated/scaled/shifted (never skewed) so `points`
    land on _TEMPLATE (least squares)."""
    rows, targets = [], []
    for (x, y), (u, v) in zip(points, _TEMPLATE):
        rows += [[x, -y, 1, 0], [y, x, 0, 1]]
        targets += [u, v]
    a, b, tx, ty = np.linalg.lstsq(np.array(rows, float), np.array(targets, float), rcond=None)[0]
    inverse = np.linalg.inv(np.array([[a, -b, tx], [b, a, ty], [0, 0, 1]]))
    aligned = view.transform((112, 112), Image.Transform.AFFINE, inverse[:2].ravel(), Image.Resampling.BICUBIC)
    return np.asarray(aligned)


def embed(image: Image.Image, box: dict) -> Optional[np.ndarray]:
    """The L2-normalized embedding of the face in `box` of `image` (the upright
    original), or None if no face landmarks are found there."""
    detector, recognizer = _load_sessions()
    view, moved = _view(image, box)
    if view is None:
        return None
    points = _landmarks(detector, view, moved)
    if points is None:
        return None
    face = _align(view, points)

    def run(pixels: np.ndarray) -> np.ndarray:
        blob = ((pixels.astype(np.float32) - 127.5) / 127.5).transpose(2, 0, 1)[None]
        return recognizer.run(None, {recognizer.get_inputs()[0].name: blob})[0][0]

    vector = run(face) + run(face[:, ::-1])  # the mirror image too
    norm = np.linalg.norm(vector)
    return (vector / norm).astype(np.float32) if norm else None
