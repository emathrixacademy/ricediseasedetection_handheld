"""Colour measurements and the feature model blended with the CNN."""
import json
import os
import sys

import numpy as np

from pi5.ai import leaf_features as lf


def _leaf(rgb):
    img = np.zeros((300, 400, 3), np.uint8)
    img[50:250, 50:350] = rgb
    return img


def test_green_leaf_vs_yellow_leaf():
    g = dict(zip(lf.FEATURE_NAMES, lf.leaf_features(_leaf((40, 150, 40)))))
    y = dict(zip(lf.FEATURE_NAMES, lf.leaf_features(_leaf((200, 180, 40)))))
    assert g["green_share"] > 0.9 and y["yellow_share"] > 0.9
    assert g["vari_mean"] > y["vari_mean"]
    assert len(lf.leaf_features(np.zeros((10, 10, 3), np.uint8))) == len(lf.FEATURE_NAMES)


def test_fit_separates_two_classes_and_blend():
    rng = np.random.default_rng(0)
    X = np.r_[rng.normal(0, 1, (50, 3)), rng.normal(3, 1, (50, 3))]
    y = np.r_[np.zeros(50, int), np.ones(50, int)]
    m = lf.fit(X, y, 2)
    assert (lf.predict_proba(m, X).argmax(1) == y).mean() > 0.95
    p = lf.blend(np.array([0.9, 0.1]), np.array([0.1, 0.9]), 0.5)
    assert abs(p[0] - 0.5) < 1e-6
    assert np.allclose(lf.blend(np.array([0.9, 0.1]), np.array([0.1, 0.9]), 0.0), [0.9, 0.1])


def test_feature_model_file_blends_logits(tmp_path):
    names = ["a", "b"]
    X = np.stack([lf.leaf_features(_leaf((40, 150, 40))), lf.leaf_features(_leaf((200, 180, 40)))] * 5)
    m = lf.fit(X, [0, 1] * 5, 2)
    m.update({"classes": names, "features": lf.FEATURE_NAMES, "alpha": 0.5})
    path = tmp_path / "feature_model.json"
    path.write_text(json.dumps(m))
    fm = lf.FeatureModel(str(path))
    assert fm.active
    out = fm.blend_logits(np.array([[0.0, 0.0]]), names, _leaf((200, 180, 40)))
    assert out.shape == (1, 2) and out[0, 1] > out[0, 0]      # yellow leaf -> class b
    # Different class list than the CNN: left alone.
    same = fm.blend_logits(np.array([[1.0, 2.0]]), ["x", "y"], _leaf((40, 150, 40)))
    assert np.allclose(same, [[1.0, 2.0]])
    assert not lf.FeatureModel(str(tmp_path / "missing.json")).active


def test_augmented_copies_of_test_photos_are_refused(tmp_path):
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "training"))
    import train_farm

    d = tmp_path / "healthy"
    d.mkdir()
    for f in ("IMG_0001_flip.jpg", "IMG_0002_rot90.jpg", "IMG_0003.jpg"):
        (d / f).write_bytes(b"x")
    (tmp_path / "brown_spot").mkdir()
    items, refused = train_farm.augmented_items(str(tmp_path), ["IMG_0002.jpg"])
    assert refused == 1
    assert sorted(os.path.basename(i[0]) for i in items) == ["IMG_0001_flip.jpg", "IMG_0003.jpg"]


def test_dpv_smoothing_reduces_peak_bias():
    from pi5.ai import dpv_features as d

    vs = np.arange(-0.2, 0.6001, 0.004)
    raw_err, sm_err = [], []
    for seed in range(60):
        cur = 0.4 * vs + 2.5 * np.exp(-((vs - 0.25) / 0.05) ** 2) \
            + np.random.default_rng(seed).normal(0, 0.15, vs.size)
        curve = [{"v": a, "i": b} for a, b in zip(vs, cur)]
        d.SMOOTH_WINDOW = 1
        raw_err.append(d.extract_features(curve)["peak_height_ua"] - 2.5)
        d.SMOOTH_WINDOW = 7
        sm_err.append(d.extract_features(curve)["peak_height_ua"] - 2.5)
    assert abs(np.mean(sm_err)) < abs(np.mean(raw_err)) / 2
    assert np.std(sm_err) < np.std(raw_err)


def test_predict_many_averages_frames_and_mirrors():
    from pi5.ai.rgb_classifier import RGBClassifier

    clf = RGBClassifier.__new__(RGBClassifier)
    clf.classes = ["a", "b"]
    clf.backend, clf.mock = "onnx", False
    clf.features = lf.FeatureModel(None)

    def model(x):
        # Left half bright -> class a; the mirror image says b.
        return np.array([[1.0, 0.0]]) if x[0, 0, :, :112].mean() > x[0, 0, :, 112:].mean() \
            else np.array([[0.0, 1.0]])
    model.class_names = ["a", "b"]
    clf.model = model
    img = np.zeros((224, 224, 3), np.uint8)
    img[:, :112] = 255
    one = clf.predict(img)
    both = clf.predict_many([img, img], flip=True)
    assert one["prediction"] == "a" and one["looks"] == 1
    assert both["looks"] == 4 and abs(both["probs"]["a"] - 0.5) < 1e-6


def test_augment_keeps_size_and_has_no_blank_corners(tmp_path):
    import random

    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "training"))
    import augment_farm
    from PIL import Image

    rng = np.random.default_rng(0)
    base = Image.fromarray(rng.integers(0, 255, (400, 300, 3), dtype=np.uint8))
    for k in range(20):
        out = np.asarray(augment_farm.augment_once(base, random.Random(k)))
        assert out.shape == (400, 300, 3)
        for corner in (out[:3, :3], out[:3, -3:], out[-3:, :3], out[-3:, -3:]):
            assert corner.std() > 5          # real texture, not a flat fill
