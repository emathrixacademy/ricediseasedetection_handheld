"""Retrain the scanner's colour model with the labelled farm photos.

One command once the farm photos are labelled on the site's /label page:

    python scripts/fetch_farm_labels.py          # labels.csv from the site
    python training/train_farm.py                # train, test, report
    python training/train_farm.py --export       # ... and install it for the Pi

What it does:

1. Reads the labels (training/dataset/farm/farm_labels.csv by default) and
   matches each row back to its original photo (the site name is a fixed
   function of the original file name, scripts/upload_farm_photos.site_name).
   Labels the model has no class for (brown spot, water deficit, heat stress,
   other problem) and "unclear" are counted and left out.
2. Splits the farm photos 60 / 20 / 20 per class by whole groups: photos that
   are near-duplicates, or taken within BURST_SECONDS of each other, are one
   group, so one plant is never in both training and test. The farm test set
   is never trained on and never used to choose the model.
3. Makes --augment (default 10) changed copies of each farm TRAINING photo
   (augment_farm.py: rotation, crop/zoom, light, white balance, blur, noise;
   never hue), and adds the team's augmented copies (--augmented, class sub-folders) to
   TRAINING only. A copy whose name starts with the name of a farm val/test
   photo is refused, so an augmented test photo cannot leak into training.
4. Trains on public + farm training photos (farm photos weighted up, so 500
   farm photos are not drowned by 3000 public ones), starting from the current
   public model, and keeps the epoch with the best farm validation accuracy.
5. Fits a small model on colour measurements of the leaf (pi5/ai/leaf_features:
   green/yellow/brown/grey shares, VARI, ExG, hue) and chooses, on the farm
   VALIDATION photos only, how much to blend it with the CNN (0 = not at all).
6. Tests the new model AND the model now on the scanner on the same farm test
   photos, and writes runs/<run>/report.json. --export installs the new model
   only if it is at least as good on the farm test (override: --force-export),
   and writes the Hailo calibration set for scripts/hailo_compile.sh.
"""

import argparse
import csv
import datetime
import json
import os
import random
import re
import sys

import numpy as np
from PIL import Image, ImageOps

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import sample_tests as st  # noqa: E402
from train_rgb import build_model, build_transforms  # noqa: E402
from upload_farm_photos import DEFAULT_DIR as FARM_DIR, site_name  # noqa: E402
from utils.split_dataset import assign_groups  # noqa: E402
from augment_farm import augment_items  # noqa: E402
from pi5.ai import leaf_features as lf  # noqa: E402
from pi5.ai.leaf_features import leaf_features  # noqa: E402

CLASSES = st.CLASSES
FARM = os.path.join(HERE, "dataset", "farm")
DEFAULT_LABELS = os.path.join(FARM, "farm_labels.csv")
CACHE = os.path.join(FARM, "_cache512")
BURST_SECONDS = 90          # photos this close in time are treated as one plant
IMG_EXTS = (".jpg", ".jpeg", ".png")
CALIB = os.path.join(HERE, "models", "hailo_calib.npy")
AUG_DIR = os.path.join(HERE, "dataset", "augmented")
FEATURE_MODEL = os.path.join(ROOT, "pi5", "models", "feature_model.json")
ALPHAS = [0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6]
FARM_SOURCES = ("farm", "augmented", "pseudo")
SUGGESTIONS = os.path.join(FARM, "suggestions.csv")


# --------------------------------------------------------------------------------------------
# Farm photos and labels


def read_labels(path):
    with open(path, newline="", encoding="utf-8") as f:
        return {r["file"]: r for r in csv.DictReader(f)}


def originals(photo_dirs):
    """{site name: original path} for every photo in the folders."""
    out = {}
    for d in photo_dirs:
        for f in sorted(os.listdir(d)):
            if f.lower().endswith(IMG_EXTS):
                name = site_name(f)
                if name in out:
                    raise SystemExit(f"two photos map to {name}: {out[name]} and {f}")
                out[name] = os.path.join(d, f)
    return out


