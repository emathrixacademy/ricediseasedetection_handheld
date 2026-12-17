#!/usr/bin/env python3
"""make_update.py -- build the signed update file for the handheld (and put it on the site).

    python scripts/make_update.py                 # build runs/updates/ricescanner-update-<commit>.zip
    python scripts/make_update.py --upload        # ...and upload it to the site's private update page
    python scripts/make_update.py --only pi       # Pi code + models only (ESP32 untouched)
    python scripts/make_update.py --only esp32    # ESP32 firmware only (Pi untouched)

Contents: the committed code on branch main (as a git bundle), the models in
pi5/models/, and the ESP32 firmware built by `pio run -d esp32 -e esp32dev`
(it is rebuilt first if pio is available). See pi5/update_package.py.

The package is signed with the update key in ~/.ricescanner/update.key, made on
first use. The same key must be on the Pi (scripts/pi_deploy.sh puts it there);
keep it private -- whoever has it can make packages the scanner will accept.

Then, at the farm: phone on the scanner's hotspot -> open the address on the
scanner's MENU / STATUS screen -> sign in -> upload the file. Or from the site:
sign in on the Team sign-in page -> Updates -> download on the phone first.
"""
import argparse
import datetime
import os
import secrets
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from pi5 import update_package as up  # noqa: E402

KEY = os.path.join(os.path.expanduser("~"), ".ricescanner", "update.key")
SITE = "https://ricediseasedetectionhandheld-production.up.railway.app"
FIRMWARE = os.path.join(ROOT, "esp32", ".pio", "build", "esp32dev", "firmware.bin")


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True,
                          text=True).stdout.strip()


def ensure_key():
    if not os.path.exists(KEY):
        os.makedirs(os.path.dirname(KEY), exist_ok=True)
        with open(KEY, "w", encoding="ascii") as f:
            f.write(secrets.token_hex(32))
        print(f"[key] new update key made: {KEY} (keep it private; pi_deploy.sh copies it to the Pi)")
    return up.load_key(KEY)


def build_firmware():
    pio = shutil.which("pio")
    if not pio:
        print("[esp32] pio not found: using the existing firmware.bin")
        return
    print("[esp32] building firmware (pio run -d esp32 -e esp32dev)...", flush=True)
    r = subprocess.run([pio, "run", "-d", "esp32", "-e", "esp32dev"], cwd=ROOT,
                       capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit("[esp32] firmware build FAILED:\n" + r.stdout[-2000:] + r.stderr[-2000:])


def upload(path, site):
    password = os.environ.get("LABEL_PASSWORD")
    if not password:
        sys.exit("set LABEL_PASSWORD to upload to the site")
    name = os.path.basename(path)
    with open(path, "rb") as f:
        data = f.read()
    req = urllib.request.Request(
        f"{site.rstrip('/')}/label/updates/upload?name={urllib.parse.quote(name)}",
        data=data, method="POST",
        headers={"X-Label-Password": password, "Content-Type": "application/zip"})
    try:
        print("[site]", urllib.request.urlopen(req, timeout=300).read().decode())
    except urllib.error.HTTPError as e:
        sys.exit(f"[site] upload failed: {e.code} {e.read().decode(errors='replace')}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--only", choices=("all", "pi", "esp32"), default="all",
                    help="what the package updates (default: both)")
    ap.add_argument("--no-firmware", action="store_true", help="same as --only pi")
    ap.add_argument("--upload", action="store_true")
    ap.add_argument("--site", default=SITE)
    a = ap.parse_args()

    if a.no_firmware:
        a.only = "pi"
    key = ensure_key()
    if git("status", "--porcelain", "--", "pi5", "scripts", "deploy/pi", "requirements.txt", "esp32/src"):
        print("NOTE: uncommitted changes are NOT in the package (only committed code is).")
    commit = git("rev-parse", "main")
    short = commit[:7]
    out_dir = os.path.join(ROOT, "runs", "updates")
    os.makedirs(out_dir, exist_ok=True)
    bundle = os.path.join(out_dir, "code.bundle")
    files = {}
    if a.only in ("all", "pi"):
        git("bundle", "create", bundle, "main")
        files["code.bundle"] = bundle
        for m in up.MODEL_FILES:
            p = os.path.join(ROOT, "pi5", "models", m)
            if os.path.exists(p):
                files[f"models/{m}"] = p
        if "models/rgb_model.onnx" not in files:
            sys.exit("no pi5/models/rgb_model.onnx")
    if a.only in ("all", "esp32"):
        build_firmware()
        if not os.path.exists(FIRMWARE):
            sys.exit(f"no {FIRMWARE}: build it (pio run -d esp32 -e esp32dev) or use --no-firmware")
        files["firmware/esp32.bin"] = FIRMWARE

    tag = {"all": "", "pi": "-pi", "esp32": "-esp32"}[a.only]
    out = os.path.join(out_dir, f"ricescanner-update-{short}{tag}.zip")
    manifest = up.build(out, key, files, {
        "commit": commit, "version": short,
        "created": datetime.datetime.now().isoformat(timespec="seconds"),
        "subject": git("log", "-1", "--format=%s", "main")})
    if os.path.exists(bundle):
        os.remove(bundle)
    print(f"[file] {out}")
    mb = os.path.getsize(out) / 1e6
    print(f"[package] {out} ({mb:.1f} MB): code {short}, "
          f"{sum(n.startswith('models/') for n in manifest['files'])} model files, "
          f"firmware {'yes' if 'firmware/esp32.bin' in manifest['files'] else 'no'}")
    if a.upload:
        upload(out, a.site)


if __name__ == "__main__":
    main()
