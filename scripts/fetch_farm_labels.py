#!/usr/bin/env python3
"""fetch_farm_labels.py -- download farm_labels.csv from the site's /label page.

Saved to training/dataset/farm/farm_labels.csv (ignored by git: the labels
name private photos). Then run training/train_farm.py.

    PowerShell:  $env:LABEL_USER = "..."; $env:LABEL_PASSWORD = "..."
    python scripts/fetch_farm_labels.py
"""
import argparse
import collections
import csv
import io
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE = "https://ricediseasedetectionhandheld-production.up.railway.app"
OUT = os.path.join(ROOT, "training", "dataset", "farm", "farm_labels.csv")


def sign_in(site, user, password):
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    data = urllib.parse.urlencode({"username": user, "password": password}).encode()
    try:
        urllib.request.build_opener(NoRedirect).open(
            urllib.request.Request(f"{site}/label/login", data=data, method="POST"))
    except urllib.error.HTTPError as e:
        cookie = (e.headers.get("Set-Cookie") or "").split(";")[0]
        if e.code == 303 and cookie:
            return cookie
        sys.exit(f"sign-in failed ({e.code}): check LABEL_USER / LABEL_PASSWORD")
    sys.exit("sign-in failed: unexpected answer")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--site", default=SITE)
    ap.add_argument("--out", default=OUT)
    a = ap.parse_args()
    password = os.environ.get("LABEL_PASSWORD")
    if not password:
        sys.exit("set LABEL_USER and LABEL_PASSWORD first")
    site = a.site.rstrip("/")
    cookie = sign_in(site, os.environ.get("LABEL_USER", ""), password)
    body = urllib.request.urlopen(urllib.request.Request(
        f"{site}/label/labels.csv", headers={"Cookie": cookie})).read()
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    with open(a.out, "wb") as f:
        f.write(body)
    rows = list(csv.DictReader(io.StringIO(body.decode("utf-8"))))
    print(f"{len(rows)} labelled photos -> {a.out}")
    for label, n in collections.Counter(r["label"] for r in rows).most_common():
        print(f"  {label:28s} {n}")


if __name__ == "__main__":
    main()