def cached(path):
    """Phone photo, upright, at most 512 px (the size the public photos are cached at)."""
    os.makedirs(CACHE, exist_ok=True)
    dst = os.path.join(CACHE, site_name(os.path.basename(path)))
    if not os.path.exists(dst):
        im = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
        im.thumbnail((512, 512), Image.LANCZOS)
        im.save(dst, quality=92)
    return dst


def taken_at(path):
    try:
        with Image.open(path) as im:
            exif = im.getexif()
            raw = exif.get_ifd(0x8769).get(36867) or exif.get(306)
        return datetime.datetime.strptime(str(raw)[:19], "%Y:%m:%d %H:%M:%S").timestamp()
    except Exception:  # noqa: BLE001 - no or odd EXIF: no time grouping for this photo
        return None


def farm_groups(paths, originals_by_cache):
    """Near-duplicate groups, then merged with photos taken in one burst."""
    parent = {p: p for p in paths}

    def find(p):
        while parent[p] != p:
            parent[p] = parent[parent[p]]
            p = parent[p]
        return p

    def union(a, b):
        parent[find(a)] = find(b)

    for g in st.group_near_duplicates(paths):
        for p in g[1:]:
            union(p, g[0])
    timed = sorted((t, p) for p in paths if (t := taken_at(originals_by_cache[p])) is not None)
    for (t0, p0), (t1, p1) in zip(timed, timed[1:]):
        if t1 - t0 <= BURST_SECONDS:
            union(p0, p1)
    groups = {}
    for p in paths:
        groups.setdefault(find(p), []).append(p)
    return list(groups.values())


def farm_split(labels, photo_dirs, seed):
    """Farm items per subset: (cached path, class index, group, "farm", site name)."""
    by_name = originals(photo_dirs)
    counts, missing, per_class = {}, [], {}
    for name, row in labels.items():
        lab = row.get("label", "")
        counts[lab] = counts.get(lab, 0) + 1
        if lab not in CLASSES:
            continue
        if name not in by_name:
            missing.append(name)
            continue
        per_class.setdefault(lab, []).append(name)
    if missing:
        print(f"[farm] {len(missing)} labelled photo(s) not found locally, e.g. {missing[:3]}")

    rng = random.Random(seed)
    out = {"train": [], "val": [], "test": []}
    info = {}
    for cls, names in sorted(per_class.items()):
        ci = CLASSES.index(cls)
        cache = {cached(by_name[n]): n for n in names}
        orig = {c: by_name[n] for c, n in cache.items()}
        groups = sorted(farm_groups(sorted(cache), orig), key=lambda g: min(g))
        named = {f"farm/{cls}-g{k:04d}": sorted(g) for k, g in enumerate(groups)}
        if len(named) < 3:
            # Too few groups to test this class honestly: train on all of it, say so.
            parts = {"train": [p for g in named.values() for p in g], "val": [], "test": []}
            print(f"[farm] {cls}: only {len(named)} group(s); all used for training, "
                  f"NOT tested on farm photos")
        else:
            parts = assign_groups(named, (0.60, 0.20, 0.20), rng)
        gid = {p: g for g, ps in named.items() for p in ps}
        for subset, files in parts.items():
            out[subset] += [(f, ci, gid[f], "farm", cache[f]) for f in sorted(files)]
        info[cls] = {"photos": len(cache), "groups": len(named),
                     **{k: len(v) for k, v in parts.items()}}
        print(f"[farm] {cls}: {info[cls]}", flush=True)
    return out, {"labels_in_csv": counts, "used": info, "missing_locally": len(missing)}


