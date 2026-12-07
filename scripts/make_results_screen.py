"""Full-screen results video (no handheld screen): real model output on public test photos.

Per scan: the RGB photo, the plant health map computed from it, the model's probabilities,
the dataset label, the (simulated, labelled) biosensor curve and the advice. The NIR
camera has no trained model yet, and the video says so instead of showing an NIR image.

    python scripts/make_results_screen.py [--seconds 11.25] [--out docs/results-fullscreen.mp4]
"""

import argparse
import json
import random
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import make_demo_video as demo  # noqa: E402
from pi5.comms.uart_bridge import UARTBridge  # noqa: E402
from pi5.ai.dpv_features import extract_features  # noqa: E402

W, H, FPS = 1920, 1080, 30
font, ease = demo.font, demo.ease
BG, INK, MUTED, BRAND, WARN, BAD = demo.BG, demo.INK, demo.MUTED, demo.BRAND, demo.WARN, demo.BAD
PANEL = (22, 30, 34)
SHOWN = ["healthy", "rice_blast", "bacterial_leaf_blight"]
COL = {"healthy": BRAND, "rice_blast": BAD, "bacterial_leaf_blight": WARN}
ORDER = [(5, None), (3, None), (10, None),
         (1, "The model is not always right: this leaf is labelled healthy in its dataset.")]
STORY = 11.25           # timings below are written for an 11.25 s scan


def panel(d, box, title):
    x0, y0, x1, y1 = box
    d.rounded_rectangle(box, 16, fill=PANEL)
    d.text((x0 + 22, y0 + 16), title, font=font(24, True), fill=INK)


def photo_box(img, src, box, t_scan=None):
    x0, y0, x1, y1 = box
    p = demo.fit(src, (x1 - x0, y1 - y0)).convert("RGB")
    px, py = x0 + (x1 - x0 - p.width) // 2, y0 + (y1 - y0 - p.height) // 2
    if t_scan is not None and 0 < t_scan < 1:
        dd = ImageDraw.Draw(p)
        yy = int(p.height * t_scan)
        dd.rectangle((0, yy - 3, p.width, yy + 3), fill=(120, 230, 170))
    img.paste(p, (px, py))
    return px, py, p.width, p.height


