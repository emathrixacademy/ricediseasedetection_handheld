"""Standard curve: biosensor peak current -> concentration, from standard solutions.

Measure each standard solution with the scanner (normal SCAN, electrode in the
solution), at least 4 concentration levels plus a blank (0), 3 repeats each.
Write down which scan was which in a CSV:

    scan_id,analyte,concentration_um
    a1b2c3d4,H2O2,0
    e5f6a7b8,H2O2,50
    ...

The scan ids are on the result screen and in pi5/data/scans.jsonl. Then:

    bash scripts/pull_scans.sh
    python training/calibrate_standards.py --standards standards.csv
    bash scripts/deploy_models.sh

Fits peak_height_ua = slope * concentration + intercept per analyte (least
squares) and reports R^2, the limit of detection LOD = 3.3 s / slope and of
quantification LOQ = 10 s / slope (s = SD of the blank readings, or of the
fit residuals without a blank; ICH Q2). The curve is written into
pi5/models/biosensor_calibration.json under "standards" (class calibration
kept), and only if R^2 >= MIN_R2 with >= MIN_LEVELS levels, unless --force.
The scanner then shows concentrations, clamped to the measured range.

A peak-current CSV can be given instead of a scan log: columns
analyte,concentration_um,peak_ua (--standards file has peak_ua -> used directly).
"""

import argparse
import csv
import datetime
import json
import os

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DEFAULT_OUT = os.path.join(ROOT, "pi5", "models", "biosensor_calibration.json")
DEFAULT_LOG = os.path.join(HERE, "dataset", "device", "scans.jsonl")
MIN_R2 = 0.98
MIN_LEVELS = 4


def peaks_from_log(path):
    """{(scan_id, analyte): peak_height_ua} for valid, real readings."""
    out = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            scan = json.loads(line)
            for r in scan.get("biosensor") or []:
                feats = r.get("features") or {}
                if r.get("status") == "OK" and not r.get("mock") and "peak_height_ua" in feats:
                    out[(scan["scan_id"], r.get("analyte"))] = float(feats["peak_height_ua"])
    return out


def read_points(standards_csv, log_path):
    """{analyte: [(concentration_um, peak_ua)]}."""
    with open(standards_csv, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    peaks = None
    pts, missing = {}, []
    for r in rows:
        if r.get("peak_ua"):
            peak = float(r["peak_ua"])
        else:
            if peaks is None:
                peaks = peaks_from_log(log_path)
            peak = peaks.get((r["scan_id"].strip(), r["analyte"].strip()))
            if peak is None:
                missing.append(r["scan_id"])
                continue
        pts.setdefault(r["analyte"].strip(), []).append((float(r["concentration_um"]), peak))
    if missing:
        print(f"[standards] {len(missing)} scan(s) without a valid reading, left out: {missing}")
    return pts


def fit_curve(points):
    c = np.array([p[0] for p in points], float)
    i = np.array([p[1] for p in points], float)
    slope, intercept = np.polyfit(c, i, 1)
    pred = slope * c + intercept
    ss_res = float(((i - pred) ** 2).sum())
    ss_tot = float(((i - i.mean()) ** 2).sum()) or 1e-12
    blank = i[c == 0]
    if len(blank) >= 2:
        s, s_from = float(blank.std(ddof=1)), "blank"
    else:
        s, s_from = float(np.sqrt(ss_res / max(len(c) - 2, 1))), "residuals"
    return {"slope_ua_per_um": round(float(slope), 8), "intercept_ua": round(float(intercept), 6),
            "r2": round(1 - ss_res / ss_tot, 5),
            "lod_um": round(3.3 * s / abs(slope), 4) if slope else None,
            "loq_um": round(10 * s / abs(slope), 4) if slope else None,
            "sd_from": s_from, "range_um": [float(c.min()), float(c.max())],
            "levels": int(len(set(c))), "n": int(len(c))}


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--standards", required=True, help="CSV scan_id,analyte,concentration_um")
    ap.add_argument("--scans", default=DEFAULT_LOG, help="scan log (scripts/pull_scans.sh)")
    ap.add_argument("--output", default=DEFAULT_OUT)
    ap.add_argument("--force", action="store_true", help="write even a poor curve")
    a = ap.parse_args()

    curves = {}
    for analyte, pts in read_points(a.standards, a.scans).items():
        cv = fit_curve(pts)
        ok = cv["r2"] >= MIN_R2 and cv["levels"] >= MIN_LEVELS
        print(f"[standards] {analyte}: I = {cv['slope_ua_per_um']:.5g} uA/uM * C + "
              f"{cv['intercept_ua']:.4g} uA, R2 {cv['r2']:.4f}, {cv['levels']} levels, "
              f"n {cv['n']}, LOD {cv['lod_um']} uM, LOQ {cv['loq_um']} uM"
              + ("" if ok else f"  -- NOT GOOD ENOUGH (need R2 >= {MIN_R2}, "
                                f">= {MIN_LEVELS} levels)"))
        if ok or a.force:
            curves[analyte] = {**cv, "created": datetime.date.today().isoformat()}
    if not curves:
        raise SystemExit("[standards] no usable curve; nothing written")

    cal = {}
    if os.path.isfile(a.output):
        with open(a.output, encoding="utf-8") as f:
            cal = json.load(f)
    cal.setdefault("analytes", {})
    cal.setdefault("standards", {}).update(curves)
    os.makedirs(os.path.dirname(os.path.abspath(a.output)), exist_ok=True)
    with open(a.output, "w", encoding="utf-8") as f:
        json.dump(cal, f, indent=2)
    print(f"[standards] wrote {sorted(curves)} to {a.output}")


if __name__ == "__main__":
    main()