def augmented_items(aug_dir, held_out_names):
    """Team's augmented copies (class sub-folders), for training only.

    held_out_names: stems of farm val/test photos. A copy named after one of
    them (e.g. IMG_1234_rot90.jpg for test photo IMG_1234.jpg) is refused.
    """
    items, refused, unknown = [], 0, set()
    stems = sorted({os.path.splitext(n)[0].lower() for n in held_out_names}, key=len, reverse=True)
    for cls in sorted(os.listdir(aug_dir)):
        d = os.path.join(aug_dir, cls)
        if not os.path.isdir(d):
            continue
        if cls not in CLASSES:
            unknown.add(cls)
            continue
        for f in sorted(os.listdir(d)):
            if not f.lower().endswith(IMG_EXTS):
                continue
            stem = site_name(f)[:-4].lower()
            if any(stem.startswith(s) for s in stems):
                refused += 1
                continue
            items.append((os.path.join(d, f), CLASSES.index(cls), f"aug/{cls}/{f}", "augmented"))
    if unknown:
        print(f"[augmented] folders with no model class, skipped: {sorted(unknown)}")
    print(f"[augmented] {len(items)} copies for training; {refused} refused (made from a "
          f"farm validation/test photo)", flush=True)
    return items, refused


def pseudo_items(suggestions_csv, labels, photo_dirs, held_out, min_conf):
    """Unlabelled farm photos the model is very sure of, for TRAINING only.

    A pseudo-label can only repeat what the model already believes, so it is
    off by default, never used for validation or testing, and a photo taken
    within BURST_SECONDS of, or near-identical to, a validation/test photo is
    refused (it is probably the same plant).
    """
    by_name = originals(photo_dirs)
    held_paths = [it[0] for it in held_out]
    held_hash = (np.unpackbits(np.stack([st.dhash(p) for p in held_paths]), axis=1)
                 if held_paths else None)
    held_times = [t for it in held_out
                  if (t := taken_at(by_name.get(it[4], ""))) is not None]
    out, refused = [], 0
    with open(suggestions_csv, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            name, cls = r["file"], r["suggested"]
            if name in labels or cls not in CLASSES or float(r["confidence"]) < min_conf                     or name not in by_name:
                continue
            path = cached(by_name[name])
            t = taken_at(by_name[name])
            near_time = t is not None and any(abs(t - u) <= BURST_SECONDS for u in held_times)
            near_look = held_hash is not None and                 int(np.min(np.count_nonzero(held_hash != np.unpackbits(st.dhash(path)), axis=1)))                 <= st.DUP_HAMMING
            if near_time or near_look:
                refused += 1
                continue
            out.append((path, CLASSES.index(cls), f"pseudo/{name}", "pseudo"))
    print(f"[pseudo] {len(out)} model-labelled photos (>= {min_conf}) for training; "
          f"{refused} refused (same plant as a validation/test photo)", flush=True)
    return out


# --------------------------------------------------------------------------------------------
# Training


def train(items, val_items, epochs, lr, seed, init_from, farm_weight, out_path):
    import torch
    import torch.nn as nn

    torch.manual_seed(seed)
    tr_tf, va_tf = build_transforms(224, 3)
    weights = [farm_weight if it[3] in FARM_SOURCES else 1.0 for it in items]
    sampler = torch.utils.data.WeightedRandomSampler(weights, num_samples=len(items),
                                                     replacement=True,
                                                     generator=torch.Generator().manual_seed(seed))
    tr = torch.utils.data.DataLoader(st.Photos(items, tr_tf), batch_size=32, sampler=sampler,
                                     num_workers=st.WORKERS)
    va = torch.utils.data.DataLoader(st.Photos(val_items, va_tf), batch_size=64,
                                     num_workers=st.WORKERS)
    model = build_model("mobilenet_v3_small", len(CLASSES), 3)
    if init_from and os.path.exists(init_from):
        ck = torch.load(init_from, map_location="cpu", weights_only=False)
        if list(ck.get("class_names", CLASSES)) != CLASSES:
            raise SystemExit(f"{init_from} has classes {ck.get('class_names')}, need {CLASSES}")
        model.load_state_dict(ck["model_state"])
        print(f"[train] starting from {init_from}", flush=True)
    # Class weights from the effective (sampled) class mix.
    counts = np.zeros(len(CLASSES))
    for it, w in zip(items, weights):
        counts[it[1]] += w
    cw = torch.tensor(counts.sum() / (len(CLASSES) * np.maximum(counts, 1e-9)), dtype=torch.float32)
    loss_fn = nn.CrossEntropyLoss(weight=cw)
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, epochs)
    best = -1.0
    for ep in range(epochs):
        model.train()
        for x, y in tr:
            opt.zero_grad()
            loss_fn(model(x), y).backward()
            opt.step()
        sched.step()
        acc = st.evaluate(model, va)["accuracy"]
        print(f"[train] epoch {ep + 1}/{epochs}: validation accuracy {acc:.3f}", flush=True)
        if acc > best:
            best = acc
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            torch.save({"model_state": model.state_dict(), "backbone": "mobilenet_v3_small",
                        "num_classes": len(CLASSES), "in_channels": 3, "class_names": CLASSES,
                        "val_accuracy": best, "epoch": ep + 1}, out_path)
    ck = torch.load(out_path, map_location="cpu", weights_only=False)
    model.load_state_dict(ck["model_state"])
    return model, best


