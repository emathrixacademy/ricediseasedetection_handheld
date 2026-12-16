#!/usr/bin/env python3
"""check_hef.py -- on the Pi: does the Hailo-8 HEF give the same answers as the ONNX?

Runs both models on the scanner's own saved photos (pi5/data/images/*_rgb.png,
or --images DIR), through the scanner's own preprocessing, and prints how
often they agree, the largest probability difference, and the time per
image. Keep the HEF only if agreement is high (>= 90 %); otherwise delete
pi5/models/rgb_model.hef and the scanner uses the ONNX on the CPU.

    sudo systemctl stop ricescanner      # the Hailo device takes one user
    venv/bin/python scripts/check_hef.py
    sudo systemctl start ricescanner
"""
import argparse
import glob
import os
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def main():
    from PIL import Image

    from pi5 import config
    from pi5.ai.model_loader import load_model, probs_in_config_order
    from pi5.ai.rgb_classifier import RGBClassifier

    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--images", default=os.path.join(ROOT, config.IMAGE_DIR))
    ap.add_argument("--count", type=int, default=40)
    a = ap.parse_args()

    hef = os.path.join(ROOT, config.MODEL_DIR, "rgb_model.hef")
    onnx = os.path.join(ROOT, config.MODEL_DIR, "rgb_model.onnx")
    m_hef, m_onnx = load_model(hef), load_model(onnx)
    if m_hef.backend != "hailo":
        sys.exit(f"HEF did not load on the Hailo-8 (backend {m_hef.backend}); see the message above")
    if m_onnx.backend != "onnx":
        sys.exit("ONNX model did not load")

    files = sorted(glob.glob(os.path.join(a.images, "*_rgb.png")))[-a.count:]
    if not files:
        print("no saved scans; using random images (agreement is less meaningful)")
    pre = RGBClassifier.__new__(RGBClassifier).preprocess
    agree, diffs, t_hef, t_onnx = 0, [], [], []
    inputs = ([np.asarray(Image.open(f).convert("RGB")) for f in files] or
              [np.random.randint(0, 255, (480, 640, 3), np.uint8) for _ in range(10)])
    for img in inputs:
        x = pre(img)
        t0 = time.perf_counter(); lh = m_hef(x); t1 = time.perf_counter()
        lo = m_onnx(x); t2 = time.perf_counter()
        ph = probs_in_config_order(lh, m_hef.class_names, disabled=[])
        po = probs_in_config_order(lo, m_onnx.class_names, disabled=[])
        agree += max(ph, key=ph.get) == max(po, key=po.get)
        diffs.append(max(abs(ph[k] - po[k]) for k in ph))
        t_hef.append(t1 - t0); t_onnx.append(t2 - t1)
    n = len(inputs)
    print(f"images: {n}")
    print(f"same top answer: {agree}/{n} ({100 * agree / n:.0f} %)")
    print(f"largest probability difference: {max(diffs):.3f} (median {np.median(diffs):.3f})")
    print(f"time per image: Hailo-8 {1000 * np.median(t_hef):.1f} ms, CPU ONNX {1000 * np.median(t_onnx):.1f} ms")
    if agree / n < 0.9:
        print("VERDICT: do NOT use this HEF (delete pi5/models/rgb_model.hef)")
        sys.exit(1)
    print("VERDICT: HEF OK -- the scanner will use the Hailo-8")


if __name__ == "__main__":
    main()
