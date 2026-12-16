"""Train the NIR model on the scanner's OWN NoIR captures.

The earlier NIR model (train_nir_ndvi.py, AniMonitor data: another camera,
filter and NDVI scaling) was rejected at 52 % on its honest test. The fix is
data from this scanner's NoIR camera, labelled with the plant's confirmed
condition:

    bash scripts/pull_scans.sh                       # captures + scan log from the Pi
    python scripts/label_photos.py --dir training/dataset/device/images --suffix _rgb.png
    python training/train_nir_device.py              # train, test, report
    python training/train_nir_device.py --export     # install if it passes

The label is given on the RGB photo of a scan (easier to judge); the NIR
frame of the same scan gets it. Input is exactly what the Pi feeds the model
(pi5/ai/nir_classifier.NIRClassifier.preprocess), so training and scanner
never differ. Scans taken within BURST_SECONDS of each other are one plant
and stay in one subset (60 / 20 / 20 per class).

Export gate: the model is installed only if its test accuracy beats always
guessing the commonest class by at least MIN_GAIN, on at least MIN_TEST test
scans (override --force). Otherwise the scanner keeps using NDVI alone.
"""

import argparse
import csv
import datetime
import json
import os
import random
import sys

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)

from train_rgb import build_model  # noqa: E402
from utils.split_dataset import assign_groups  # noqa: E402
from pi5.ai.nir_classifier import NIRClassifier  # noqa: E402
from pi5.config import CLASSES as SCANNER_CLASSES  # noqa: E402

DEVICE = os.path.join(HERE, "dataset", "device")
BURST_SECONDS = 120
MIN_PER_CLASS = 10
MIN_TEST = 20
MIN_GAIN = 0.10


