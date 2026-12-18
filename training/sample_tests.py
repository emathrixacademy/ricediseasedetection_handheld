"""Train the scanner's colour model on public rice photos, test it, publish 10 samples.

Two models, both the scanner's own (train_rgb.build_model: MobileNetV3-Small,
ImageNet start, the scanner's training augmentations, class-weighted loss):

A. Cross-dataset test (--holdout). Trained on the non-held-out sources only,
   then tested on every photo of the held-out sources: datasets from other
   fields, cameras and seasons that it never saw. This is the honest estimate
   of how the model does on a new field.
B. Combined model. Trained on all sources. Near-duplicate photos (difference
   hash, Hamming distance <= 6) are grouped, and whole groups are split
   70 / 15 / 15 per source and class, so one leaf is never in both training
   and test. This is the model the scanner uses (--export).

Each source and class is capped (--cap photos, by whole groups) so that no
single dataset dominates. Photos are resized once to at most 512 px into a
cache next to the datasets.

10 samples are then picked from model B's test photos by rule, not by result
(classes in turn, sources in turn within a class, groups in turn, from the
middle of each sorted list). For each: the model's probabilities, a
violet-to-yellow VARI map (a vegetation index from the photo's own colours)
with the measured plant outline and the most discoloured spot, colour
measurements, a reading from fixed rules, and the advice the scanner would
show.

Outputs: deploy/site/samples/ (samples.json, sample_NN_rgb.jpg,
sample_NN_index.png), runs/public_v2/ (models), and with --export
pi5/models/rgb_model.onnx plus its class-order file.

Colour photos only: the public datasets have no near-infrared image and no
biosensor reading. Fine-tune on the scanner's own captures (train_rgb.py
--init-from) for the final model.

    python training/sample_tests.py --holdout sethy_india,bangladesh --export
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

from train_rgb import build_model, build_transforms  # noqa: E402
from pi5.config import DISABLED_MODEL_CLASSES  # noqa: E402
from utils.split_dataset import assign_groups  # noqa: E402

# "other_nutrient_deficiency" is not a scanner class: phosphorus- and potassium-deficient
# photos from the nitrogen experiment, trained so the model must learn the nitrogen
# symptom, not the photo setting. The scanner ignores this output (as missing probability).
# Philippine-relevant conditions the camera can see and public photos exist for
# (docs/RETRAINING.md, "Classes"). Alphabetical = the model's output order.
CLASSES = sorted(["bacterial_leaf_blight", "bacterial_leaf_streak", "bacterial_panicle_blight",
                  "brown_spot", "healthy", "hispa", "leaf_folder", "leaf_scald",
                  "nitrogen_deficiency", "other_nutrient_deficiency", "rice_blast",
                  "stem_borer", "tungro"])
LABELS = {"healthy": "Healthy", "rice_blast": "Rice blast",
          "nitrogen_deficiency": "Nitrogen deficiency",
          "other_nutrient_deficiency": "Other nutrient deficiency (P or K)",
          "bacterial_leaf_blight": "Bacterial leaf blight",
          "bacterial_leaf_streak": "Bacterial leaf streak",
          "bacterial_panicle_blight": "Bacterial panicle blight (grain rot)",
          "brown_spot": "Brown spot", "tungro": "Tungro", "leaf_scald": "Leaf scald",
          "stem_borer": "Stem borer (dead heart)", "hispa": "Rice hispa",
          "leaf_folder": "Rice leaf folder"}
PUBLIC = os.path.join(HERE, "dataset", "public")
# Each source: <PUBLIC>/<key>/images/<class>/*.jpg, extracted from the parquet files.
SOURCES = {
    "paddy_doctor": {
        "name": "Paddy Doctor",
        "place": "Tamil Nadu, India",
        "note": "Smartphone photos of paddy in the field, 480 x 640.",
        "classes_used": {"normal": "healthy", "blast": "rice_blast",
                         "bacterial_leaf_blight": "bacterial_leaf_blight",
                         "bacterial_leaf_streak": "bacterial_leaf_streak",
                         "bacterial_panicle_blight": "bacterial_panicle_blight",
                         "brown_spot": "brown_spot", "tungro": "tungro",
                         "dead_heart": "stem_borer", "hispa": "hispa"},
        # not used: downy_mildew (rare in the Philippines)
        "citation": "Petchiammal A, Briskline Kiruba S, Murugan D, Pandarasamy Arjunan (2022). "
                    "Paddy Doctor: A Visual Image Dataset for Automated Paddy Disease "
                    "Classification and Benchmarking. IEEE Dataport, 18 Nov 2022. "
                    "doi:10.21227/hz4v-af08. Paper: CODS-COMAD 2023, "
                    "https://doi.org/10.1145/3570991.3570994",
        "licence": "CC BY 4.0 (stated on the IEEE Dataport page)",
        "source": "https://huggingface.co/datasets/Project-AgML/paddy_disease_classification",
    },
    "sethy_india": {
        "name": "Rice Leaf Disease Image Samples (Sethy)",
        "place": "Odisha, India",
        "note": "Field photos of single leaves, 300 x 300.",
        "classes_used": {"Bacterialblight": "bacterial_leaf_blight", "Blast": "rice_blast",
                         "Brownspot": "brown_spot", "Tungro": "tungro"},
        "citation": "Sethy PK, Barpanda NK, Rath AK, Behera SK (2020). Deep feature based rice "
                    "leaf disease identification using support vector machine. Computers and "
                    "Electronics in Agriculture 175:105527. Data: Mendeley Data, "
                    "doi:10.17632/fwcj7stb8r.2",
        "licence": "CC BY 4.0",
        "source": "https://huggingface.co/datasets/Project-AgML/rice_leaf_disease_classification_india",
    },
    "bangladesh": {
        "name": "Rice Leaf Disease and Pest Dataset",
        "place": "Bangladesh",
        "note": "Field photos, mostly square, up to 3472 px.",
        "classes_used": {"Healthy": "healthy", "Rice Blast": "rice_blast",
                         "Leaf Scald": "leaf_scald", "Rice Leaffolder": "leaf_folder",
                         "Rice Tungro": "tungro"},
        # not used: "Rice Stripes" (rice stripe virus, East Asia, not the Philippines),
        # "Insect" (no single insect), "Rice" (16 unexplained photos)
        "citation": "Hasan A, Layes TA, Afridi AS, Rifat SH, Nur FN, Moon NN (2025). A "
                    "comprehensive dataset of rice leaf images for disease detection using "
                    "machine learning. Data in Brief 111977. Data: Mendeley Data, "
                    "doi:10.17632/vwv3nry3wr.1",
        "licence": "CC BY 4.0",
        "source": "https://huggingface.co/datasets/Project-AgML/rice_disease_classification_bangladesh",
    },
    "kaggle_nutrient": {
        "name": "Nutrient Deficiency Symptoms in Rice",
        "place": "pot experiment, location not stated",
        "note": "Rice grown without nitrogen (phosphorus and potassium still given); "
                "single leaves photographed lengthwise, used as the centre square of each leaf; "
                "one experiment, one setting. Its phosphorus- and potassium-deficient photos are "
                "trained as a separate class the scanner never shows, so the model must learn "
                "the nitrogen symptom rather than the setting.",
        "classes_used": {"Nitrogen(N)": "nitrogen_deficiency",
                         "Phosphorus(P)": "other_nutrient_deficiency",
                         "Potassium(K)": "other_nutrient_deficiency"},
        "citation": "Raksarikon W (2021). Nutrient-Deficiency-Symptoms-in-Rice. Kaggle. "
                    "https://www.kaggle.com/datasets/guy007/nutrientdeficiencysymptomsinrice",
        "licence": "Unknown (not stated by the owner); permission requested. Used for training "
                   "and the scores below only; its photos are not shown on this page.",
        "publish_samples": False,
        "source": "https://www.kaggle.com/datasets/guy007/nutrientdeficiencysymptomsinrice",
    },
}
# Same experiment as the nitrogen photos, other deficiencies: if the model calls
# these "nitrogen deficiency", it learned the photo setting, not the symptom.
SHORTCUT = {"source": "kaggle_nutrient", "dirs": {"phosphorus": "Phosphorus deficiency",
                                                   "potassium": "Potassium deficiency"}}
CACHE = os.path.join(PUBLIC, "_cache512")
# Data-loading worker processes. Each one loads its own copy of PyTorch; on a
# Windows PC with little free memory they can die ("handle is invalid"). The
# photos are pre-shrunk into CACHE, so loading in the main process is cheap.
WORKERS = int(os.environ.get("SAMPLE_TESTS_WORKERS", "0"))
SAMPLE_COUNT = 12
BACKBONE = "mobilenet_v3_small"      # --backbone; mobilenet_v2 for the Hailo-8
# Recorded with every run (shown on the website's Model details page). Keep in step with
# train() below and train_rgb.build_transforms().
TRAINING = {
    "framework": "PyTorch 2.10.0, torchvision 0.25.0 (Python 3.13)",
    "pretrained": "ImageNet (torchvision MobileNet_V3_Small_Weights.DEFAULT); last layer replaced",
    "optimizer": "AdamW, learning rate 0.001, weight decay 0.0001",
    "schedule": "Cosine annealing over the epochs; the epoch with the best validation accuracy is kept",
    "batch_size": 32,
    "seed": 42,
    "loss": "Cross-entropy, class-weighted (inverse class frequency)",
    "augmentation": "Training only: horizontal flip (50%), vertical flip (20%), brightness +/-30%, contrast +/-20%, rotation up to +/-10 degrees, shift up to 10%; then resize to 224 x 224 and ImageNet mean/std normalisation. Validation and test: resize and normalise only.",
    "split_rule": "Target 70 / 15 / 15 per dataset and class, by whole near-duplicate groups (difference hash): no leaf in two sets. Each dataset and class capped at 800 photos."
}
SURE_ABOVE = 0.9          # reading wording only
SPOT_EVEN, SPOT_MILD = 0.15, 0.35   # VARI drop at the spot: wording only, not agronomic
DUP_HAMMING = 6           # near-duplicate threshold, difference hash bits
# Colour cut-offs for the reading: descriptive, NOT agronomic thresholds.
YB_LOW, YB_HIGH = 0.10, 0.30


# --------------------------------------------------------------------------------------------
# Data


def cached_paths(source, cls, sub="images"):
    """The source's photos of one class, resized once to at most 512 px."""
    src = os.path.join(PUBLIC, source, sub, cls)
    if not os.path.isdir(src):
        return []
    dst = os.path.join(CACHE, source, sub, cls)
    os.makedirs(dst, exist_ok=True)
    out = []
    for f in sorted(os.listdir(src)):
        target = os.path.join(dst, os.path.splitext(f)[0] + ".jpg")
        if not os.path.exists(target):
            im = Image.open(os.path.join(src, f)).convert("RGB")
            im.thumbnail((512, 512), Image.LANCZOS)
            im.save(target, quality=92)
        out.append(target)
    return out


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


