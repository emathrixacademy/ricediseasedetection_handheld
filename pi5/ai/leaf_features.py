"""Colour measurements of the leaf, and a small model that reads them.

The CNN looks at the whole picture. These numbers measure specific things an
agronomist looks at: how green the leaf is, how much of it is yellow or
brown, how much is lesion-grey, and vegetation indices from the visible
colours (VARI, ExG). Nitrogen deficiency shows mainly as a paler, yellower
leaf; blast and blight as brown/grey lesions.

The same function runs in training (training/train_farm.py) and on the Pi,
so the numbers mean the same in both. The feature model is a multinomial
logistic regression (pi5/models/feature_model.json, written by train_farm.py
only when it improves the farm validation score). On the Pi its probabilities
are blended with the CNN's:  p ~ p_cnn^(1-a) * p_feat^a,  a from training.
"""

import json
import os

import numpy as np

FEATURE_NAMES = [
    "plant_cover",        # share of the picture that is plant (green or yellow/brown)
    "green_share",        # of the plant: share that is green
    "yellow_share",       # of the plant: yellow (nitrogen deficiency, senescence)
    "brown_share",        # of the plant: brown/orange (lesions, blight edges)
    "grey_share",         # of the plant area: low-saturation grey/white (blast centres)
    "vari_mean",          # VARI = (G-R)/(G+R-B), on plant pixels
    "vari_p10",           # 10th percentile: the worst tenth of the leaf
    "exg_mean",           # ExG = 2g - r - b (chromatic), on plant pixels
    "hue_mean",           # mean hue of plant pixels, degrees
    "sat_mean",           # mean saturation of plant pixels
    "val_mean",           # mean brightness of plant pixels
    "hue_std",            # hue spread: an even leaf is low, a spotted one high
]
WORK_SIZE = 256


def _hsv(rgb01):
    r, g, b = rgb01[..., 0], rgb01[..., 1], rgb01[..., 2]
    mx, mn = rgb01.max(-1), rgb01.min(-1)
    d = mx - mn
    h = np.zeros_like(mx)
    m = d > 1e-6
    rm = m & (mx == r)
    gm = m & (mx == g) & ~rm
    bm = m & ~rm & ~gm
    h[rm] = (60 * ((g - b)[rm] / d[rm])) % 360
    h[gm] = 60 * ((b - r)[gm] / d[gm]) + 120
    h[bm] = 60 * ((r - g)[bm] / d[bm]) + 240
    s = np.where(mx > 1e-6, d / np.maximum(mx, 1e-6), 0)
    return h, s, mx


def _small(img):
    """RGB uint8/float array at most WORK_SIZE px on the long side, 0..1."""
    a = np.asarray(img)
    if a.ndim == 2:
        a = np.stack([a] * 3, -1)
    a = a[..., :3]
    h, w = a.shape[:2]
    step = max(1, int(np.ceil(max(h, w) / WORK_SIZE)))
    a = a[::step, ::step].astype(np.float32)
    return a / 255.0 if a.max() > 1.0 else a


