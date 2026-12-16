"""Standard curve fit, concentration readout, and the per-scan training log."""
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "training"))
import calibrate_standards as cs  # noqa: E402

from pi5.ai.biosensor_model import BiosensorClassifier  # noqa: E402


def test_fit_curve_recovers_line_and_lod():
    pts = [(c, 0.02 * c + 0.1 + e) for c in (0, 25, 50, 100, 200)
           for e in (-0.002, 0.0, 0.002)]
    cv = cs.fit_curve(pts)
    assert abs(cv["slope_ua_per_um"] - 0.02) < 1e-4 and cv["r2"] > 0.999
    assert cv["sd_from"] == "blank" and 0 < cv["lod_um"] < 1
    assert cv["levels"] == 5 and cv["range_um"] == [0.0, 200.0]


def test_standards_cli_from_peak_csv(tmp_path, monkeypatch):
    std = tmp_path / "std.csv"
    rows = ["analyte,concentration_um,peak_ua"] + [
        f"H2O2,{c},{0.01 * c + 0.05 + e}" for c in (0, 10, 20, 40, 80) for e in (-0.001, 0.001)]
    std.write_text("\n".join(rows))
    out = tmp_path / "cal.json"
    out.write_text(json.dumps({"analytes": {"NO3": {"features": [], "classes": {}}}}))
    monkeypatch.setattr(sys, "argv", ["x", "--standards", str(std), "--output", str(out)])
    cs.main()
    cal = json.loads(out.read_text())
    assert "NO3" in cal["analytes"]                     # class calibration kept
    clf = BiosensorClassifier(path=str(out))
    assert clf.concentration("H2O2", 0.45)[1] == "40 uM"
    assert clf.concentration("H2O2", 5.0)[1] == "> 80 uM"
    assert clf.concentration("H2O2", 0.05)[1] == "< LOD"
    assert clf.concentration("NO3", 1.0) is None


def test_scan_is_written_to_the_scan_log(tmp_path):
    from pi5 import config
    from pi5.main import RiceScanner

    s = RiceScanner.__new__(RiceScanner)
    s._log_to_file({"scan_id": "abc12345", "rgb_path": "x_rgb.png",
                    "biosensor": [{"analyte": "H2O2", "features": {"peak_height_ua": np.float32(0.8)}}]},
                   1700000000)
    rec = json.loads(open(config.SCAN_LOG, encoding="utf-8").read().splitlines()[-1])
    assert rec["scan_id"] == "abc12345" and rec["biosensor"][0]["analyte"] == "H2O2"
