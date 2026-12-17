"""Signed update packages for the handheld: one .zip with code, models and ESP32 firmware.

A package holds the Pi's code and models, the ESP32 firmware, or both
(make_update.py --only pi|esp32); the Pi applies only what is inside.
Made on the PC by scripts/make_update.py, downloaded from the website's private
update page to a phone, and uploaded from the phone to the Pi's update page
(pi5/updater.py) over the phone's hotspot. No internet is needed at the farm.

Package layout::

    manifest.json        what is inside, with the SHA-256 of every file
    manifest.sig         HMAC-SHA256 of manifest.json with the update key
    code.bundle          git bundle of branch main (the Pi checks out its commit), optional
    models/<file>        rgb_model.onnx, .onnx.data, .classes.json, and optionally
                         rgb_model.hef, feature_model.json, nir_model.*, biosensor_calibration.json
    firmware/esp32.bin   ESP32 application image (flashed at 0x10000), optional

The update key is a secret shared by the team's PC (~/.ricescanner/update.key)
and the Pi (~/.config/ricescanner/update.key); it is never in the repository. A
package that is not signed with it, or whose files do not match the manifest,
is refused before anything on the Pi is touched.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import zipfile

FORMAT = 1
MANIFEST, SIGNATURE = "manifest.json", "manifest.sig"
MODEL_FILES = ("rgb_model.onnx", "rgb_model.onnx.data", "rgb_model.classes.json",
               "rgb_model.hef", "rgb_model.hailo.json", "feature_model.json",
               "nir_model.onnx", "nir_model.onnx.data", "nir_model.classes.json",
               "biosensor_calibration.json")
# Only these paths may appear in a package: no "..", no absolute paths, nothing else.
ALLOWED = re.compile(r"^(code\.bundle|firmware/esp32\.bin|models/(" +
                     "|".join(re.escape(m) for m in MODEL_FILES) + r"))$")
MAX_BYTES = 200 * 1024 * 1024


class PackageError(Exception):
    """The package is not acceptable; nothing was changed."""


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sign(key: bytes, manifest_bytes: bytes) -> str:
    return hmac.new(key, manifest_bytes, hashlib.sha256).hexdigest()


def load_key(path: str) -> bytes:
    with open(path, encoding="ascii") as f:
        key = bytes.fromhex(f.read().strip())
    if len(key) < 16:
        raise PackageError(f"update key in {path} is too short")
    return key


def build(out_path: str, key: bytes, files: dict, info: dict) -> dict:
    """Write a signed package. ``files``: {package path: local path}."""
    for name in files:
        if not ALLOWED.match(name):
            raise PackageError(f"not allowed in a package: {name}")
    manifest = {"format": FORMAT, **info,
                "files": {n: {"sha256": sha256_file(p), "size": os.path.getsize(p)}
                          for n, p in sorted(files.items())}}
    mbytes = json.dumps(manifest, indent=1, sort_keys=True).encode()
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(MANIFEST, mbytes)
        z.writestr(SIGNATURE, sign(key, mbytes))
        for name, path in sorted(files.items()):
            z.write(path, name)
    return manifest


def verify_and_extract(zip_path: str, key: bytes, dest: str) -> dict:
    """Check the signature and every file, then extract into ``dest``.

    Raises PackageError on any problem; ``dest`` is only written after the
    signature has been checked, and only with the manifest's files.
    """
    if os.path.getsize(zip_path) > MAX_BYTES:
        raise PackageError("package too large")
    try:
        z = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as exc:
        raise PackageError(f"not a zip file: {exc}") from None
    with z:
        names = set(z.namelist())
        if MANIFEST not in names or SIGNATURE not in names:
            raise PackageError("not an update package (no manifest or signature)")
        mbytes = z.read(MANIFEST)
        sig = z.read(SIGNATURE).decode("ascii", "replace").strip()
        if not hmac.compare_digest(sig, sign(key, mbytes)):
            raise PackageError("signature does not match: this package was not made "
                               "with this scanner's update key")
        manifest = json.loads(mbytes)
        if manifest.get("format") != FORMAT:
            raise PackageError(f"unknown package format {manifest.get('format')}")
        files = manifest.get("files", {})
        extra = names - set(files) - {MANIFEST, SIGNATURE}
        if extra:
            raise PackageError(f"files not listed in the manifest: {sorted(extra)}")
        if not files:
            raise PackageError("package is empty")
        total = 0
        for name, meta in files.items():
            if not ALLOWED.match(name) or name not in names:
                raise PackageError(f"bad or missing file: {name}")
            total += int(meta["size"])
        if total > MAX_BYTES:
            raise PackageError("package contents too large")
        os.makedirs(dest, exist_ok=True)
        for name, meta in files.items():
            target = os.path.join(dest, *name.split("/"))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with z.open(name) as src, open(target, "wb") as out:
                h = hashlib.sha256()
                for chunk in iter(lambda: src.read(1 << 20), b""):
                    h.update(chunk)
                    out.write(chunk)
            if h.hexdigest() != meta["sha256"]:
                raise PackageError(f"{name} is damaged (checksum mismatch); download it again")
    return manifest