def load_items(device_dir):
    """[(nir path, class name, time)] for labelled scans that have a NoIR frame."""
    lab_path = os.path.join(device_dir, "images", "labels.csv")
    if not os.path.isfile(lab_path):
        raise SystemExit(f"no labels at {lab_path}: run scripts/label_photos.py "
                         f"--dir {device_dir}/images --suffix _rgb.png first")
    labels = {}
    with open(lab_path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            parts = r["file"].split("_")
            if len(parts) >= 3 and r.get("label") in SCANNER_CLASSES:
                labels[parts[1]] = (r["label"], int(parts[0]))
    items = []
    for scan_id, (cls, t) in labels.items():
        p = os.path.join(device_dir, "images", f"{t}_{scan_id}_nir.png")
        if os.path.isfile(p):
            items.append((p, cls, t))
    return items


def bursts(items):
    """Group scans taken within BURST_SECONDS of the previous one."""
    groups, cur, last = [], [], None
    for it in sorted(items, key=lambda x: x[2]):
        if last is not None and it[2] - last > BURST_SECONDS:
            groups.append(cur)
            cur = []
        cur.append(it)
        last = it[2]
    if cur:
        groups.append(cur)
    return groups


def split(items, seed):
    by_class = {}
    for it in items:
        by_class.setdefault(it[1], []).append(it)
    classes = sorted(c for c, v in by_class.items() if len(v) >= MIN_PER_CLASS)
    dropped = {c: len(v) for c, v in by_class.items() if c not in classes}
    if dropped:
        print(f"[nir] too few scans (< {MIN_PER_CLASS}), left out: {dropped}")
    rng = random.Random(seed)
    out = {"train": [], "val": [], "test": []}
    for c in classes:
        named = {f"{c}-g{k}": [it[0] for it in g] for k, g in enumerate(bursts(by_class[c]))}
        parts = (assign_groups(named, (0.6, 0.2, 0.2), rng) if len(named) >= 3
                 else {"train": [p for g in named.values() for p in g], "val": [], "test": []})
        for subset, files in parts.items():
            out[subset] += [(f, classes.index(c)) for f in files]
        print(f"[nir] {c}: {len(by_class[c])} scans, {len(named)} groups, "
              f"{ {k: len(v) for k, v in parts.items()} }")
    return out, classes


def tensors(items, pre):
    import torch

    if not items:
        return torch.zeros((0, 1, 224, 224)), torch.zeros((0,), dtype=torch.long)
    x = np.concatenate([pre(np.asarray(Image.open(p).convert("RGB"))) for p, _ in items])
    return torch.from_numpy(x), torch.tensor([c for _, c in items])


def augment(x):
    import torch

    if torch.rand(1) < 0.5:
        x = x.flip(-1)
    if torch.rand(1) < 0.2:
        x = x.flip(-2)
    return x * (1 + 0.2 * (torch.rand(x.shape[0], 1, 1, 1) - 0.5)) + 0.2 * (torch.rand(x.shape[0], 1, 1, 1) - 0.5)


def accuracy(model, x, y):
    import torch

    if len(y) == 0:
        return float("nan"), []
    model.eval()
    with torch.no_grad():
        p = torch.cat([model(x[i:i + 64]).argmax(1) for i in range(0, len(x), 64)])
    return float((p == y).float().mean()), p.tolist()


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--device", default=DEVICE)
    ap.add_argument("--epochs", type=int, default=25)
    ap.add_argument("--lr", type=float, default=5e-4)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--run", default=os.path.join(ROOT, "runs", "nir_device_v1"))
    ap.add_argument("--export", action="store_true")
    ap.add_argument("--force", action="store_true", help="export even if the gate fails")
    a = ap.parse_args()

    import torch
    import torch.nn as nn

    torch.manual_seed(a.seed)
    items = load_items(a.device)
    print(f"[nir] {len(items)} labelled scans with a NoIR frame")
    data, classes = split(items, a.seed)
    if len(classes) < 2:
        raise SystemExit("need at least 2 classes with enough scans; keep scanning and labelling")

    pre = NIRClassifier.__new__(NIRClassifier).preprocess        # the Pi's own preprocessing
    xtr, ytr = tensors(data["train"], pre)
    xva, yva = tensors(data["val"], pre)
    xte, yte = tensors(data["test"], pre)

    model = build_model("mobilenet_v3_small", len(classes), in_channels=1)
    counts = np.bincount(ytr.numpy(), minlength=len(classes))
    loss_fn = nn.CrossEntropyLoss(weight=torch.tensor(counts.sum() / (len(classes) * np.maximum(counts, 1)),
                                                      dtype=torch.float32))
    opt = torch.optim.AdamW(model.parameters(), lr=a.lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, a.epochs)
    os.makedirs(a.run, exist_ok=True)
    ckpt, best = os.path.join(a.run, "model.pt"), -1.0
    sel_x, sel_y = (xva, yva) if len(yva) else (xtr, ytr)
    for ep in range(a.epochs):
        model.train()
        order = torch.randperm(len(ytr))
        for i in range(0, len(order), 32):
            idx = order[i:i + 32]
            opt.zero_grad()
            loss_fn(model(augment(xtr[idx])), ytr[idx]).backward()
            opt.step()
        sched.step()
        acc, _ = accuracy(model, sel_x, sel_y)
        print(f"[nir] epoch {ep + 1}/{a.epochs}: validation {acc:.3f}", flush=True)
        if acc > best:
            best = acc
            torch.save({"model_state": model.state_dict(), "backbone": "mobilenet_v3_small",
                        "num_classes": len(classes), "in_channels": 1, "class_names": classes,
                        "val_accuracy": acc, "epoch": ep + 1}, ckpt)
    model.load_state_dict(torch.load(ckpt, weights_only=False)["model_state"])

    test_acc, preds = accuracy(model, xte, yte)
    baseline = float(np.bincount(yte.numpy(), minlength=len(classes)).max() / max(len(yte), 1))
    cm = np.zeros((len(classes), len(classes)), int)
    for t, p in zip(yte.tolist(), preds):
        cm[t, p] += 1
    passed = len(yte) >= MIN_TEST and test_acc >= baseline + MIN_GAIN
    report = {"created": datetime.datetime.now().isoformat(timespec="seconds"),
              "classes": classes, "scans": len(items),
              "split": {k: len(v) for k, v in data.items()},
              "val_accuracy": round(best, 4), "test_accuracy": round(test_acc, 4),
              "test_baseline_commonest_class": round(baseline, 4), "confusion": cm.tolist(),
              "gate": {"min_test": MIN_TEST, "min_gain": MIN_GAIN, "passed": bool(passed)}}
    with open(os.path.join(a.run, "report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    print(f"[nir] test {test_acc:.3f} on {len(yte)} scans (always-commonest-class "
          f"{baseline:.3f}); gate {'PASSED' if passed else 'NOT passed'}")

    if a.export:
        if not (passed or a.force):
            raise SystemExit("NOT exported: the gate was not passed; the scanner keeps NDVI only")
        from export_onnx import export

        export(ckpt, os.path.join(ROOT, "pi5", "models", "nir_model.onnx"))
        print("[nir] installed pi5/models/nir_model.onnx; send it with scripts/deploy_models.sh")


if __name__ == "__main__":
    main()
