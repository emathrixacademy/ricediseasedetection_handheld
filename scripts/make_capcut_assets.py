"""Clips for the 1-minute concept video edited in CapCut (written to docs/capcut/).

  screen_sequence.mp4  480 x 640, the scanner's own screens for one scan, to place on the
                       device's screen in the hand footage (timings in STORYBOARD below)
  node_data.mp4        1920 x 1080, the biosensor node: the ESP32's UART line and the DPV
                       curve drawn live, with the curve features the Pi extracts.
                       The biosensor is not calibrated: this curve is the software's
                       simulated curve and is labelled SIMULATED on screen.
  analysis.mp4         1920 x 1080, the analysis scene from make_demo_video.py for the same photo
  end_card.mp4         1920 x 1080, closing card with the honest status

    python scripts/make_capcut_assets.py
"""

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
from pi5.ai.dpv_features import extract_features  # noqa: E402
from pi5.comms.uart_bridge import UARTBridge  # noqa: E402
from pi5.display.lcd_driver import LCDDriver  # noqa: E402

OUT = ROOT / "docs" / "capcut"
SAMPLE = 5          # public test photo: rice blast, scanner correct
FPS = 30
PEAK_UA = 2.4       # simulated H2O2 peak
font, ease = demo.font, demo.ease
BG, INK, MUTED, BRAND, WARN = demo.BG, demo.INK, demo.MUTED, demo.BRAND, demo.WARN

# Screen sequence: (start s, end s, screen key). SCAN is pressed at 8.0 s.
SCREEN_TIMES = [(0, 8, "ready"), (8, 10.5, "capture"), (10.5, 19, "needle"),
                (19, 21, "retract"), (21, 23, "ai"), (23, 29, "result"), (29, 35, "advice")]


def writer(path, w, h):
    return subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo",
                             "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(FPS), "-i", "-",
                             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18",
                             "-movflags", "+faststart", str(path)], stdin=subprocess.PIPE)


def screens(s, feats):
    lcd = LCDDriver()
    lcd.mock = True
    lcd.battery_v = 3.92
    out = {}
    lcd.show_status({"ready": "Hold over one leaf", "mode": "H2O2", "press": "SCAN"})
    out["ready"] = lcd.last_image
    lcd.show_status({"step": "Capturing", "cameras": "RGB + NoIR", "light": "OK"})
    out["capture"] = lcd.last_image
    lcd.show_status({"step": "Biosensor", "needle": "In the leaf", "sweep": "H2O2 -0.2..+0.6 V"})
    out["needle"] = lcd.last_image
    lcd.show_status({"step": "Biosensor done", "needle": "Retracted", "peak": f"{feats['peak_height_ua']:.2f} uA"})
    out["retract"] = lcd.last_image
    lcd.show_status({"step": "AI model", "model": "MobileNetV3", "on": "Pi 5 (ONNX)"})
    out["ai"] = lcd.last_image
    lcd.show_result(s["predicted"], s["confidence"],
                    details={"RGB model": f"{s['confidence']:.0%}", "NIR": "not trained",
                             "H2O2 (sim)": f"{feats['peak_height_ua']:.2f} uA"})
    out["result"] = lcd.last_image
    lcd.show_advice(s["advice"])
    out["advice"] = lcd.last_image
    return out


def screen_clip(scr, path):
    ff = writer(path, 480, 640)
    for i in range(int(SCREEN_TIMES[-1][1] * FPS)):
        t = i / FPS
        key = next(k for a, b, k in SCREEN_TIMES if a <= t < b)
        img = scr[key].copy()
        if key == "needle":            # sweep progress bar along the bottom
            p = ease((t - 10.5) / 8.0)
            d = ImageDraw.Draw(img)
            d.rounded_rectangle((12, 280, 228, 294), 7, fill=(40, 52, 48))
            d.rounded_rectangle((12, 280, 12 + int(216 * p), 294), 7, fill=BRAND)
            d.text((120, 306), f"sweeping {p:.0%}", font=font(12), fill=MUTED, anchor="mm")
        ff.stdin.write(img.resize((480, 640), Image.NEAREST).tobytes())
    ff.stdin.close()
    ff.wait()


