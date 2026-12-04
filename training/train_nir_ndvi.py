"""Train the scanner's NIR model on NDVI maps: healthy vs diseased.

The NIR model reads an NDVI map (near-infrared vs visible), not a raw frame:
the scanner computes it from the NoIR camera (pi5/ai/nir_classifier.ndvi_map)
and the model sees it as one channel, scaled 0..1 per image.

Data: the AniMonitor dataset (dianeq, Hugging Face, 2025; CC BY-NC 4.0, so
for non-commercial research only): 593 Raspberry Pi NoIR rice-leaf images,
labelled healthy or diseased, published as false-colour NDVI pictures (jet
colour scale). The colours are turned back into NDVI values by matching each
pixel to the nearest jet colour.

Honest test: whole capture days are kept apart. Training uses the earlier
days; the test is 1 April 2025, a session the model never saw, with both
classes. Validation is a group-wise 15 % of the training days.

The model is a stand-in: another camera, another filter and another NDVI
scaling than the scanner's. Retrain on the scanner's own NoIR captures
(converted with the same ndvi_map) before relying on it.

    python training/train_nir_ndvi.py --export
"""

import argparse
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

CLASSES = ["diseased", "healthy"]          # alphabetical, as saved with the model
DATA = os.path.join(HERE, "dataset", "public", "animonitor", "raw", "AniMonitor Dataset")
CACHE = os.path.join(HERE, "dataset", "public", "animonitor", "ndvi")
TEST_DAY = "20250401"
DATASET = {
    "name": "AniMonitor False NDVI Dataset: Multispectral Rice Leaf Images (Raspberry Pi)",
    "author": "dianeq (Hugging Face), 2025",
    "licence": "CC BY-NC 4.0 (non-commercial research only)",
    "source": "https://huggingface.co/datasets/dianeq/AniMonitor_False_NDVI_Dataset_Multispectral_Rice_Leaf_Images_RPi",
    "note": "Raspberry Pi NoIR rice-leaf images as false-colour NDVI (jet), 256 x 256; "
            "labels healthy / diseased only; no description published.",
}
SIZE = 224
MEAN, STD = 0.45, 0.225                    # pi5/config.NIR_NORM_MEAN / NIR_NORM_STD


def jet_to_value(rgb):
    """Invert the jet colour scale: each pixel -> 0..1 (nearest of 256 jet colours)."""
    from matplotlib import colormaps

    lut = (colormaps["jet"](np.linspace(0, 1, 256))[:, :3] * 255).astype(np.float32)
    px = rgb.reshape(-1, 3).astype(np.float32)
    out = np.empty(len(px), dtype=np.uint8)
    for i in range(0, len(px), 65536):
        d = ((px[i:i + 65536, None, :] - lut[None, :, :]) ** 2).sum(-1)
        out[i:i + 65536] = d.argmin(1)
    return out.reshape(rgb.shape[:2])


def ndvi_images():
    """[(cached grey NDVI png, class index, day)], converting once."""
    items = []
    for ci, cls in enumerate(CLASSES):
        src = os.path.join(DATA, cls)
        dst = os.path.join(CACHE, cls)
        os.makedirs(dst, exist_ok=True)
        for f in sorted(os.listdir(src)):
            target = os.path.join(dst, f)
            if not os.path.exists(target):
                v = jet_to_value(np.asarray(Image.open(os.path.join(src, f)).convert("RGB")))
                Image.fromarray(v).save(target)
            items.append((target, ci, f.split("_")[2]))
    return items


def to_tensor(img, train, rng):
    """Grey NDVI image -> 1 x 224 x 224, scaled 0..1 per image, then normalised."""
    import torch

    a = np.asarray(img.resize((SIZE, SIZE), Image.BILINEAR), dtype=np.float32)
    if train:                                   # flips, small shifts and contrast changes
        if rng.random() < 0.5:
            a = a[:, ::-1]
        if rng.random() < 0.5:
            a = a[::-1, :]
        dy, dx = rng.randint(-16, 16), rng.randint(-16, 16)
        a = np.roll(np.roll(a, dy, 0), dx, 1)
        a = a * rng.uniform(0.85, 1.15) + rng.uniform(-10, 10)
    lo, hi = np.percentile(a, 1), np.percentile(a, 99)
    a = np.clip((a - lo) / max(hi - lo, 1e-6), 0, 1)
    return torch.from_numpy(((a - MEAN) / STD)[None].copy().astype(np.float32))


