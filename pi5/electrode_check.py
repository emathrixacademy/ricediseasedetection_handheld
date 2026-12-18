"""Electrode test: three blank sweeps (probe dry or in clean water), judged on the spot.

What a blank test CAN show:
  * a short or leakage: current at or near full scale, or a large current with
    no sample (e.g. conductive tape touching the electrodes, solder bridge);
  * no reading at all: the ESP32 front end reports an error or times out;
  * an unstable connection: blank peaks that jump from sweep to sweep;
  * the blank level: the peak and noise the probe shows with no analyte.
    A real sample must read clearly above it (blank + 3 SD), otherwise the
    reading is only noise.

What it CANNOT show: that the working electrode responds to H2O2 or nitrate.
A dry probe and a broken one both read near zero. That needs the standard
solution test (training/calibrate_standards.py, docs/RETRAINING.md).
"""
from __future__ import annotations

import json
import os
import statistics
import time

SWEEPS = 3
SATURATION_FRACTION = 0.95      # of full scale: the TIA output is railed
LEAK_FRACTION = 0.30            # a blank peak this large is leakage, not noise
UNSTABLE_RSD = 0.5              # blank peaks varying this much between sweeps


def evaluate(readings: list[dict], full_scale_ua: float) -> dict:
    """Verdict from the blank sweeps (parsed UART replies with ``features``)."""
    bad = [r for r in readings if r.get("type") != "biosensor" or not r.get("valid")
           or not r.get("features")]
    if bad or not readings:
        why = ", ".join(sorted({str(r.get("status") or r.get("type") or "?") for r in bad})) \
            or "no sweep"
        return {"verdict": "FAIL", "reason": f"no usable reading ({why}): check the ESP32 "
                                              f"front end and the probe cable"}
    peaks = [float(r["features"]["peak_height_ua"]) for r in readings]
    noise = [float(r["features"]["peak_height_ua"]) / max(float(r["features"]["snr"]), 1e-9)
             for r in readings]
    max_abs = max(abs(float(p["i"])) for r in readings for p in (r.get("raw_json") or []))
    mean_peak = statistics.fmean(peaks)
    sd_peak = statistics.pstdev(peaks) if len(peaks) > 1 else 0.0
    out = {"sweeps": len(readings), "blank_peak_ua": round(mean_peak, 4),
           "blank_sd_ua": round(sd_peak, 4), "noise_ua": round(statistics.median(noise), 4),
           "max_current_ua": round(max_abs, 3), "full_scale_ua": full_scale_ua}
    # A real sample must beat the blank by 3 SD (at least 3 x the noise).
    out["limit_ua"] = round(mean_peak + 3 * max(sd_peak, out["noise_ua"]), 4)
    if max_abs >= SATURATION_FRACTION * full_scale_ua:
        out.update(verdict="FAIL", reason="current at full scale with no sample: electrodes "
                   "shorted (check tape or wires touching them)")
    elif mean_peak >= LEAK_FRACTION * full_scale_ua:
        out.update(verdict="FAIL", reason="large current with no sample: leakage between "
                   "electrodes or a wet/contaminated probe")
    elif mean_peak > 3 * out["noise_ua"] and sd_peak > UNSTABLE_RSD * mean_peak:
        out.update(verdict="WARN", reason="blank changes a lot between sweeps: loose "
                   "connection or probe moving")
    else:
        out.update(verdict="PASS", reason="no short, stable blank. Next: standard solution "
                   "test to prove the electrode responds")
    return out


def save_blank(result: dict, path: str) -> None:
    """Keep the blank level, so scans can say when a reading is only blank."""
    if result.get("verdict") not in ("PASS", "WARN"):
        return
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({**result, "time": time.strftime("%Y-%m-%d %H:%M")}, f, indent=1)


def load_blank(path: str) -> dict | None:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None