def grouped(source, cls, cap, rng):
    """{group id: [paths]} for one source and class, capped to about ``cap`` photos."""
    paths = cached_paths(source, cls)
    if not paths:
        return {}
    groups = sorted(group_near_duplicates(paths), key=lambda g: g[0])
    rng.shuffle(groups)
    kept, n = [], 0
    for g in groups:
        if cap and n >= cap:
            break
        kept.append(g)
        n += len(g)
    return {f"{source}/{cls}-g{k:04d}": sorted(g) for k, g in enumerate(kept)}


def split(sources, seed, cap):
    """Grouped 70 / 15 / 15 split per source and class. Items: (path, class, group, source)."""
    rng = random.Random(seed)
    out = {"train": [], "val": [], "test": []}
    info = {}
    for source in sources:
        for ci, cls in enumerate(CLASSES):
            named = grouped(source, cls, cap, rng)
            if not named:
                continue
            parts = assign_groups(named, (0.70, 0.15, 0.15), rng)
            gid = {p: g for g, ps in named.items() for p in ps}
            for subset, files in parts.items():
                out[subset] += [(f, ci, gid[f], source) for f in sorted(files)]
            info.setdefault(source, {})[cls] = {
                "photos": sum(len(v) for v in named.values()), "groups": len(named),
                **{k: len(v) for k, v in parts.items()}}
            print(f"[split] {source}/{cls}: {info[source][cls]}", flush=True)
    return out, info


