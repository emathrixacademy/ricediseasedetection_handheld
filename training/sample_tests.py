"""Sample tests on real public photos: train, test on unseen photos, publish 10 samples.

What this does, step by step:

1. Reads the Paddy Doctor photos (Petchiammal et al., 2022; field photos of
   paddy in Tamil Nadu, India) for the three scanner classes that have public
   data: healthy ("normal"), rice blast ("blast") and bacterial leaf blight.
   Extract them first (see --help) into <data>/<class>/*.jpg.
2. Groups near-duplicate photos (difference hash, Hamming distance <= 6):
   repeated shots of one leaf stay together, so a leaf is never in both
   training and test.
3. Splits the groups 70 / 15 / 15 per class (utils.split_dataset.assign_groups).
4. Trains the scanner's RGB model (train_rgb.build_model: MobileNetV3-Small,
   ImageNet start, the training augmentations) with class-weighted loss.
5. Tests on the test photos only: accuracy, per-class recall and precision,
   confusion matrix.
6. Picks 10 test photos by rule, not by result: classes in turn, groups in
   turn, from the middle of each class's sorted list. The pick never looks at
   the model's answer.
7. For each sample: the model's probabilities, a violet-to-yellow VARI map
   (a vegetation index from the photo's own colours) with the measured plant
   outline and the most stressed spot, colour measurements, the reading
   (fixed rules below) and the recommendation the scanner would show.

Outputs (default deploy/site/samples): samples.json, sample_NN_rgb.jpg,
sample_NN_index.png. The trained model goes to runs/paddy_v1/ (and with
--export, pi5/models/rgb_model.onnx plus its class-order file).

This is a stand-in for the scanner's model: colour photos only, from another
camera and another country. NIR and biosensor readings do not exist for these
photos. Retrain on the scanner's own captures for real results.

    python training/sample_tests.py --data training/dataset/public/paddy_doctor/images
"""

import argparse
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

from train_rgb import build_model, build_transforms  # noqa: E402
from utils.split_dataset import assign_groups  # noqa: E402

CLASSES = ["bacterial_leaf_blight", "healthy", "rice_blast"]   # ImageFolder order
LABELS = {"healthy": "Healthy", "rice_blast": "Rice blast",
          "bacterial_leaf_blight": "Bacterial leaf blight"}
DATASET = {
    "name": "Paddy Doctor: A Visual Image Dataset for Automated Paddy Disease "
            "Classification and Benchmarking",
    "citation": "Petchiammal A, Briskline Kiruba S, Murugan D, Pandarasamy Arjunan (2022). "
                "IEEE Dataport. https://dx.doi.org/10.21227/hz4v-af08",
    "source": "https://huggingface.co/datasets/Project-AgML/paddy_disease_classification",
    "classes_used": {"normal": "healthy", "blast": "rice_blast",
                     "bacterial_leaf_blight": "bacterial_leaf_blight"},
    "note": "Smartphone photos of paddy in the field, Tamil Nadu, India, 480 x 640. "
            "Labels are the dataset authors'.",
}
SAMPLE_COUNT = 10
SURE_ABOVE = 0.9          # reading wording only
SPOT_EVEN, SPOT_MILD = 0.15, 0.35   # VARI drop at the spot: wording only, not agronomic
DUP_HAMMING = 6           # near-duplicate threshold, difference hash bits
# Colour cut-offs for the reading: descriptive, NOT agronomic thresholds.
YB_LOW, YB_HIGH = 0.10, 0.30


# --------------------------------------------------------------------------------------------
# Data


def dhash(path, size=8):
    im = Image.open(path).convert("L").resize((size + 1, size), Image.BILINEAR)
    a = np.asarray(im, dtype=np.int16)
    return np.packbits((a[:, 1:] > a[:, :-1]).ravel())


