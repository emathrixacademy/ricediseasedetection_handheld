#!/usr/bin/env python3
"""upload_farm_photos.py -- send the farm photos to the site's private /label page.

The photos go to the Railway volume, not to GitHub (the repository is
public). Each one is shrunk to at most 1600 px on its long side first: plenty
to judge a leaf by, and about a tenth of the 1.3 GB of phone originals.
Photos already on the site are skipped, so it is safe to run again.

    PowerShell:  $env:LABEL_USER = "..."; $env:LABEL_PASSWORD = "..."
    python scripts/upload_farm_photos.py
    python scripts/upload_farm_photos.py --dir "other folder" --site https://...
"""
import argparse
import io
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

from PIL import Image, ImageOps

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DIR = os.path.join(ROOT, "training", "dataset", "raw", "from real farm",
                           "PALAY IMAGE PARTICIPANT 1")
SITE = "https://ricediseasedetectionhandheld-production.up.railway.app"


def shrink(path, long_side=1600):
    img = ImageOps.exif_transpose(Image.open(path)).convert("RGB")  # phone rotation
    img.thumbnail((long_side, long_side), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def already_there(site, password):
    """Names on the site, via a signed-in state request."""
    req = urllib.request.Request(f"{site}/label/login", method="POST",
                                 data=urllib.parse.urlencode({"username": os.environ.get("LABEL_USER", ""),
                                                         "password": password}).encode())

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    opener = urllib.request.build_opener(NoRedirect)
    try:
        opener.open(req)
        return set()
    except urllib.error.HTTPError as e:
        cookie = (e.headers.get("Set-Cookie") or "").split(";")[0]
        if e.code != 303 or not cookie:
            sys.exit(f"sign-in failed ({e.code}): check LABEL_PASSWORD")
    r = urllib.request.urlopen(urllib.request.Request(f"{site}/label/api/state",
                                                      headers={"Cookie": cookie}))
    return set(json.load(r)["files"])


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dir", default=DEFAULT_DIR)
    ap.add_argument("--site", default=SITE)
    a = ap.parse_args()
    password = os.environ.get("LABEL_PASSWORD")
    if not password:
        sys.exit("set LABEL_PASSWORD first")
    site = a.site.rstrip("/")
    files = sorted(f for f in os.listdir(a.dir) if f.lower().endswith((".jpg", ".jpeg", ".png")))
    have = already_there(site, password)
    todo = [f for f in files if os.path.splitext(f)[0] + ".jpg" not in have]
    print(f"{len(files)} photos, {len(have)} already on the site, {len(todo)} to send")
    for n, f in enumerate(todo, 1):
        name = os.path.splitext(f)[0] + ".jpg"
        data = shrink(os.path.join(a.dir, f))
        req = urllib.request.Request(f"{site}/label/upload?name={urllib.parse.quote(name)}",
                                     data=data, method="POST",
                                     headers={"X-Label-Password": password,
                                              "Content-Type": "image/jpeg"})
        try:
            urllib.request.urlopen(req, timeout=60).read()
        except urllib.error.HTTPError as e:
            sys.exit(f"{name}: {e.code} {e.read().decode(errors='replace')}")
        print(f"  {n}/{len(todo)} {name} ({len(data) // 1024} KB)")
    print("done")


if __name__ == "__main__":
    main()