def frame(s, photo, index, curve, t, note, re_v=1.65):
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, W, 44), fill=(40, 34, 12))
    d.text((W // 2, 22), "DEMONSTRATION  |  real model output on public test photos",
           font=font(20, True), fill=WARN, anchor="mm")

    # 1. RGB camera
    panel(d, (40, 70, 640, 1040), "RGB camera")
    photo_box(img, photo, (60, 120, 620, 960), t_scan=(t - 0.2) / 1.4)
    src = demo.SOURCE.get(s["source"], s["source"])
    d.text((60, 975), f"Public test photo ({src}),", font=font(20), fill=MUTED)
    d.text((60, 1002), "never seen in training", font=font(20), fill=MUTED)

    # 2. Plant health map + NIR status
    panel(d, (670, 70, 1170, 1040), "Plant health map")
    if t >= 1.4:
        a = ease((t - 1.4) / 1.2)
        x0, y0, w, h = photo_box(img, photo, (690, 120, 1150, 760))
        m = demo.fit(index.convert("RGB"), (w, h)).resize((w, h))
        cut = int(h * a)
        if cut:
            img.paste(m.crop((0, 0, w, cut)), (x0, y0))
    d.text((690, 775), "Computed from the RGB image (VARI index):", font=font(19), fill=MUTED)
    d.text((690, 800), "darker violet = less healthy green tissue", font=font(19), fill=MUTED)
    d.rounded_rectangle((690, 850, 1150, 1020), 12, outline=(90, 100, 106), width=2)
    d.text((710, 866), "NIR camera (NoIR)", font=font(22, True), fill=INK)
    d.text((710, 900), "Captured, but the NIR model is", font=font(20), fill=MUTED)
    d.text((710, 926), "not trained yet: left out of the", font=font(20), fill=MUTED)
    d.text((710, 952), "diagnosis until the team's own", font=font(20), fill=MUTED)
    d.text((710, 978), "NoIR captures are labelled.", font=font(20), fill=MUTED)

    # 3. AI result
    panel(d, (1200, 70, 1880, 560), "Detection model (MobileNetV3-Small)")
    probs = s["probabilities"]
    other = max(0.0, 1 - sum(probs.get(c, 0) for c in SHOWN))
    rows = [(demo.LABEL[c], probs.get(c, 0), COL[c]) for c in SHOWN] + [("Not one of these", other, MUTED)]
    g = ease((t - 2.8) / 1.6)
    for k, (lab, p, col) in enumerate(rows):
        y = 130 + k * 58
        d.text((1222, y), lab, font=font(22), fill=INK)
        d.text((1858, y), f"{p * g:.0%}", font=font(22, True), fill=INK, anchor="ra")
        d.rounded_rectangle((1222, y + 32, 1858, y + 44), 6, fill=(44, 54, 58))
        if p * g > 0.004:
            d.rounded_rectangle((1222, y + 32, 1222 + int(636 * p * g), y + 44), 6, fill=col)
    if t >= 4.6:
        shown = s["predicted"] if s["predicted"] in SHOWN and s["confidence"] >= 0.5 else None
        ok = s["correct"]
        d.text((1222, 375), "Scanner shows", font=font(20), fill=MUTED)
        d.text((1222, 400), f"{demo.LABEL.get(shown, 'Uncertain result')}  {s['confidence']:.0%}",
               font=font(38, True), fill=COL.get(shown, MUTED))
        d.text((1222, 462), f"Dataset label: {demo.LABEL.get(s['dataset_label'], s['dataset_label'])}",
               font=font(22), fill=INK)
        d.text((1858, 462), "Correct" if ok else "Wrong", font=font(26, True),
               fill=BRAND if ok else BAD, anchor="ra")

    # 4. Biosensor: what the three microneedle electrodes measured (simulated until calibrated)
    panel(d, (1200, 580, 1530, 1040), "Biosensor electrodes")
    d.text((1222, 632), "SIMULATED: not calibrated yet", font=font(16, True), fill=WARN)
    gx0, gy0, gw, gh = 1236, 664, 276, 116
    d.line((gx0, gy0, gx0, gy0 + gh, gx0 + gw, gy0 + gh), fill=MUTED, width=2)
    d.text((gx0 + gw // 2, gy0 + gh + 14), "E (V)  -0.2 ... +0.6", font=font(14), fill=MUTED, anchor="mm")
    v = [p["v"] for p in curve]; i_ = [p["i"] for p in curve]
    lo, hi = min(i_) - 0.2, max(i_) + 0.3
    n = int(len(curve) * ease((t - 1.0) / 3.0))
    if n > 1:
        pts = [(gx0 + (a - v[0]) / (v[-1] - v[0]) * gw, gy0 + gh - (b - lo) / (hi - lo) * gh)
               for a, b in zip(v[:n], i_[:n])]
        d.line(pts, fill=BRAND, width=3)
    feats = extract_features(curve, polarity=1)
    rows = [("Analyte", "H2O2 (DPV)"),
            ("WE peak current", f"{feats['peak_height_ua']:.2f} uA"),
            ("Peak potential (WE-RE)", f"{feats['peak_voltage_v']:+.2f} V"),
            ("RE / virtual ground", f"{re_v:.3f} V"),
            ("CE", "drives cell current"),
            ("Signal / noise", f"{feats['snr']:.0f}")]
    for k, (a, b) in enumerate(rows):
        if t < 4.0 + k * 0.25:
            break
        y = 812 + k * 36
        d.text((1222, y), a, font=font(17), fill=MUTED)
        d.text((1512, y), b, font=font(17, True), fill=INK, anchor="ra")
    d.text((1222, 1018), "Not yet used in the diagnosis", font=font(15), fill=MUTED)

    panel(d, (1550, 580, 1880, 1040), "What to do")
    if t >= 6.2:
        y = 630
        for k, act in enumerate(s["advice"]["actions"]):
            if t < 6.2 + k * 0.35:
                break
            lines = _wrap(d, act, font(19), 270)
            d.ellipse((1568, y + 2, 1590, y + 24), fill=COL.get(s["predicted"], BRAND))
            d.text((1579, y + 13), str(k + 1), font=font(14, True), fill=(10, 14, 12), anchor="mm")
            for ln in lines:
                d.text((1600, y), ln, font=font(19), fill=INK)
                y += 25
            y += 12
        d.text((1570, 1008), "PhilRice draft, not yet reviewed", font=font(15), fill=MUTED)

    if note and t >= 5.2:
        d.rounded_rectangle((1216, 500, 1864, 548), 10, fill=(60, 24, 24))
        d.text((1540, 524), note, font=font(17, True), fill=(255, 210, 210), anchor="mm")
    return img


def _wrap(d, text, f, width):
    words, lines, cur = text.split(), [], ""
    for w_ in words:
        test = (cur + " " + w_).strip()
        if d.textlength(test, font=f) <= width:
            cur = test
        else:
            lines.append(cur); cur = w_
    return lines + [cur] if cur else lines


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=STORY, help="length of each scan")
    ap.add_argument("--out", default=str(ROOT / "docs" / "results-fullscreen.mp4"))
    args = ap.parse_args()
    data = json.loads((demo.SAMPLES / "samples.json").read_text(encoding="utf-8"))
    by_n = {x["n"]: x for x in data["samples"]}
    ff = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                           "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-c:v", "libx264",
                           "-pix_fmt", "yuv420p", "-crf", "18", "-movflags", "+faststart", args.out],
                          stdin=subprocess.PIPE)
    speed = STORY / args.seconds
    for j, (n, note) in enumerate(ORDER):
        s = by_n[n]; nn = f"{n:02d}"
        photo = Image.open(demo.SAMPLES / f"sample_{nn}_rgb.jpg").convert("RGB")
        index = Image.open(demo.SAMPLES / f"sample_{nn}_index.png").convert("RGB")
        curve = UARTBridge.mock_curve("H2O2", rng=random.Random(100 + n))
        for i in range(int(args.seconds * FPS)):
            t = i / FPS * speed
            f = frame(s, photo, index, curve, t, note, re_v=1.65 + 0.004 * ((n * 7) % 5 - 2))
            a = min(1.0, ease(t / 0.3), ease((STORY - t) / 0.3))
            ff.stdin.write((f if a >= 1 else Image.blend(Image.new("RGB", (W, H)), f, a)).tobytes())
    ff.stdin.close(); ff.wait()
    print("wrote", args.out)


if __name__ == "__main__":
    main()
