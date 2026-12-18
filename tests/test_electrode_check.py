"""Electrode test verdicts from blank sweeps, and the health rows on the update page."""
import numpy as np

from pi5 import electrode_check as ec
from pi5.ai.dpv_features import extract_features

FS = 16.5


def sweep(peak=0.0, offset=0.0, noise=0.01, seed=0):
    v = np.arange(-0.2, 0.6001, 0.004)
    i = offset + 0.05 * v + peak * np.exp(-((v - 0.25) / 0.05) ** 2) \
        + np.random.default_rng(seed).normal(0, noise, v.size)
    curve = [{"v": float(a), "i": float(b)} for a, b in zip(v, i)]
    return {"type": "biosensor", "valid": True, "status": "OK", "raw_json": curve,
            "features": extract_features(curve)}


def test_clean_blank_passes_and_sets_a_limit():
    r = ec.evaluate([sweep(seed=k) for k in range(3)], FS)
    assert r["verdict"] == "PASS" and r["limit_ua"] > r["blank_peak_ua"] >= 0


def test_short_reads_full_scale_and_fails():
    r = ec.evaluate([sweep(offset=16.4, seed=k) for k in range(3)], FS)
    assert r["verdict"] == "FAIL" and "short" in r["reason"]


def test_large_blank_current_is_leakage():
    r = ec.evaluate([sweep(peak=7.0, seed=k) for k in range(3)], FS)
    assert r["verdict"] == "FAIL" and "leakage" in r["reason"]


def test_no_reading_fails():
    r = ec.evaluate([{"type": "error", "status": "ERROR"}], FS)
    assert r["verdict"] == "FAIL" and "no usable reading" in r["reason"]


def test_blank_saved_and_marks_readings(tmp_path):
    path = str(tmp_path / "blank.json")
    res = ec.evaluate([sweep(peak=1.0, seed=k) for k in range(3)], FS)
    ec.save_blank(res, path)
    assert ec.load_blank(path)["limit_ua"] == res["limit_ua"]
    ec.save_blank({"verdict": "FAIL"}, str(tmp_path / "x.json"))
    assert ec.load_blank(str(tmp_path / "x.json")) is None


def test_health_rows_include_scanner_snapshot(tmp_path, monkeypatch):
    import json
    import time
    from pi5 import updater
    (tmp_path / "pi5" / "data").mkdir(parents=True)
    (tmp_path / "pi5" / "data" / "health.json").write_text(json.dumps({
        "time": time.time(), "battery": "12.35 V  about 92%", "battery_v": 12.35,
        "esp32_link": "connected", "rgb_model": "rgb_model.onnx on onnx",
        "degraded": ["nir_classifier:no_model"], "electrode_test": None}))
    rows = {r[0]: r for r in updater.device_health(str(tmp_path))}
    assert rows["Battery"][1].startswith("12.35 V") and rows["Battery"][2]
    assert rows["ESP32 link"][2] and rows["Electrode test"][1].startswith("not run")
    assert not rows["Subsystems"][2]
