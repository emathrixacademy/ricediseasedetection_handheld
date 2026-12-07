"""Demonstration video: real model output and the real scanner screens, frame by frame.

Each scene takes one public test photo from deploy/site/samples, its violet index map,
the model's recorded answer (samples.json) and draws the 2.4" screen with the scanner's
own driver (pi5/display/lcd_driver.py). It is a demonstration, not footage of the
device: the video says so on every frame.

    python scripts/make_demo_video.py [--out docs/rice-scanner-demo.mp4]
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pi5.display.lcd_driver import LCDDriver  # noqa: E402

SAMPLES = ROOT / "deploy" / "site" / "samples"
W, H, FPS = 1920, 1080, 30
BG, INK, MUTED, BRAND = (12, 17, 20), (232, 238, 240), (150, 162, 170), (76, 195, 138)
WARN, BAD = (240, 190, 70), (230, 90, 90)
LABEL = {"healthy": "Healthy", "rice_blast": "Rice blast",
         "bacterial_leaf_blight": "Bacterial leaf blight"}
SOURCE = {"paddy_doctor": "Paddy Doctor", "sethy_india": "Sethy et al.",
          "bangladesh": "Hasan et al."}
# (sample number, note). The last one is a real mistake of the model.
SCENES = [(10, None), (3, None), (5, None),
          (1, "The model is not always right: this leaf is labelled healthy in its dataset.")]
AUTHOR = "Audrey Denise L. Magsino"
BANNER = "DEMONSTRATION  |  real model output on public test photos  |  not footage of the device"


def font(size, bold=False):
    name = "segoeuib.ttf" if bold else "segoeui.ttf"
    try:
        return ImageFont.truetype(f"C:/Windows/Fonts/{name}", size)
    except OSError:
        return ImageFont.truetype("DejaVuSans.ttf", size)


def ease(t):
    t = max(0.0, min(1.0, t))
    return t * t * (3 - 2 * t)


def fit(img, box):
    r = min(box[0] / img.width, box[1] / img.height)
    return img.resize((round(img.width * r), round(img.height * r)), Image.LANCZOS)


class Screens:
    """The scanner's screens for one sample, drawn by the real LCD driver."""

    def __init__(self, s):
        lcd = LCDDriver()
        lcd.mock = True
        lcd.battery_v = 3.92
        conf = s["confidence"]
        shown = s["predicted"] if s["predicted"] in LABEL and conf >= 0.5 else "uncertain"
        lcd.show_status({"ready": "Hold over one leaf", "mode": "H2O2", "press": "SCAN"})
        self.ready = lcd.last_image
        lcd.show_status({"step": "Capturing", "cameras": "RGB + NoIR", "light": "OK"})
        self.capture = lcd.last_image
        lcd.show_status({"step": "AI model", "model": "MobileNetV3", "on": "Pi 5 (ONNX)"})
        self.ai = lcd.last_image
        lcd.show_result(shown, conf, details={"RGB model": f"{conf:.0%}",
                                              "NIR": "not trained",
                                              "Biosensor": "not calibrated"})
        self.result = lcd.last_image
        lcd.show_advice(s["advice"])
        self.advice = lcd.last_image
        self.shown = shown


def device(screen, pressed=None):
    """A plain handheld body around a 2x-scaled screen, with the three buttons."""
    sw, sh = 480, 640
    body = Image.new("RGBA", (sw + 80, sh + 230), (0, 0, 0, 0))
    d = ImageDraw.Draw(body)
    d.rounded_rectangle((0, 0, sw + 79, sh + 229), 42, fill=(38, 44, 48), outline=(70, 78, 84), width=3)
    d.rounded_rectangle((28, 34, sw + 51, sh + 57), 14, fill=(5, 6, 7))
    body.paste(screen.resize((sw, sh), Image.NEAREST), (40, 46))
    for i, name in enumerate(("SCAN", "MENU", "MODE")):
        cx = 100 + i * 180
        on = pressed == name
        d.ellipse((cx - 30, sh + 105, cx + 30, sh + 165), fill=BRAND if on else (60, 68, 74),
                  outline=(95, 104, 110), width=2)
        d.text((cx, sh + 190), name, font=font(20, True), fill=BRAND if on else MUTED, anchor="mm")
    return body