def whole(sources, seed, cap):
    """All (capped) photos of the sources, for a cross-dataset test."""
    rng = random.Random(seed + 1)
    items, info = [], {}
    for source in sources:
        for ci, cls in enumerate(CLASSES):
            named = grouped(source, cls, cap, rng)
            for g, ps in named.items():
                items += [(p, ci, g, source) for p in ps]
            if named:
                info.setdefault(source, {})[cls] = sum(len(v) for v in named.values())
    return items, info


class Photos:
    def __init__(self, items, tf):
        self.items, self.tf = items, tf

    def __len__(self):
        return len(self.items)

    def __getitem__(self, i):
        path, label = self.items[i][:2]
        return self.tf(Image.open(path).convert("RGB")), label


# --------------------------------------------------------------------------------------------
# Model


def train(items, epochs, seed, out_path):
    import torch
    import torch.nn as nn

    torch.manual_seed(seed)
    tr_tf, va_tf = build_transforms(224, 3)
    tr = torch.utils.data.DataLoader(Photos(items["train"], tr_tf), batch_size=32, shuffle=True,
                                     num_workers=WORKERS, persistent_workers=WORKERS > 0)
    va = torch.utils.data.DataLoader(Photos(items["val"], va_tf), batch_size=64, num_workers=WORKERS)
    model = build_model(BACKBONE, len(CLASSES), 3)
    counts = np.bincount([it[1] for it in items["train"]], minlength=len(CLASSES))
    weights = torch.tensor(counts.sum() / (len(CLASSES) * np.maximum(counts, 1)),
                           dtype=torch.float32)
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
            torch.save({"model_state": best_state, "backbone": BACKBONE,
                        "num_classes": len(CLASSES), "in_channels": 3, "class_names": CLASSES,
                        "val_accuracy": best, "epoch": ep + 1}, out_path)
    model.load_state_dict(best_state)
    return model