def onnx_model(path):
    """The model now on the scanner, as something st.report can test."""
    import onnxruntime as ort
    import torch

    with open(os.path.splitext(path)[0] + ".classes.json", encoding="utf-8") as f:
        names = json.load(f)["class_names"]
    if names != CLASSES:
        raise SystemExit(f"{path} classes {names} differ from {CLASSES}")
    sess = ort.InferenceSession(path, providers=["CPUExecutionProvider"])
    inp = sess.get_inputs()[0].name

    class Wrapped(torch.nn.Module):
        def forward(self, x):
            return torch.from_numpy(sess.run(None, {inp: x.numpy().astype(np.float32)})[0])
    return Wrapped()


def write_calibration(items, n, seed, path):
    """Normalised NHWC float32 images for Hailo quantisation (scripts/hailo_compile.sh)."""
    _, va_tf = build_transforms(224, 3)
    rng = random.Random(seed)
    pick = rng.sample(items, min(n, len(items)))
    arr = np.stack([va_tf(Image.open(it[0]).convert("RGB")).numpy().transpose(1, 2, 0)
                    for it in pick]).astype(np.float32)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    np.save(path, arr)
    print(f"[hailo] calibration set {arr.shape} -> {path}")


# --------------------------------------------------------------------------------------------
# Colour measurements (numerical features) blended with the CNN


def cnn_probs(model, items):
    import torch

    _, va_tf = build_transforms(224, 3)
    loader = torch.utils.data.DataLoader(st.Photos(items, va_tf), batch_size=64,
                                         num_workers=st.WORKERS)
    model.eval()
    out = []
    with torch.no_grad():
        for x, _ in loader:
            out.append(torch.softmax(model(x), 1).numpy())
    return np.concatenate(out) if out else np.zeros((0, len(CLASSES)))


def features_of(items):
    return np.stack([leaf_features(Image.open(it[0]).convert("RGB")) for it in items])


def feature_stage(model, train_items, val_items, test_items, farm_weight):
    """Fit the colour-measurement model; choose its blend weight on validation only.

    Returns (feature model dict with "alpha", report dict). alpha = 0 means the
    measurements did not help on validation, and the Pi uses the CNN alone.
    """
    print("[features] measuring colour features...", flush=True)
    X = features_of(train_items)
    y = np.array([it[1] for it in train_items])
    w = np.array([farm_weight if it[3] in FARM_SOURCES else 1.0 for it in train_items])
    fm = lf.fit(X, y, len(CLASSES), sample_weight=w)
    fm.update({"classes": CLASSES, "features": lf.FEATURE_NAMES})

    yv = np.array([it[1] for it in val_items])
    pv_cnn, pv_feat = cnn_probs(model, val_items), lf.predict_proba(fm, features_of(val_items))

    def acc(p, y_):
        return float((p.argmax(1) == y_).mean()) if len(y_) else float("nan")
    scores = {a: acc(lf.blend(pv_cnn, pv_feat, a), yv) for a in ALPHAS}
    best_alpha = max(ALPHAS, key=lambda a: (round(scores[a], 6), -a))   # ties -> less blending
    if scores[best_alpha] <= scores[0.0]:
        best_alpha = 0.0
    fm["alpha"] = best_alpha
    rep = {"val_accuracy_by_alpha": {str(a): round(v, 4) for a, v in scores.items()},
           "alpha": best_alpha, "val_accuracy_features_alone": round(acc(pv_feat, yv), 4)}
    if test_items:
        yt = np.array([it[1] for it in test_items])
        pt_cnn, pt_feat = cnn_probs(model, test_items), lf.predict_proba(fm, features_of(test_items))
        rep.update({"farm_test_cnn": round(acc(pt_cnn, yt), 4),
                    "farm_test_features_alone": round(acc(pt_feat, yt), 4),
                    "farm_test_blended": round(acc(lf.blend(pt_cnn, pt_feat, best_alpha), yt), 4)})
    print(f"[features] validation by blend weight: {rep['val_accuracy_by_alpha']}; "
          f"chosen {best_alpha}", flush=True)
    if test_items:
        print(f"[features] farm test: CNN {rep['farm_test_cnn']:.3f}, colour features alone "
              f"{rep['farm_test_features_alone']:.3f}, blended {rep['farm_test_blended']:.3f}",
              flush=True)
    return fm, rep