def leaf_features(img):
    """Feature vector (FEATURE_NAMES order) from an RGB image."""
    a = _small(img)
    h, s, v = _hsv(a)
    # Leaf green: hue 55-130 deg. Rice leaves in the farm photos sit at 53-99
    # (1st-99th percentile); a green cutting mat (150-166) or blue-green
    # plastic is not a leaf, and counting it let a desk pass the leaf check.
    green = (h >= 55) & (h <= 130) & (s > 0.18) & (v > 0.15)
    yellow = (h >= 40) & (h < 55) & (s > 0.25) & (v > 0.25)
    brown = (h >= 5) & (h < 40) & (s > 0.25) & (v > 0.12)
    plant = green | yellow | brown
    n = max(int(plant.sum()), 1)
    # Grey/white lesion centres sit inside the plant area: count low-saturation
    # pixels inside the plant's bounding box.
    grey_share = 0.0
    if plant.any():
        ys, xs = np.nonzero(plant)
        box = (slice(ys.min(), ys.max() + 1), slice(xs.min(), xs.max() + 1))
        grey_share = float(((s[box] < 0.15) & (v[box] > 0.45)).mean())
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    den = g + r - b
    vari = np.where(np.abs(den) > 0.05, (g - r) / np.where(np.abs(den) > 0.05, den, 1), 0)
    vari = np.clip(vari, -1, 1)[plant]
    tot = np.maximum(r + g + b, 1e-6)
    exg = (2 * g - r - b) / tot
    hp = h[plant]
    return np.array([
        float(plant.mean()),
        float(green.sum() / n), float(yellow.sum() / n), float(brown.sum() / n),
        grey_share,
        float(vari.mean()) if vari.size else 0.0,
        float(np.percentile(vari, 10)) if vari.size else 0.0,
        float(exg[plant].mean()) if plant.any() else 0.0,
        float(hp.mean()) if hp.size else 0.0,
        float(s[plant].mean()) if plant.any() else 0.0,
        float(v[plant].mean()) if plant.any() else 0.0,
        float(hp.std()) if hp.size else 0.0,
    ], dtype=np.float64)


# --------------------------------------------------------------------------------------------
# Logistic regression, numpy only (the Pi needs no scikit-learn)


def _softmax(z):
    z = z - z.max(-1, keepdims=True)
    e = np.exp(z)
    return e / e.sum(-1, keepdims=True)


def fit(X, y, n_classes, l2=1e-2, steps=3000, lr=0.5, sample_weight=None):
    """Multinomial logistic regression on standardised features (full-batch GD)."""
    X = np.asarray(X, np.float64)
    mu, sd = X.mean(0), X.std(0) + 1e-6
    Z = (X - mu) / sd
    Y = np.eye(n_classes)[np.asarray(y)]
    w = np.ones(len(Z)) if sample_weight is None else np.asarray(sample_weight, np.float64)
    w = w / w.sum()
    W, b = np.zeros((Z.shape[1], n_classes)), np.zeros(n_classes)
    for _ in range(steps):
        G = (_softmax(Z @ W + b) - Y) * w[:, None]
        W -= lr * (Z.T @ G + l2 * W)
        b -= lr * G.sum(0)
    return {"mean": mu.tolist(), "std": sd.tolist(), "W": W.tolist(), "b": b.tolist()}


def predict_proba(model, X):
    Z = (np.atleast_2d(np.asarray(X, np.float64)) - model["mean"]) / np.asarray(model["std"])
    return _softmax(Z @ np.asarray(model["W"]) + np.asarray(model["b"]))


def blend(p_cnn, p_feat, alpha):
    """Geometric blend of two probability vectors (same class order)."""
    if alpha <= 0:
        return np.asarray(p_cnn, np.float64)
    lp = (1 - alpha) * np.log(np.maximum(p_cnn, 1e-9)) + alpha * np.log(np.maximum(p_feat, 1e-9))
    return _softmax(lp)


class FeatureModel:
    """pi5/models/feature_model.json on the Pi; absent -> no blending."""

    def __init__(self, path):
        self.model = None
        if path and os.path.isfile(path):
            try:
                with open(path, encoding="utf-8") as f:
                    self.model = json.load(f)
                if self.model.get("features") != FEATURE_NAMES:
                    print("[features] feature_model.json was made with other features; ignored")
                    self.model = None
            except (OSError, ValueError) as exc:
                print(f"[features] feature_model.json unreadable ({exc}); ignored")
                self.model = None

    @property
    def active(self):
        return bool(self.model) and self.model.get("alpha", 0) > 0

    def blend_logits(self, logits, model_names, img):
        """CNN logits -> log of the blended probabilities, in the CNN's class order."""
        if not self.active or list(model_names) != self.model["classes"]:
            return logits
        p_cnn = _softmax(np.asarray(logits, np.float64).ravel())
        p_feat = predict_proba(self.model, leaf_features(img))[0]
        return np.log(np.maximum(blend(p_cnn, p_feat, self.model["alpha"]), 1e-12))[None]