def viewfinder(photo, t_scan, index=None, mix=0.0):
    view = fit(photo, (600, 800)).convert("RGB")
    if index is not None and mix > 0:
        idx = index.convert("RGB").resize(view.size, Image.LANCZOS)
        view = Image.blend(view, idx, mix)
    d = ImageDraw.Draw(view)
    w, h = view.size
    L = 60
    for x, y, dx, dy in ((0, 0, 1, 1), (w - 1, 0, -1, 1), (0, h - 1, 1, -1), (w - 1, h - 1, -1, -1)):
        d.line((x + dx * 18, y + dy * 18, x + dx * (18 + L), y + dy * 18), fill=BRAND, width=5)
        d.line((x + dx * 18, y + dy * 18, x + dx * 18, y + dy * (18 + L)), fill=BRAND, width=5)
    if 0 < t_scan < 1:
        y = int(h * t_scan)
        glow = Image.new("RGBA", view.size, (0, 0, 0, 0))
        ImageDraw.Draw(glow).rectangle((0, y - 6, w, y + 6), fill=(76, 195, 138, 170))
        view = Image.alpha_composite(view.convert("RGBA"), glow.filter(ImageFilter.GaussianBlur(6)))
        ImageDraw.Draw(view).line((0, y, w, y), fill=(200, 255, 225), width=2)
    return view.convert("RGB")


def steps_panel(d, x, y, t):
    """Pipeline checklist; each step completes at its time (seconds into the scene)."""
    rows = [(1.0, "Capture colour + NoIR images"), (2.6, "Plant health map (VARI index)"),
            (4.2, "AI model: MobileNetV3-Small"), (5.0, "Biosensor: not calibrated yet"),
            (5.6, "Diagnosis + what to do")]
    for i, (when, text) in enumerate(rows):
        yy = y + i * 54
        if t < when - 0.9:
            col, mark = (70, 80, 86), "o"
        elif t < when:
            col, mark = WARN, "..."
        else:
            col, mark = (MUTED if "not calibrated" in text else BRAND), ("skip" if "not calibrated" in text else "ok")
        if mark == "ok":
            d.line((x + 2, yy + 18, x + 12, yy + 28, x + 30, yy + 6), fill=col, width=5)
        elif mark == "skip":
            d.line((x + 4, yy + 17, x + 28, yy + 17), fill=col, width=5)
        elif mark == "o":
            d.ellipse((x + 6, yy + 8, x + 24, yy + 26), outline=col, width=3)
        else:
            d.text((x, yy), mark, font=font(28, True), fill=col)
        d.text((x + 48, yy), text, font=font(26), fill=INK if t >= when - 0.9 else (90, 100, 106))