def node_clip(curve, line, feats, path, dur=12.0):
    W, H = 1920, 1080
    v = [p["v"] for p in curve]
    i_ = [p["i"] for p in curve]
    x0, y0, pw, ph = 140, 300, 1100, 620
    vmin, vmax = min(v), max(v)
    imin, imax = min(i_) - 0.2, max(i_) + 0.3

    def px(vv, ii):
        return (x0 + (vv - vmin) / (vmax - vmin) * pw, y0 + ph - (ii - imin) / (imax - imin) * ph)

    rows = [("Peak height", f"{feats['peak_height_ua']:.2f} uA"),
            ("Peak potential", f"{feats['peak_voltage_v']:+.3f} V"),
            ("Peak area", f"{feats['peak_area_uav']:.3f} uA.V"),
            ("Peak width", f"{feats['peak_width_v']:.3f} V"),
            ("Background slope", f"{feats['background_slope']:.2f} uA/V"),
            ("Peaks found", f"{int(feats['n_peaks'])}"),
            ("Signal / noise", f"{feats['snr']:.0f}")]
    ff = writer(path, W, H)
    for k in range(int(dur * FPS)):
        t = k / FPS
        img = Image.new("RGB", (W, H), BG)
        d = ImageDraw.Draw(img)
        d.rectangle((0, 0, W, 46), fill=(40, 34, 12))
        d.text((W // 2, 23), "SIMULATED biosensor data  |  the sensor is not calibrated yet",
               font=font(20, True), fill=WARN, anchor="mm")
        d.text((140, 80), "Biosensor node (ESP32 potentiostat) -> Raspberry Pi 5", font=font(38, True), fill=BRAND)
        d.text((140, 136), "Differential pulse voltammetry, hydrogen peroxide (H2O2), microneedle electrodes",
               font=font(24), fill=MUTED)
        shown = line[:int(len(line) * ease(t / 1.5))]
        d.rounded_rectangle((140, 186, 1780, 240), 8, fill=(22, 30, 34))
        d.text((160, 213), "UART  " + (shown[:118] + ("..." if len(shown) > 118 else "")),
               font=font(20), fill=(170, 220, 190), anchor="lm")
        # axes
        d.line((x0, y0, x0, y0 + ph, x0 + pw, y0 + ph), fill=MUTED, width=2)
        for vv in (-0.2, 0.0, 0.2, 0.4, 0.6):
            xx, _ = px(vv, imin)
            d.line((xx, y0 + ph, xx, y0 + ph + 8), fill=MUTED, width=2)
            d.text((xx, y0 + ph + 26), f"{vv:+.1f}", font=font(20), fill=MUTED, anchor="mm")
        d.text((x0 + pw // 2, y0 + ph + 62), "Potential E (V)", font=font(22), fill=MUTED, anchor="mm")
        d.text((x0 - 20, y0 - 30), "Current (uA)", font=font(22), fill=MUTED)
        n = int(len(curve) * ease((t - 1.5) / 6.0))
        if n > 1:
            d.line([px(a, b) for a, b in zip(v[:n], i_[:n])], fill=BRAND, width=4)
        if t > 7.6:
            pk = max(curve, key=lambda p: p["i"])
            xx, yy = px(pk["v"], pk["i"])
            d.ellipse((xx - 10, yy - 10, xx + 10, yy + 10), outline=WARN, width=4)
            d.text((xx + 18, yy - 30), f"peak {feats['peak_height_ua']:.2f} uA at {pk['v']:+.2f} V",
                   font=font(22, True), fill=WARN)
        for j, (a, b) in enumerate(rows):
            if t > 8.0 + j * 0.3:
                yy = 320 + j * 74
                d.text((1330, yy), a, font=font(22), fill=MUTED)
                d.text((1330, yy + 28), b, font=font(30, True), fill=INK)
        if t > 10.4:
            d.text((1330, 860), "Features go to the fusion step", font=font(22), fill=MUTED)
            d.text((1330, 890), "(left out until calibrated)", font=font(22), fill=MUTED)
        fade = min(ease(t / 0.35), ease((dur - t) / 0.35))
        ff.stdin.write((img if fade >= 1 else Image.blend(Image.new("RGB", (W, H)), img, fade)).tobytes())
    ff.stdin.close()
    ff.wait()


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    data = json.loads((demo.SAMPLES / "samples.json").read_text(encoding="utf-8"))
    s = {x["n"]: x for x in data["samples"]}[SAMPLE]
    curve = UARTBridge.mock_curve("H2O2", peak_ua=PEAK_UA, rng=random.Random(7))
    feats = extract_features(curve, polarity=1)
    best = max(curve, key=lambda p: p["i"])
    line = (f"DATA:BIOSENSOR:H2O2:OK:{best['i']:.4f},{best['v']:.4f},1.6500,"
            + json.dumps(curve[:6], separators=(",", ":"))[:-1] + ",...]")

    screen_clip(screens(s, feats), OUT / "screen_sequence.mp4")
    node_clip(curve, line, feats, OUT / "node_data.mp4")

    nn = f"{SAMPLE:02d}"
    photo = Image.open(demo.SAMPLES / f"sample_{nn}_rgb.jpg").convert("RGB")
    index = Image.open(demo.SAMPLES / f"sample_{nn}_index.png").convert("RGB")
    scr = demo.Screens(s)
    ff = writer(OUT / "analysis.mp4", demo.W, demo.H)
    for i in range(int(12.5 * FPS)):
        t = i / FPS
        f = demo.frame_scene(s, scr, photo, index, t, None)
        fade = min(ease(t / 0.35), ease((12.5 - t) / 0.35))
        ff.stdin.write((f if fade >= 1 else Image.blend(Image.new("RGB", f.size), f, fade)).tobytes())
    ff.stdin.close()
    ff.wait()

    acc, cross = data["test"]["accuracy"], data["cross_dataset"]["accuracy"]
    end = [("Rice Plant Health Scanner", 60, BRAND),
           ("Concept video: hand footage is a visualisation;", 28, INK),
           ("screens and AI results are the scanner's real software", 28, INK),
           (f"AI: {acc:.1%} held-out test, {cross:.1%} on other cameras; field test in progress", 24, MUTED),
           ("Biosensor shown with simulated data until calibrated", 24, MUTED),
           (f"Video by {demo.AUTHOR}", 32, INK)]
    ff = writer(OUT / "end_card.mp4", demo.W, demo.H)
    for i in range(int(6 * FPS)):
        ff.stdin.write(demo.card(end, i / FPS, 6).tobytes())
    ff.stdin.close()
    ff.wait()
    print("wrote", OUT, "features:", {k: round(v, 3) for k, v in feats.items()})


if __name__ == "__main__":
    main()