def batches(items, train, rng, bs=32):
    import torch

    order = list(range(len(items)))
    if train:
        rng.shuffle(order)
    for i in range(0, len(order), bs):
        chunk = [items[j] for j in order[i:i + bs]]
        x = torch.stack([to_tensor(Image.open(p), train, rng) for p, _, _ in chunk])
        y = torch.tensor([c for _, c, _ in chunk])
        yield x, y


def evaluate(model, items, rng):
    import torch

    model.eval()
    cm = np.zeros((2, 2), dtype=int)
    with torch.no_grad():
        for x, y in batches(items, False, rng, 64):
            for a, b in zip(y.numpy(), model(x).argmax(1).numpy()):
                cm[a, b] += 1
    return float(np.trace(cm) / max(cm.sum(), 1)), cm


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--epochs", type=int, default=12)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--run", default=os.path.join(ROOT, "runs", "nir_ndvi_v1"))
    ap.add_argument("--export", action="store_true",
                    help="write pi5/models/nir_model.onnx (+ classes.json)")
    args = ap.parse_args()

    import torch
    import torch.nn as nn

    torch.manual_seed(args.seed)
    rng = random.Random(args.seed)
    items = ndvi_images()
    test = [it for it in items if it[2] == TEST_DAY]
    pool = [it for it in items if it[2] != TEST_DAY]
    # Validation: whole one-minute bursts of the training days, so near-identical frames
    # never sit in both training and validation.
    burst = {it[0]: (it[2], os.path.basename(it[0]).split("_")[3][:4]) for it in pool}
    keys = sorted(set(burst.values()))
    rng.shuffle(keys)
    val_keys = set(keys[: max(1, len(keys) * 15 // 100)])
    val = [it for it in pool if burst[it[0]] in val_keys]
    train = [it for it in pool if burst[it[0]] not in val_keys]
    count = lambda xs: {c: sum(1 for it in xs if it[1] == i) for i, c in enumerate(CLASSES)}
    split = {"train": count(train), "val": count(val), "test": count(test),
             "test_day": TEST_DAY, "train_days": sorted({it[2] for it in pool})}
    print(f"[split] {split}", flush=True)

    model = build_model("mobilenet_v3_small", len(CLASSES), in_channels=1)
    counts = np.bincount([c for _, c, _ in train], minlength=2)
    loss_fn = nn.CrossEntropyLoss(weight=torch.tensor(counts.sum() / (2 * counts), dtype=torch.float32))
    opt = torch.optim.AdamW(model.parameters(), lr=1e-3, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, args.epochs)
    best, path = -1.0, os.path.join(args.run, "model.pt")
    os.makedirs(args.run, exist_ok=True)
    for ep in range(args.epochs):
        model.train()
        for x, y in batches(train, True, rng):
            opt.zero_grad()
            loss_fn(model(x), y).backward()
            opt.step()
        sched.step()
        acc, _ = evaluate(model, val, rng)
        print(f"[train] epoch {ep + 1}/{args.epochs}: validation accuracy {acc:.3f}", flush=True)
        if acc >= best:
            best = acc
            torch.save({"model_state": model.state_dict(), "backbone": "mobilenet_v3_small",
                        "num_classes": 2, "in_channels": 1, "class_names": CLASSES,
                        "input": "ndvi_map", "val_accuracy": acc, "epoch": ep + 1}, path)
    model.load_state_dict(torch.load(path, weights_only=False)["model_state"])
    acc, cm = evaluate(model, test, rng)
    recall = {c: round(float(cm[i, i] / max(cm[i].sum(), 1)), 3) for i, c in enumerate(CLASSES)}
    print(f"[test] {TEST_DAY} (unseen day): accuracy {acc:.3f}; recall {recall}; confusion {cm.tolist()}",
          flush=True)

    report = {"dataset": DATASET, "split": split, "val_accuracy": round(best, 4),
              "test": {"day": TEST_DAY, "accuracy": round(acc, 4), "recall": recall,
                       "confusion": cm.tolist(), "classes": CLASSES},
              "model": "MobileNetV3-Small, ImageNet start, 1-channel NDVI input, "
                       f"{args.epochs} epochs"}
    with open(os.path.join(args.run, "report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    site = os.path.join(ROOT, "deploy", "site", "samples", "nir_report.json")
    with open(site, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    if args.export:
        from export_onnx import export

        dst = os.path.join(ROOT, "pi5", "models", "nir_model.onnx")
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        export(path, dst)


if __name__ == "__main__":
    main()
