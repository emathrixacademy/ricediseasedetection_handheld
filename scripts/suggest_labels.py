#!/usr/bin/env python3
"""suggest_labels.py -- the model's guess for every farm photo, for faster labelling.

Runs the scanner's RGB model (pi5/models/rgb_model.onnx, each photo also seen
mirrored) on the local farm photos and:

* writes training/dataset/farm/suggestions.csv (file, suggested, confidence,
  second guess) -- used by training/train_farm.py --pseudo;
* sends the guesses at or above --min to the site's /label page, where the
  suggested button is outlined and Enter accepts it.

A suggestion is not a label. The model only knows five classes and has not
yet seen this farm, so a person must still look at each photo: Enter when
they agree, another button when not. Labels a person accepted are recorded
with what was suggested, so it can be checked later how often suggestions
were simply accepted.

    PowerShell:  $env:LABEL_USER = "..."; $env:LABEL_PASSWORD = "..."
    python scripts/suggest_labels.py
    python scripts/suggest_labels.py --no-upload        # CSV only
"""
import argparse
import csv
import json
import os
import sys
import urllib.error
import urllib.request

import numpy as np
from PIL import Image, ImageOps

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from upload_farm_photos import DEFAULT_DIR, SITE, site_name  # noqa: E402

OUT = os.path.join(ROOT, "training", "dataset", "farm", "suggestions.csv")


def main():
    from pi5.ai.rgb_classifier import RGBClassifier

    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dir", action="append", help=f"photo folder (default {DEFAULT_DIR})")
    ap.add_argument("--model", default=os.path.join(ROOT, "pi5", "models", "rgb_model.onnx"))
    ap.add_argument("--min", type=float, default=0.6,
                    help="only suggest on the site at or above this confidence")
    ap.add_argument("--site", default=SITE)
    ap.add_argument("--no-upload", action="store_true")
    a = ap.parse_args()

    clf = RGBClassifier(a.model)
    if clf.mock:
        sys.exit(f"no usable model at {a.model}")
    names = clf.model.class_names
    rows, upload = [], {}
    for d in a.dir or [DEFAULT_DIR]:
        files = sorted(f for f in os.listdir(d) if f.lower().endswith((".jpg", ".jpeg", ".png")))
        for n, f in enumerate(files, 1):
            img = ImageOps.exif_transpose(Image.open(os.path.join(d, f))).convert("RGB")
            img.thumbnail((512, 512), Image.LANCZOS)
            x = np.asarray(img)
            p = (clf._model_probs(x) + clf._model_probs(np.ascontiguousarray(x[:, ::-1]))) / 2
            top = np.argsort(p)[::-1]
            name = site_name(f)
            rows.append({"file": name, "original": f, "suggested": names[top[0]],
                         "confidence": round(float(p[top[0]]), 4),
                         "second": names[top[1]], "second_confidence": round(float(p[top[1]]), 4)})
            if p[top[0]] >= a.min:
                upload[name] = {"label": names[top[0]], "confidence": float(p[top[0]])}
            if n % 50 == 0:
                print(f"  {n}/{len(files)}", flush=True)

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(f"{len(rows)} photos -> {OUT}")
    counts = {}
    for r in rows:
        counts[r["suggested"]] = counts.get(r["suggested"], 0) + 1
    print("model's guesses:", counts)
    conf = np.array([r["confidence"] for r in rows])
    print(f"confidence: median {np.median(conf):.2f}; >= {a.min}: {len(upload)}; "
          f">= 0.95: {(conf >= 0.95).sum()}")

    if a.no_upload:
        return
    password = os.environ.get("LABEL_PASSWORD")
    if not password:
        sys.exit("set LABEL_PASSWORD to send the suggestions to the site (or use --no-upload)")
    req = urllib.request.Request(f"{a.site.rstrip('/')}/label/suggestions",
                                 data=json.dumps(upload).encode(), method="POST",
                                 headers={"X-Label-Password": password,
                                          "Content-Type": "application/json"})
    try:
        print("site:", urllib.request.urlopen(req, timeout=60).read().decode())
    except urllib.error.HTTPError as e:
        sys.exit(f"upload failed: {e.code} {e.read().decode(errors='replace')}")


if __name__ == "__main__":
    main()