def frame_scene(s, scr, photo, index, t, note):
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, W, 46), fill=(40, 34, 12))
    d.text((W // 2, 23), BANNER, font=font(20, True), fill=WARN, anchor="mm")

    mix = ease((t - 1.8) / 0.8) * (1 - ease((t - 5.2) / 0.6))
    view = viewfinder(photo, (t - 0.1) / 1.0, index, mix)
    img.paste(view, (70, 90))
    d.text((70, 90 + view.size[1] + 12),
           "Violet plant health map" if mix > 0.5 else "Camera view",
           font=font(24, True), fill=INK)
    d.text((70, 90 + view.size[1] + 46),
           f"Public test photo ({SOURCE.get(s['source'], s['source'])}), never seen in training",
           font=font(20), fill=MUTED)

    steps_panel(d, 720, 130, t)

    if t < 0.9:
        scr_img, btn = scr.ready, ("SCAN" if t > 0.4 else None)
    elif t < 3.4:
        scr_img, btn = scr.capture, None
    elif t < 5.6:
        scr_img, btn = scr.ai, None
    elif t < 9.0:
        scr_img, btn = scr.result, None
    else:
        scr_img, btn = scr.advice, ("MENU" if t < 9.5 else None)
    dev = device(scr_img, btn)
    img.paste(dev, (W - dev.size[0] - 70, 70), dev)

    if t >= 5.8:
        a = ease((t - 5.8) / 0.5)
        ok = s["correct"]
        y0 = 470
        d.text((720, y0), "Dataset label", font=font(22), fill=MUTED)
        d.text((720, y0 + 30), LABEL.get(s["dataset_label"], s["dataset_label"]), font=font(34, True), fill=INK)
        d.text((720, y0 + 92), "Scanner shows", font=font(22), fill=MUTED)
        d.text((720, y0 + 122), f"{LABEL.get(scr.shown, 'Uncertain result')}  {s['confidence']:.0%}",
               font=font(34, True), fill=BRAND if ok else BAD)
        d.text((720, y0 + 180), "Correct" if ok else "Wrong", font=font(28, True), fill=BRAND if ok else BAD)
        if a < 1:
            cover = Image.new("RGB", (540, 230), BG)
            img.paste(Image.blend(img.crop((720, y0, 1260, y0 + 230)), cover, 1 - a), (720, y0))
    if t >= 9.0:
        d.text((720, 760), "MENU: what to do (PhilRice draft advice)", font=font(22), fill=MUTED)
    if note and t >= 6.5:
        d.rounded_rectangle((70, 980, W - 70, 1040), 12, fill=(60, 24, 24))
        d.text((W // 2, 1010), note, font=font(24, True), fill=(255, 210, 210), anchor="mm")
    return img


def card(lines, t, dur):
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    y = H // 2 - len(lines) * 36
    for text, size, col in lines:
        d.text((W // 2, y), text, font=font(size, size >= 40), fill=col, anchor="mm")
        y += int(size * 1.6)
    a = min(ease(t / 0.5), ease((dur - t) / 0.5))
    return Image.blend(Image.new("RGB", (W, H), (0, 0, 0)), img, a)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "docs" / "rice-scanner-demo.mp4"))
    ap.add_argument("--scene-seconds", type=float, default=12.5,
                    help="length of each scan; below 12.5 the scan plays faster")
    ap.add_argument("--no-cards", action="store_true", help="leave out the title and closing cards")
    args = ap.parse_args()
    data = json.loads((SAMPLES / "samples.json").read_text(encoding="utf-8"))
    by_n = {s["n"]: s for s in data["samples"]}
    acc, cross = data["test"]["accuracy"], data["cross_dataset"]["accuracy"]

    ff = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                           "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-c:v", "libx264",
                           "-pix_fmt", "yuv420p", "-crf", "20", "-movflags", "+faststart", args.out],
                          stdin=subprocess.PIPE)

    def emit(img):
        ff.stdin.write(img.tobytes())

    intro = [("Rice Plant Health Scanner", 64, BRAND),
             ("How a scan is processed", 36, INK),
             ("Demonstration with real model output on public test photos", 26, MUTED),
             (f"by {AUTHOR}", 30, INK)]
    for i in range(0 if args.no_cards else int(4 * FPS)):
        emit(card(intro, i / FPS, 4))

    SCENE, STORY = args.scene_seconds, 12.5   # scene timings below are written for 12.5 s
    speed = STORY / SCENE
    for n, note in SCENES:
        s = by_n[n]
        nn = f"{n:02d}"
        photo = Image.open(SAMPLES / f"sample_{nn}_rgb.jpg").convert("RGB")
        index = Image.open(SAMPLES / f"sample_{nn}_index.png").convert("RGB")
        scr = Screens(s)
        for i in range(int(SCENE * FPS)):
            t = i / FPS * speed
            f = frame_scene(s, scr, photo, index, t, note)
            fade = min(ease(t / 0.35), ease((STORY - t) / 0.35))
            emit(f if fade >= 1 else Image.blend(Image.new("RGB", (W, H)), f, fade))

    outro = [("What this shows", 44, BRAND),
             (f"Held-out test: {acc:.1%} on photos from the training datasets", 30, INK),
             (f"Cross-dataset test: {cross:.1%} on photos from other cameras", 30, INK),
             ("Field accuracy is not measured yet: farm photos are being labelled,", 26, MUTED),
             ("then the scanner will be tested on its own captures.", 26, MUTED),
             (f"by {AUTHOR}", 28, INK)]
    for i in range(0 if args.no_cards else int(7 * FPS)):
        emit(card(outro, i / FPS, 7))

    ff.stdin.close()
    ff.wait()
    print("wrote", args.out)


if __name__ == "__main__":
    main()