# --------------------------------------------------------------------------------------------


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--labels", default=DEFAULT_LABELS, help="farm_labels.csv from the site")
    ap.add_argument("--photos", action="append",
                    help=f"folder of original farm photos (repeatable; default {FARM_DIR})")
    ap.add_argument("--augmented", default=AUG_DIR,
                    help="team's augmented farm photos, <class>/<file> folders "
                         "(default training/dataset/augmented; skipped if empty)")
    ap.add_argument("--augment", type=int, default=10,
                    help="augmented copies made of each farm TRAINING photo (0 = none)")
    ap.add_argument("--pseudo", nargs="?", const=SUGGESTIONS, default=None,
                    help="also train on unlabelled photos the model is very sure of "
                         "(scripts/suggest_labels.py CSV); off by default")
    ap.add_argument("--pseudo-min", type=float, default=0.95)
    ap.add_argument("--sources", default=",".join(st.SOURCES), help="public datasets to keep")
    ap.add_argument("--cap", type=int, default=800, help="max public photos per source and class")
    ap.add_argument("--init-from", default=os.path.join(ROOT, "runs", "public_v3", "model.pt"))
    ap.add_argument("--epochs", type=int, default=12)
    ap.add_argument("--lr", type=float, default=3e-4)
    ap.add_argument("--farm-weight", type=float, default=4.0,
                    help="how much more often a farm photo is drawn than a public one")
    ap.add_argument("--run", default=os.path.join(ROOT, "runs", "farm_v1"))
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--export", action="store_true", help="install for the Pi if not worse")
    ap.add_argument("--force-export", action="store_true", help="install even if worse")
    ap.add_argument("--calib-count", type=int, default=256)
    args = ap.parse_args()

    import torch

    torch.set_num_threads(max(1, os.cpu_count() or 1))
    if not os.path.isfile(args.labels):
        raise SystemExit(f"no labels at {args.labels}: run scripts/fetch_farm_labels.py first")
    labels = read_labels(args.labels)
    farm, farm_info = farm_split(labels, args.photos or [FARM_DIR], args.seed)
    if not farm["train"]:
        raise SystemExit("no labelled farm photo has a model class yet; label more first")

    sources = [s for s in args.sources.split(",") if s]
    public, public_info = st.split(sources, args.seed, args.cap)
    aug, refused = ([], 0)
    if args.augmented and os.path.isdir(args.augmented):
        held = [it[4] for it in farm["val"] + farm["test"]]
        aug, refused = augmented_items(args.augmented, held)

    own_aug = augment_items([it[:4] for it in farm["train"]], args.augment, args.seed,
                            [it[4] for it in farm["train"]])
    pseudo = (pseudo_items(args.pseudo, labels, args.photos or [FARM_DIR],
                           farm["val"] + farm["test"], args.pseudo_min) if args.pseudo else [])
    # An original and its copies together keep the weight of one farm photo.
    farm_w = args.farm_weight / (1 + max(args.augment, 0))
    train_items = public["train"] + [it[:4] for it in farm["train"]] + own_aug + aug + pseudo
    farm_val = [it[:4] for it in farm["val"]]
    farm_test = [it[:4] for it in farm["test"]]
    # Choose the epoch on farm photos when there are enough of them.
    val_items = farm_val if len(farm_val) >= 20 else farm_val + public["val"]
    print(f"[data] train {len(train_items)} (public {len(public['train'])}, farm "
          f"{len(farm['train'])}, own copies {len(own_aug)}, team copies {len(aug)}, pseudo "
          f"{len(pseudo)}); val {len(val_items)}; "
          f"farm test {len(farm_test)}", flush=True)

    model_path = os.path.join(args.run, "model.pt")
    model, best_val = train(train_items, val_items, args.epochs, args.lr, args.seed,
                            args.init_from, farm_w, model_path)

    result = {"created": datetime.datetime.now().isoformat(timespec="seconds"),
              "classes": CLASSES, "farm": farm_info, "public_split": public_info,
              "augmented": {"own_copies_per_photo": args.augment, "own_copies": len(own_aug),
                            "team_dir": args.augmented, "team_used": len(aug),
                            "team_refused": refused},
              "pseudo": {"csv": args.pseudo, "min_confidence": args.pseudo_min,
                         "used": len(pseudo)},
              "training": {"init_from": args.init_from, "epochs": args.epochs, "lr": args.lr,
                           "farm_weight": args.farm_weight, "seed": args.seed,
                           "best_val_accuracy": round(best_val, 4),
                           "val_set": "farm" if val_items is farm_val else "farm+public"},
              "public_test": st.report(model, public["test"])}
    current = os.path.join(ROOT, "pi5", "models", "rgb_model.onnx")
    if farm_test:
        result["farm_test"] = st.report(model, farm_test)
        if os.path.exists(current):
            result["farm_test_current_model"] = st.report(onnx_model(current), farm_test)
        print(f"[test] farm test: new {result['farm_test']['accuracy']:.3f}"
              + (f", current {result['farm_test_current_model']['accuracy']:.3f}"
                 if "farm_test_current_model" in result else "")
              + f" on {len(farm_test)} photos", flush=True)
    else:
        print("[test] no farm test photos yet: the farm accuracy is UNKNOWN")
    print(f"[test] public test: {result['public_test']['accuracy']:.3f}", flush=True)

    fm, result["feature_model"] = feature_stage(model, train_items, val_items, farm_test, farm_w)

    os.makedirs(args.run, exist_ok=True)
    with open(os.path.join(args.run, "report.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
    print(f"[done] report: {os.path.join(args.run, 'report.json')}")

    if args.export or args.force_export:
        new = result["feature_model"].get("farm_test_blended",
                                          result.get("farm_test", {}).get("accuracy"))
        old = result.get("farm_test_current_model", {}).get("accuracy")
        if not args.force_export and (new is None or (old is not None and new < old)):
            raise SystemExit(f"NOT exported: farm test new={new} vs current={old}. "
                             f"Use --force-export to install anyway.")
        from export_onnx import export

        export(model_path, current)
        write_calibration(train_items, args.calib_count, args.seed, CALIB)
        if fm["alpha"] > 0:
            with open(FEATURE_MODEL, "w", encoding="utf-8") as f:
                json.dump(fm, f, indent=1)
            print(f"[export] colour-feature model (blend {fm['alpha']}) -> {FEATURE_MODEL}")
        elif os.path.exists(FEATURE_MODEL):
            os.remove(FEATURE_MODEL)          # an older one, made for another CNN
            print("[export] colour features did not help this model; feature_model.json removed")
        print("[export] installed pi5/models/rgb_model.onnx; next: scripts/hailo_compile.sh, "
              "then copy rgb_model.onnx/.onnx.data/.classes.json (and .hef) to the Pi")


if __name__ == "__main__":
    main()
