#!/usr/bin/env python3
"""pi_selfcheck.py -- on the Pi: is everything the scanner needs present and working?

Run by scripts/pi_deploy.sh with the scanner service stopped (the cameras,
the Hailo-8 and the UART each take one user):

    venv/bin/python scripts/pi_selfcheck.py

Checks, in order, and prints PASS / WARN / FAIL for each:
  RGB model loads on a real backend (Hailo-8 or CPU) and classifies a frame;
  its outputs are scanner classes; the advice file covers every class;
  biosensor peak features and calibration; colour-feature model; scan log
  folder is writable; both cameras are detected; the ESP32 answers on the UART.
Exit code 1 if any FAIL (a scan would be wrong or impossible), else 0.
"""
import glob
import json
import os
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

results = []


def report(status, what, detail=""):
    results.append(status)
    print(f"[{status:4s}] {what}" + (f": {detail}" if detail else ""), flush=True)


def check_model():
    from pi5 import config
    from pi5.ai.rgb_classifier import RGBClassifier

    clf = RGBClassifier()
    if clf.mock:
        return report("FAIL", "RGB model", "no usable model -> scans would be random")
    report("PASS", "RGB model", f"{os.path.basename(clf.model.path)} on {clf.backend}")
    if os.path.exists(os.path.join(config.MODEL_DIR, "rgb_model.hef")) and clf.backend != "hailo":
        report("WARN", "Hailo-8", "rgb_model.hef present but not used (see the message above); "
                                  "the CPU model runs instead")
    extra = set(clf.model.class_names) - set(config.CLASSES) - {"other_nutrient_deficiency"}
    if extra:
        report("WARN", "model classes", f"outputs the scanner ignores: {sorted(extra)}")
    else:
        report("PASS", "model classes", f"{len(clf.model.class_names)} outputs, all known")
    saved = sorted(glob.glob(os.path.join(config.IMAGE_DIR, "*_rgb.png")))
    if saved:
        from PIL import Image
        img = np.asarray(Image.open(saved[-1]).convert("RGB"))
        src = os.path.basename(saved[-1])
    else:
        img = np.random.default_rng(0).integers(0, 255, (480, 640, 3), dtype=np.uint8)
        src = "random frame"
    t = time.perf_counter()
    r = clf.predict_many([img, img], flip=config.RGB_TTA_FLIP)
    ms = (time.perf_counter() - t) * 1000
    ok = abs(sum(r["probs"].values()) - 1) < 0.5 and r["prediction"] in config.CLASSES
    report("PASS" if ok else "FAIL", "classify", f"{src} -> {r['prediction']} "
           f"{100 * r['confidence']:.0f}% ({r['looks']} looks, {ms:.0f} ms)")


def check_advice():
    from pi5 import config

    with open(config.ADVISORY_PATH, encoding="utf-8") as f:
        adv = json.load(f)
    missing = [c for c in config.CLASSES if c not in adv["classes"]]
    report("FAIL" if missing else "PASS", "advice", f"missing {missing}" if missing else
           f"{len(adv['classes'])} conditions, reviewed={adv.get('reviewed')}")


def check_biosensor():
    from pi5.ai.biosensor_model import BiosensorClassifier
    from pi5.ai.dpv_features import extract_features

    v = np.arange(-0.2, 0.6001, 0.004)
    curve = [{"v": a, "i": b} for a, b in zip(v, 0.4 * v + 2.5 * np.exp(-((v - 0.25) / 0.05) ** 2))]
    f = extract_features(curve)
    report("PASS" if f and abs(f["peak_height_ua"] - 2.5) < 0.1 else "FAIL", "DPV features",
           f"synthetic 2.5 uA peak read as {f['peak_height_ua'] if f else None} uA")
    b = BiosensorClassifier()
    has_std = bool((b.calibration or {}).get("standards"))
    report("PASS" if b.calibrated else "WARN", "biosensor calibration",
           "in the diagnosis" if b.calibrated else "not calibrated: recorded, left out of fusion"
           + ("; standard curve present" if has_std else ""))


def check_features_and_log():
    from pi5 import config
    from pi5.ai.leaf_features import FeatureModel

    fm = FeatureModel(config.FEATURE_MODEL_PATH)
    report("PASS", "colour-feature model", f"blended at {fm.model['alpha']}" if fm.active
           else "not installed (CNN alone)")
    d = os.path.dirname(config.SCAN_LOG) or "."
    os.makedirs(d, exist_ok=True)
    report("PASS" if os.access(d, os.W_OK) else "FAIL", "scan log", config.SCAN_LOG)


def check_cameras():
    try:
        from picamera2 import Picamera2
    except ImportError:
        return report("WARN", "cameras", "picamera2 not importable here")
    info = Picamera2.global_camera_info()
    models = [c.get("Model") for c in info]
    ok = len(info) == 2 and sum("noir" in (m or "") for m in models) == 1
    report("PASS" if ok else "WARN", "cameras", f"{models}")


def check_uart():
    from pi5.comms.uart_bridge import UARTBridge

    try:
        u = UARTBridge()
        if getattr(u, "mock", False):
            return report("WARN", "ESP32 link", "serial port not available")
        s = u.get_status() or {}
        u.close()
        st = s.get("status") or s.get("type")
        report("PASS" if s.get("status") == "OK" or st == "OK" else "WARN", "ESP32 link", str(s)[:120])
    except Exception as exc:  # noqa: BLE001
        report("WARN", "ESP32 link", str(exc)[:120])


if __name__ == "__main__":
    for check in (check_model, check_advice, check_biosensor, check_features_and_log,
                  check_cameras, check_uart):
        try:
            check()
        except Exception as exc:  # noqa: BLE001 - one broken check must not hide the others
            report("FAIL", check.__name__, f"{type(exc).__name__}: {exc}")
    fails = results.count("FAIL")
    print(f"\n{len(results) - fails - results.count('WARN')} pass, {results.count('WARN')} warn, "
          f"{fails} fail")
    sys.exit(1 if fails else 0)
