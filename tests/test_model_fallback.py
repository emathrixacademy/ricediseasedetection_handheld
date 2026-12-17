"""A .hef that cannot run must fall back to the .onnx, never to random mock output."""
import numpy as np

from pi5.ai import model_loader
from pi5.ai.rgb_classifier import RGBClassifier


def test_unusable_hef_falls_through_to_next_model(tmp_path, monkeypatch):
    hef, onnx = tmp_path / "rgb_model.hef", tmp_path / "rgb_model.onnx"
    hef.write_bytes(b"x")
    onnx.write_bytes(b"x")

    def fake_load(path, num_classes=5):
        def run(x):
            return np.zeros((1, 5), np.float32)
        run.backend = "mock" if str(path).endswith(".hef") else "onnx"
        run.class_names = ["a", "b", "c", "d", "e"]
        return run
    monkeypatch.setattr(model_loader, "load_model", fake_load)
    w = model_loader.load_first(None, [str(hef), str(onnx)])
    assert w.backend == "onnx"


def test_no_model_is_loud_mock(tmp_path):
    w = model_loader.load_first(None, [str(tmp_path / "none.onnx")])
    assert w.backend == "mock"


def test_resize_is_bilinear_like_training():
    img = np.zeros((448, 448, 3), np.uint8)
    img[::2] = 255                                   # fine stripes
    out = RGBClassifier._resize(img.astype(np.float32), (224, 224))
    assert out.shape == (224, 224, 3)
    # Nearest-neighbour would keep pure 0/255 rows; bilinear blends them.
    assert 60 < out.mean() < 195 and out.std() < 100


def test_pi_requirements_include_the_model_runtime():
    """provision.sh installs requirements.txt only: without onnxruntime the
    scanner would silently run on random mock predictions."""
    import os
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "requirements.txt"), encoding="utf-8") as f:
        reqs = f.read()
    assert "\nonnxruntime" in reqs