def load_or_train(path, items, epochs, seed, reuse):
    import torch

    if reuse and os.path.exists(path):
        ck = torch.load(path, map_location="cpu", weights_only=False)
        model = build_model(ck.get("backbone", BACKBONE), len(CLASSES), 3)
        model.load_state_dict(ck["model_state"])
        print(f"[model] reusing {path}", flush=True)
        return model
    return train(items, epochs, seed, path)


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
    return {"accuracy": float((y == p).mean()), "confusion": cm.tolist(), "y": y, "p": p}


def report(model, items):
    """Accuracy, per-class recall/precision, confusion matrix, and accuracy per source."""
    import torch

    _, va_tf = build_transforms(224, 3)
    loader = torch.utils.data.DataLoader(Photos(items, va_tf), batch_size=64, num_workers=WORKERS)
    m = evaluate(model, loader)
    cm = np.array(m["confusion"])
    per_class = {c: {"recall": round(float(cm[i, i] / max(cm[i].sum(), 1)), 3),
                     "precision": round(float(cm[i, i] / max(cm[:, i].sum(), 1)), 3),
                     "test_photos": int(cm[i].sum())} for i, c in enumerate(CLASSES)}
    src = np.array([it[3] for it in items])
    per_source = {s: {"accuracy": round(float((m["y"][src == s] == m["p"][src == s]).mean()), 3),
                      "photos": int((src == s).sum())} for s in sorted(set(src))}
    return {"accuracy": round(m["accuracy"], 4), "photos": int(cm.sum()),
            "confusion": m["confusion"], "per_class": per_class, "per_source": per_source}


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


