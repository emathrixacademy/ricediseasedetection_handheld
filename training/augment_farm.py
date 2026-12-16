"""Offline augmentation of the farm TRAINING photos: N changed copies of each.

Called by train_farm.py after the split (--augment N, default 10), so copies
are only ever made of training photos: a copy of a validation or test photo
would let the model see its test, and the score would be a lie.

Each copy combines random field-realistic changes:

    mirror and upside-down, a tilt of up to 15 degrees (cropped inside, so no
    blank corners), crop and zoom (distance to the leaf), brightness,
    contrast and saturation (sun, cloud, shade), a small colour-temperature
    shift (morning / noon light, camera white balance), slight blur (hand
    shake, focus), sensor noise, and JPEG re-compression.

Hue is NOT shifted: a leaf's yellowness is the nitrogen symptom itself, so
changing it would change the right answer.

Copies are cached in training/dataset/farm/_aug/<N>/ (private, git-ignored)
and named <original>__augK.jpg. The same seed gives the same copies.
"""

import os
import random

import numpy as np
from PIL import Image, ImageEnhance, ImageFilter

HERE = os.path.dirname(os.path.abspath(__file__))
AUG_CACHE = os.path.join(HERE, "dataset", "farm", "_aug")


def augment_once(img, rng):
    """One random, label-preserving change of a leaf photo (PIL RGB)."""
    w, h = img.size
    if rng.random() < 0.5:
        img = img.transpose(Image.FLIP_LEFT_RIGHT)
    if rng.random() < 0.5:
        img = img.transpose(Image.FLIP_TOP_BOTTOM)          # with the mirror: 180 degrees
    # Small tilt, then crop inside the rotated picture so no blank corner shows
    # (a flat-coloured corner is something the model could learn instead of the leaf).
    deg = rng.uniform(-15, 15)
    img = img.rotate(deg, resample=Image.BILINEAR)
    c, sn = abs(np.cos(np.radians(deg))), abs(np.sin(np.radians(deg)))
    k = min(w / (w * c + h * sn), h / (w * sn + h * c))      # largest clean centred crop
    s = k * rng.uniform(0.8, 1.0)                              # plus zoom (distance to leaf)
    cw, ch = int(w * s), int(h * s)
    mx, my = int((k * w - cw) / 2), int((k * h - ch) / 2)     # shift, staying inside
    x0 = (w - cw) // 2 + rng.randint(-mx, mx)
    y0 = (h - ch) // 2 + rng.randint(-my, my)
    img = img.crop((x0, y0, x0 + cw, y0 + ch)).resize((w, h), Image.BILINEAR)
    img = ImageEnhance.Brightness(img).enhance(rng.uniform(0.7, 1.3))
    img = ImageEnhance.Contrast(img).enhance(rng.uniform(0.8, 1.2))
    img = ImageEnhance.Color(img).enhance(rng.uniform(0.85, 1.15))
    a = np.asarray(img, dtype=np.float32)
    t = rng.uniform(-0.06, 0.06)                                # warm / cool light
    a *= np.array([1 + t, 1.0, 1 - t], np.float32)
    if rng.random() < 0.3:
        a += np.random.default_rng(rng.randrange(1 << 30)).normal(0, rng.uniform(2, 6), a.shape)
    img = Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))
    if rng.random() < 0.3:
        img = img.filter(ImageFilter.GaussianBlur(rng.uniform(0.3, 1.2)))
    return img


def augment_items(items, copies, seed, names):
    """Make ``copies`` augmented copies of each training item.

    items: (path, class index, group, source) training tuples; names: the
    matching site names (for the copy file names). Returns new items of
    source "augmented" in the original's group.
    """
    if copies <= 0:
        return []
    out_dir = os.path.join(AUG_CACHE, str(copies))
    os.makedirs(out_dir, exist_ok=True)
    out = []
    for (path, ci, group, _), name in zip(items, names):
        stem = os.path.splitext(name)[0]
        base = None
        for k in range(copies):
            dst = os.path.join(out_dir, f"{stem}__aug{k}.jpg")
            if not os.path.exists(dst):
                if base is None:
                    base = Image.open(path).convert("RGB")
                rng = random.Random(f"{seed}/{stem}/{k}")
                augment_once(base, rng).save(dst, quality=90)
            out.append((dst, ci, group, "augmented"))
    print(f"[augment] {len(out)} copies ({copies} per training photo) in {out_dir}", flush=True)
    return out
