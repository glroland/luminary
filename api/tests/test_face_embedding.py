import hashlib
import io
import sys
import zipfile
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from app import face_embedding
from app.config import get_face_match_threshold, get_face_model_dir

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import download_models  # noqa: E402


class _Input:
    name = "input"


class FakeDetector:
    """SCRFD's nine outputs, with faces only at stride 16. `faces` are (box,
    points) in the 640x640 input's pixels."""

    def __init__(self, faces):
        self.faces = faces

    def get_inputs(self):
        return [_Input()]

    def run(self, _, feed):
        outputs = [None] * 9
        for level, stride in enumerate((8, 16, 32)):
            cells = 640 // stride
            count = cells * cells * 2
            outputs[level] = np.zeros((1, count, 1), np.float32)
            outputs[level + 3] = np.zeros((1, count, 4), np.float32)
            outputs[level + 6] = np.zeros((1, count, 10), np.float32)
        for (x1, y1, x2, y2), points in self.faces:
            column, row = int((x1 + x2) / 2 // 16), int((y1 + y2) / 2 // 16)
            index = (row * 40 + column) * 2
            cx, cy = column * 16, row * 16
            outputs[1][0, index] = 0.9
            outputs[4][0, index] = np.array([cx - x1, cy - y1, x2 - cx, y2 - cy]) / 16
            outputs[7][0, index] = ((np.array(points) - (cx, cy)) / 16).ravel()
        return outputs


class FakeRecognizer:
    def get_inputs(self):
        return [_Input()]

    def run(self, _, feed):
        assert feed["input"].shape == (1, 3, 112, 112)
        return [np.array([[3.0, 4.0]], np.float32)]


def _points(x, y):
    return [(x + dx, y + dy) for dx, dy in ((38, 52), (74, 52), (56, 72), (42, 92), (71, 92))]


def test_the_detected_face_that_overlaps_the_box_is_chosen():
    view = Image.new("RGB", (480, 480))
    detector = FakeDetector([((10, 10, 90, 90), _points(0, 0)), ((200, 200, 360, 380), _points(220, 220))])
    points = face_embedding._landmarks(detector, view, [205, 205, 355, 375])
    assert points == pytest.approx(np.array(_points(220, 220)), abs=1e-3)
    assert face_embedding._landmarks(detector, view, [400, 10, 470, 80]) is None


def test_align_puts_the_landmarks_on_the_template():
    view = Image.new("RGB", (480, 480))
    points = np.array(face_embedding._TEMPLATE) * 3 + 50
    for x, y in points:
        view.paste((255, 255, 255), (int(x) - 5, int(y) - 5, int(x) + 5, int(y) + 5))
    aligned = face_embedding._align(view, points)
    assert aligned.shape == (112, 112, 3)
    for u, v in face_embedding._TEMPLATE:
        assert aligned[int(v), int(u)].min() > 200


def test_embed_is_normalized_and_none_without_a_face(monkeypatch):
    # The box is 100..200 of a 400px image: its view is 200px scaled to 480.
    detector = FakeDetector([((120, 120, 360, 360), _points(180, 180))])
    monkeypatch.setattr(face_embedding, "_sessions", (detector, FakeRecognizer()))
    image = Image.new("RGB", (400, 400))
    box = {"x1": 100, "y1": 100, "x2": 200, "y2": 200}

    assert face_embedding.embed(image, box) == pytest.approx([0.6, 0.8])
    assert face_embedding.embed(image, {**box, "x2": 100}) is None  # empty box
    monkeypatch.setattr(face_embedding, "_sessions", (FakeDetector([]), FakeRecognizer()))
    assert face_embedding.embed(image, box) is None


def test_a_missing_model_is_not_configured(monkeypatch, tmp_path):
    pytest.importorskip("onnxruntime")
    monkeypatch.setattr(face_embedding, "_sessions", None)
    monkeypatch.setenv("LUMINARY_FACE_MODEL_DIR", str(tmp_path))
    with pytest.raises(face_embedding.FaceRecognitionNotConfigured, match="det_10g.onnx"):
        face_embedding.embed(Image.new("RGB", (10, 10)), {"x1": 0, "y1": 0, "x2": 5, "y2": 5})


def test_download_checks_the_files(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMINARY_FACE_MODEL_DIR", str(tmp_path / "models"))
    assert download_models.face_model_dir() == get_face_model_dir()
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as out:
        out.writestr("det_10g.onnx", b"detector")
        out.writestr("w600k_r50.onnx", b"recognizer")
    (tmp_path / "pack.zip").write_bytes(archive.getvalue())
    url = (tmp_path / "pack.zip").as_uri()

    with pytest.raises(SystemExit, match="not the expected file"):
        download_models.download_face_models(url)
    assert not list((tmp_path / "models").iterdir())

    hashes = {"det_10g.onnx": b"detector", "w600k_r50.onnx": b"recognizer"}
    monkeypatch.setattr(
        download_models, "FACE_MODEL_FILES", {k: hashlib.sha256(v).hexdigest() for k, v in hashes.items()}
    )
    download_models.download_face_models(url)
    assert (tmp_path / "models" / "w600k_r50.onnx").read_bytes() == b"recognizer"


def test_the_threshold_of_the_earlier_model_is_not_read(monkeypatch):
    monkeypatch.setenv("LUMINARY_FACE_MATCH_THRESHOLD", "0.6")
    assert get_face_match_threshold() == 0.37