def fit_3x4(img, w=360, h=480):
    """Centre-crop to the 3:4 card shape, then resize (square photos are not stretched)."""
    iw, ih = img.size
    if iw / ih > w / h:
        nw = int(ih * w / h)
        img = img.crop(((iw - nw) // 2, 0, (iw - nw) // 2 + nw, ih))
    else:
        nh = int(iw * h / w)
        img = img.crop((0, (ih - nh) // 2, iw, (ih - nh) // 2 + nh))
    return img.resize((w, h), Image.LANCZOS)


def reading(truth, pred, conf, colour, index, min_conf):
    t, p = LABELS[truth], LABELS[pred]
    sure = " and was sure" if conf >= SURE_ABOVE else ""
    if pred in DISABLED_MODEL_CLASSES:
        first = (f"The model called this {t.lower()} leaf {p.lower()}"
                 + (" (correct)" if pred == truth else "")
                 + ". That output is switched off on the scanner until it is checked on the "
                 "scanner's own photos, so the scanner would show \"Uncertain result\".")
        conf = 1.0
    elif pred == "other_nutrient_deficiency":
        first = (f"The model called this {t.lower()} leaf another nutrient deficiency "
                 f"(phosphorus or potassium), which is not one of the scanner's conditions: the "
                 f"scanner would show \"Uncertain result\".")
        conf = 1.0          # no second "unsure" sentence
    elif pred == truth:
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
    """Classes in turn; within a class, sources in turn; groups in turn from the middle.

    Looks only at file names, groups and sources, never at the model's answer.
    """
    # Photos are only published from datasets whose licence allows it.
    test_items = [it for it in test_items if SOURCES[it[3]].get("publish_samples", True)]
    queues = {}
    for c in range(len(CLASSES)):
        per_source = {}
        for path, ci, g, s in sorted(test_items):
            if ci == c:
                per_source.setdefault(s, {}).setdefault(g, []).append(path)
        lanes = []
        for s in sorted(per_source):
            groups = per_source[s]
            names = sorted(groups)
            mid = len(names) // 2
            lanes.append([(groups[g][len(groups[g]) // 2], c, g, s)
                          for g in names[mid:] + names[:mid]])
        q = []
        while any(lanes):
            for lane in lanes:
                if lane:
                    q.append(lane.pop(0))
        queues[c] = q
    picks, order = [], [CLASSES.index(k) for k in ("healthy", "rice_blast", "bacterial_leaf_blight",
                                                   "nitrogen_deficiency")]
    while len(picks) < count and any(queues.values()):
        for c in order:
            if queues[c] and len(picks) < count:
                picks.append(queues[c].pop(0))
    return picks


# --------------------------------------------------------------------------------------------


def _framework():
    import torch
    import torchvision

    return (f"PyTorch {torch.__version__.split('+')[0]}, torchvision "
            f"{torchvision.__version__.split('+')[0]} (Python {sys.version.split()[0]})")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--sources", default=",".join(SOURCES))
    ap.add_argument("--holdout", default="",
                    help="sources for the cross-dataset test (model A never sees them)")
    ap.add_argument("--cap", type=int, default=800, help="max photos per source and class")
    ap.add_argument("--holdout-cap", type=int, default=600)
    ap.add_argument("--out", default=os.path.join(ROOT, "deploy", "site", "samples"))
    ap.add_argument("--run", default=os.path.join(ROOT, "runs", "public_v2"))
    ap.add_argument("--epochs", type=int, default=6)
    ap.add_argument("--backbone", default="mobilenet_v3_small",
                    choices=("mobilenet_v3_small", "mobilenet_v2"))
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--reuse-model", action="store_true")
    ap.add_argument("--export", action="store_true",
                    help="also write pi5/models/rgb_model.onnx (+ classes.json)")
    args = ap.parse_args()
    global BACKBONE
    BACKBONE = args.backbone

    import torch

    torch.set_num_threads(max(1, os.cpu_count() or 1))
    sources = [s for s in args.sources.split(",") if s]
    holdout = [s for s in args.holdout.split(",") if s]
    unknown = set(sources + holdout) - set(SOURCES)
    if unknown:
        raise SystemExit(f"unknown sources: {sorted(unknown)}")

    cross = None
    if holdout:
        print(f"[A] train on {[s for s in sources if s not in holdout]}, test on {holdout}", flush=True)
        items_a, split_a = split([s for s in sources if s not in holdout], args.seed, args.cap)
        model_a = load_or_train(os.path.join(args.run, "model_cross.pt"), items_a, args.epochs,
                                args.seed, args.reuse_model)
        ext_items, ext_info = whole(holdout, args.seed, args.holdout_cap)
        cross = {"trained_on": [s for s in sources if s not in holdout], "tested_on": holdout,
                 "test_photos_by_source": ext_info, "train_split": split_a,
                 **report(model_a, ext_items)}
        print(f"[A] cross-dataset accuracy {cross['accuracy']:.3f} on {cross['photos']} photos; "
              f"{cross['per_source']}", flush=True)

    print(f"[B] train on {sources}", flush=True)
    items, split_info = split(sources, args.seed, args.cap)
    model_path = os.path.join(args.run, "model.pt")
    model = load_or_train(model_path, items, args.epochs, args.seed, args.reuse_model)
    test = report(model, items["test"])
    print(f"[B] test accuracy {test['accuracy']:.3f} on {test['photos']} unseen photos; "
          f"{test['per_source']}", flush=True)

    # Shortcut check: the held-out phosphorus/potassium photos (same experiment and
    # setting as the nitrogen photos). How many does the model call nitrogen deficiency?
    shortcut = None
    other = CLASSES.index("other_nutrient_deficiency")
    held = [it for it in items["test"] if it[1] == other]
    if held:
        _, tf = build_transforms(224, 3)
        counts = np.zeros(len(CLASSES), dtype=int)
        for it in held:
            counts[int(predict(model, tf(Image.open(it[0]).convert("RGB"))[None]).argmax())] += 1
        shortcut = {"held_out_pk": {
            "label": "Phosphorus- or potassium-deficient (held out)", "photos": len(held),
            "predicted": {c: int(n) for c, n in zip(CLASSES, counts)},
            "called_nitrogen_pct": round(100 * counts[CLASSES.index("nitrogen_deficiency")]
                                         / len(held), 1)}}
        print(f"[shortcut] held-out P/K photos: {shortcut['held_out_pk']['called_nitrogen_pct']}% "
              f"called nitrogen deficiency ({shortcut['held_out_pk']['predicted']})", flush=True)

    with open(os.path.join(ROOT, "pi5", "advisory.json"), encoding="utf-8") as f:
        advisory = json.load(f)
    min_conf = float(advisory.get("min_confidence", 0.5))
    _, va_tf = build_transforms(224, 3)

    os.makedirs(args.out, exist_ok=True)
    for f in os.listdir(args.out):                     # no stale sample files
        if f.startswith("sample_"):
            os.remove(os.path.join(args.out, f))
    samples = []
    for n, (path, c, group, source) in enumerate(choose_samples(items["test"], SAMPLE_COUNT), 1):
        img = Image.open(path).convert("RGB")
        probs = predict(model, va_tf(img)[None])
        pi = int(probs.argmax())
        truth, pred, conf = CLASSES[c], CLASSES[pi], float(probs[pi])
        colour = colour_stats(img)
        small = fit_3x4(img)
        small.save(os.path.join(args.out, f"sample_{n:02d}_rgb.jpg"), quality=86)
        idx_img, index = index_image(small)
        idx_img.save(os.path.join(args.out, f"sample_{n:02d}_index.png"), optimize=True)
        # The scanner ignores the extra "other nutrient deficiency" output, so for it the
        # scanner shows "Uncertain result" (see pi5/ai/model_loader.probs_in_config_order).
        uncertain = (pred == "other_nutrient_deficiency" or pred in DISABLED_MODEL_CLASSES
                     or conf < min_conf)
        adv_entry = advisory["uncertain"] if uncertain else advisory["classes"][pred]
        samples.append({
            "n": n, "source": source, "source_file": os.path.basename(path), "group": group,
            "dataset_label": truth, "predicted": pred, "confidence": round(conf, 4),
            "probabilities": {CLASSES[i]: round(float(p), 4) for i, p in enumerate(probs)},
            "correct": pred == truth, "colour": colour, "index": index,
            "reading": reading(truth, pred, conf, colour, index, min_conf),
            "advice": {"title": adv_entry["title"], "actions": [a["screen"] for a in adv_entry["actions"]],
                       "uncertain": uncertain, "reviewed": bool(advisory.get("reviewed"))},
        })
        print(f"[sample {n:02d}] {source} {truth} -> {pred} {conf:.2f}", flush=True)

    result = {
        "datasets": {s: SOURCES[s] for s in sources},
        "split": split_info, "cap_per_source_class": args.cap,
        "model": {"architecture": {"mobilenet_v2": "MobileNetV2",
                                   "mobilenet_v3_small": "MobileNetV3-Small"}[BACKBONE]
                                  + ", ImageNet start, scanner training "
                                  "augmentations, class-weighted loss",
                  "classes": CLASSES, "epochs": args.epochs, "input": "RGB 224 x 224",
                  "version": os.path.basename(os.path.normpath(args.run)),
                  "backbone": BACKBONE,
                  "training": {**TRAINING, "framework": _framework(),
                               "pretrained": TRAINING["pretrained"].replace(
                                   "MobileNet_V3_Small", "MobileNet_V2" if BACKBONE ==
                                   "mobilenet_v2" else "MobileNet_V3_Small")}},
        "test": test, "cross_dataset": cross, "shortcut_check": shortcut,
        "disabled_on_scanner": list(DISABLED_MODEL_CLASSES),
        "min_confidence": min_conf,
        "samples": samples,
    }
    with open(os.path.join(args.out, "samples.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
    print(f"[done] {len(samples)} samples, {sum(s['correct'] for s in samples)} match the label; "
          f"wrote {args.out}", flush=True)

    if args.export:
        from export_onnx import export

        dst = os.path.join(ROOT, "pi5", "models", "rgb_model.onnx")
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        export(model_path, dst)


if __name__ == "__main__":
    main()