def group_near_duplicates(paths):
    """Union-find over photos whose difference hashes differ in <= DUP_HAMMING bits."""
    hashes = np.stack([dhash(p) for p in paths])
    bits = np.unpackbits(hashes, axis=1).astype(np.uint8)
    parent = list(range(len(paths)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(paths)):
        d = np.count_nonzero(bits[i + 1:] != bits[i], axis=1)
        for j in np.nonzero(d <= DUP_HAMMING)[0] + i + 1:
            parent[find(i)] = find(int(j))
    groups = {}
    for i, p in enumerate(paths):
        groups.setdefault(find(i), []).append(p)
    return list(groups.values())


def split(data_dir, seed):
    rng = random.Random(seed)
    out = {"train": [], "val": [], "test": []}
    info = {}
    for ci, cls in enumerate(CLASSES):
        paths = sorted(os.path.join(data_dir, cls, f) for f in os.listdir(os.path.join(data_dir, cls)))
        groups = group_near_duplicates(paths)
        named = {f"{cls}-g{k:04d}": g for k, g in enumerate(sorted(groups, key=lambda g: g[0]))}
        parts = assign_groups(named, (0.70, 0.15, 0.15), rng)
        gid = {p: g for g, ps in named.items() for p in ps}
        for subset, files in parts.items():
            out[subset] += [(f, ci, gid[f]) for f in sorted(files)]
        info[cls] = {"photos": len(paths), "groups": len(groups),
                     **{k: len(v) for k, v in parts.items()}}
        print(f"[split] {cls}: {info[cls]}")
    return out, info


class Photos:
    def __init__(self, items, tf):
        self.items, self.tf = items, tf

    def __len__(self):
        return len(self.items)

    def __getitem__(self, i):
        path, label, _ = self.items[i]
        return self.tf(Image.open(path).convert("RGB")), label


# --------------------------------------------------------------------------------------------
# Model


def train(items, epochs, seed, out_path):
    import torch
    import torch.nn as nn

    torch.manual_seed(seed)
    tr_tf, va_tf = build_transforms(224, 3)
    tr = torch.utils.data.DataLoader(Photos(items["train"], tr_tf), batch_size=32, shuffle=True,
                                     num_workers=4, persistent_workers=True)
    va = torch.utils.data.DataLoader(Photos(items["val"], va_tf), batch_size=64, num_workers=4)
    model = build_model("mobilenet_v3_small", len(CLASSES), 3)
    counts = np.bincount([c for _, c, _ in items["train"]], minlength=len(CLASSES))
    weights = torch.tensor(counts.sum() / (len(CLASSES) * counts), dtype=torch.float32)
    loss_fn = nn.CrossEntropyLoss(weight=weights)
    opt = torch.optim.AdamW(model.parameters(), lr=1e-3, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, epochs)
    best, best_state = -1.0, None
    for ep in range(epochs):
        model.train()
        for x, y in tr:
            opt.zero_grad()
            loss_fn(model(x), y).backward()
            opt.step()
        sched.step()
        acc = evaluate(model, va)["accuracy"]
        print(f"[train] epoch {ep + 1}/{epochs}: validation accuracy {acc:.3f}", flush=True)
        if acc > best:
            # Saved at every improvement, so an interrupted run keeps its best model.
            best, best_state = acc, {k: v.clone() for k, v in model.state_dict().items()}
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            torch.save({"model_state": best_state, "backbone": "mobilenet_v3_small",
                        "num_classes": len(CLASSES), "in_channels": 3, "class_names": CLASSES,
                        "val_accuracy": best, "epoch": ep + 1}, out_path)
    model.load_state_dict(best_state)
    return model


def evaluate(model, loader):
    import torch

    model.eval()
    ys, ps = [], []
    with torch.no_grad():
        for x, y in loader:
            ps.append(model(x).argmax(1).numpy())
            ys.append(y.numpy())
    y, p = np.concatenate(ys), np.concatenate(ps)
    cm = np.zeros((len(CLASSES), len(CLASSES)), dtype=int)
    for a, b in zip(y, p):
        cm[a, b] += 1
    return {"accuracy": float((y == p).mean()), "confusion": cm.tolist()}


# --------------------------------------------------------------------------------------------
# Per-sample analysis


def predict(model, x):
    import torch

    model.eval()
    with torch.no_grad():
        return torch.softmax(model(x), 1)[0].numpy()


def colour_stats(img):
    """Share of plant pixels, and of those the share that is yellow/brown."""
    hsv = np.asarray(img.convert("HSV"), dtype=np.float32) / 255.0
    h, s, v = hsv[..., 0] * 360, hsv[..., 1], hsv[..., 2]
    green = (h >= 60) & (h <= 170) & (s > 0.18) & (v > 0.15)
    yb = (h >= 15) & (h < 60) & (s > 0.25) & (v > 0.2)
    plant = green | yb
    n = plant.sum()
    return {"plant_cover_pct": round(100 * float(plant.mean()), 1),
            "yellow_brown_pct": round(100 * float(yb.sum() / n), 1) if n else 0.0}


VARI_LOW, VARI_HIGH = -0.3, 0.5     # colour scale range of the index map


def vari_map(img):
    """VARI = (G - R) / (G + R - B), a vegetation index from visible colours only.

    High on healthy green tissue, low on yellow, brown or grey lesions. The
    public photos have no near-infrared band; the scanner's NoIR camera gives
    true NDVI instead.
    """
    a = np.asarray(img, dtype=np.float32) / 255.0
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    den = g + r - b
    ok = np.abs(den) > 0.05
    v = np.where(ok, (g - r) / np.where(ok, den, 1.0), 0.0)
    return np.clip(v, -1, 1)


def plant_mask(img):
    """The plant tissue to measure: green or yellow/brown, largest regions, edges trimmed."""
    from scipy import ndimage

    hsv = np.asarray(img.convert("HSV"), dtype=np.float32) / 255.0
    h, s, v = hsv[..., 0] * 360, hsv[..., 1], hsv[..., 2]
    m = (h >= 15) & (h <= 170) & (s > 0.18) & (v > 0.15)
    m = ndimage.binary_opening(m, iterations=2)
    lab, n = ndimage.label(m)
    if n:
        sizes = ndimage.sum(m, lab, range(1, n + 1))
        keep = np.nonzero(sizes >= max(sizes.max() * 0.15, 400))[0] + 1
        m = np.isin(lab, keep)
    m = ndimage.binary_fill_holes(m)
    m = ndimage.binary_erosion(m, iterations=3)        # trim the edge pixels
    border = np.zeros_like(m)
    border[8:-8, 8:-8] = True                          # ignore the frame border
    return m & border


def index_image(img):
    """Violet-to-yellow (inferno) VARI map with the measured outline and the most stressed spot.

    Returns (image, stats). The spot is the lowest 5 x 5 average of VARI inside
    the measured plant area.
    """
    from matplotlib import colormaps
    from scipy import ndimage

    v = vari_map(img)
    mask = plant_mask(img)
    norm = np.clip((v - VARI_LOW) / (VARI_HIGH - VARI_LOW), 0, 1)
    rgb = (colormaps["inferno"](norm)[..., :3] * 255).astype(np.uint8)
    edge = mask & ~ndimage.binary_erosion(mask, iterations=1)
    rgb[edge] = (255, 255, 255)
    stats = {"measured_area_pct": round(100 * float(mask.mean()), 1)}
    if mask.sum() >= 200:
        avg = ndimage.uniform_filter(v, size=5)
        inner = ndimage.binary_erosion(mask, iterations=3)
        cand = np.where(inner if inner.any() else mask, avg, np.inf)
        y, x = np.unravel_index(int(np.argmin(cand)), cand.shape)
        mean = float(v[mask].mean())
        spot = float(avg[y, x])
        h, w = mask.shape
        for d in range(-7, 8):                         # green cross
            for t in (-1, 0, 1):
                if 0 <= y + t < h and 0 <= x + d < w:
                    rgb[y + t, x + d] = (40, 255, 60)
                if 0 <= y + d < h and 0 <= x + t < w:
                    rgb[y + d, x + t] = (40, 255, 60)
        stats.update({"vari_mean": round(mean, 3), "vari_spot": round(spot, 3),
                      "spot_xy": [int(x), int(y)], "spot_drop": round(mean - spot, 3)})
    return Image.fromarray(rgb), stats


def reading(truth, pred, conf, colour, index, min_conf):
    t, p = LABELS[truth], LABELS[pred]
    sure = " and was sure" if conf >= SURE_ABOVE else ""
    if pred == truth:
        first = f"The model recognised this {t.lower()} leaf{sure}."
    else:
        first = f"The model put this {t.lower()} leaf with its {p.lower()} photos."
    if conf < min_conf:
        first += (f" It was unsure ({conf:.0%}): the scanner would show \"Uncertain result\" "
                  f"rather than advice.")
    yb = colour["yellow_brown_pct"]
    tissue = ("mostly green" if yb < 100 * YB_LOW else
              "partly yellow or brown" if yb < 100 * YB_HIGH else "largely yellow or brown")
    out = f"{first} The plant tissue is {tissue} ({yb:.0f}% of plant pixels)"
    drop = index.get("spot_drop")
    if drop is None:
        return out + "; too little plant tissue in view to measure the index."
    patch = ("the index is fairly even across the plants" if drop < SPOT_EVEN else
             "there is a mildly darker or discoloured spot (green +)" if drop < SPOT_MILD else
             "there is a distinctly darker or discoloured spot (green +)")
    patch += ("" if drop < SPOT_EVEN else
              ", which in a field photo can be a lesion, a shadow or soil between the leaves")
    return f"{out}; {patch}."


def choose_samples(test_items, count):
    """Classes in turn, groups in turn, from the middle of each class's sorted list.

    Looks only at file names and groups, never at the model's answer.
    """
    by_class = {c: {} for c in range(len(CLASSES))}
    for path, c, g in sorted(test_items):
        by_class[c].setdefault(g, []).append(path)
    queues = {}
    for c, groups in by_class.items():
        names = sorted(groups)
        mid = len(names) // 2
        queues[c] = [(groups[g][len(groups[g]) // 2], c, g) for g in names[mid:] + names[:mid]]
    picks, order = [], [CLASSES.index(k) for k in ("healthy", "rice_blast", "bacterial_leaf_blight")]
    while len(picks) < count and any(queues.values()):
        for c in order:
            if queues[c] and len(picks) < count:
                picks.append(queues[c].pop(0))
    return picks


# --------------------------------------------------------------------------------------------


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data", default=os.path.join(HERE, "dataset", "public", "paddy_doctor", "images"))
    ap.add_argument("--out", default=os.path.join(ROOT, "deploy", "site", "samples"))
    ap.add_argument("--run", default=os.path.join(ROOT, "runs", "paddy_v1"))
    ap.add_argument("--epochs", type=int, default=8)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--reuse-model", action="store_true")
    ap.add_argument("--export", action="store_true",
                    help="also write pi5/models/rgb_model.onnx (+ classes.json)")
    args = ap.parse_args()

    import torch

    torch.set_num_threads(max(1, os.cpu_count() or 1))
    items, split_info = split(args.data, args.seed)
    model_path = os.path.join(args.run, "model.pt")
    if args.reuse_model and os.path.exists(model_path):
        ck = torch.load(model_path, map_location="cpu", weights_only=False)
        model = build_model("mobilenet_v3_small", len(CLASSES), 3)
        model.load_state_dict(ck["model_state"])
        print(f"[model] reusing {model_path}")
    else:
        model = train(items, args.epochs, args.seed, model_path)

    _, va_tf = build_transforms(224, 3)
    test_loader = torch.utils.data.DataLoader(Photos(items["test"], va_tf), batch_size=64, num_workers=4)
    metrics = evaluate(model, test_loader)
    cm = np.array(metrics["confusion"])
    per_class = {c: {"recall": round(float(cm[i, i] / max(cm[i].sum(), 1)), 3),
                     "precision": round(float(cm[i, i] / max(cm[:, i].sum(), 1)), 3),
                     "test_photos": int(cm[i].sum())} for i, c in enumerate(CLASSES)}
    print(f"[test] accuracy {metrics['accuracy']:.3f} on {cm.sum()} unseen photos; {per_class}")

    with open(os.path.join(ROOT, "pi5", "advisory.json"), encoding="utf-8") as f:
        advisory = json.load(f)
    min_conf = float(advisory.get("min_confidence", 0.5))

    os.makedirs(args.out, exist_ok=True)
    samples = []
    for n, (path, c, group) in enumerate(choose_samples(items["test"], SAMPLE_COUNT), 1):
        img = Image.open(path).convert("RGB")
        probs = predict(model, va_tf(img)[None])
        pi = int(probs.argmax())
        truth, pred, conf = CLASSES[c], CLASSES[pi], float(probs[pi])
        colour = colour_stats(img)
        small = img.resize((360, 480), Image.LANCZOS)
        small.save(os.path.join(args.out, f"sample_{n:02d}_rgb.jpg"), quality=86)
        idx_img, index = index_image(small)
        idx_img.save(os.path.join(args.out, f"sample_{n:02d}_index.png"), optimize=True)
        adv_entry = advisory["uncertain"] if conf < min_conf else advisory["classes"][pred]
        samples.append({
            "n": n, "source_file": os.path.basename(path), "group": group,
            "dataset_label": truth, "predicted": pred, "confidence": round(conf, 4),
            "probabilities": {CLASSES[i]: round(float(p), 4) for i, p in enumerate(probs)},
            "correct": pred == truth, "colour": colour, "index": index,
            "reading": reading(truth, pred, conf, colour, index, min_conf),
            "advice": {"title": adv_entry["title"], "actions": [a["screen"] for a in adv_entry["actions"]],
                       "uncertain": conf < min_conf, "reviewed": bool(advisory.get("reviewed"))},
        })
        print(f"[sample {n:02d}] {truth} -> {pred} {conf:.2f}")

    result = {
        "created": datetime.date.today().isoformat(),
        "dataset": DATASET, "split": split_info,
        "model": {"architecture": "MobileNetV3-Small, ImageNet start, scanner training "
                                  "augmentations, class-weighted loss",
                  "classes": CLASSES, "epochs": args.epochs, "input": "RGB 224 x 224"},
        "test": {"accuracy": round(metrics["accuracy"], 4), "photos": int(cm.sum()),
                 "confusion": metrics["confusion"], "per_class": per_class},
        "min_confidence": min_conf,
        "samples": samples,
    }
    with open(os.path.join(args.out, "samples.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
    print(f"[done] {len(samples)} samples, {sum(s['correct'] for s in samples)} match the label; "
          f"wrote {args.out}")

    if args.export:
        sys.path.insert(0, HERE)
        from export_onnx import export

        dst = os.path.join(ROOT, "pi5", "models", "rgb_model.onnx")
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        export(model_path, dst)


if __name__ == "__main__":
    main()
