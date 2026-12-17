"""Signed field-update packages and the Pi's update steps (with a fake shell)."""
import json
import os
import subprocess
import zipfile

import pytest

from pi5 import update_package as up
from pi5 import updater as updmod

KEY = bytes(range(32))


def _pkg(tmp_path, files=None, key=KEY, commit="a" * 40):
    src = tmp_path / "src"
    src.mkdir(exist_ok=True)
    files = files or {"code.bundle": b"bundle", "models/rgb_model.onnx": b"onnx",
                      "models/rgb_model.classes.json": b"{}", "firmware/esp32.bin": b"fw"}
    paths = {}
    for name, data in files.items():
        p = src / name.replace("/", "_")
        p.write_bytes(data)
        paths[name] = str(p)
    out = tmp_path / "pkg.zip"
    up.build(str(out), key, paths, {"commit": commit, "version": commit[:7], "subject": "test"})
    return out


def test_good_package_verifies_and_extracts(tmp_path):
    m = up.verify_and_extract(str(_pkg(tmp_path)), KEY, str(tmp_path / "x"))
    assert (tmp_path / "x" / "models" / "rgb_model.onnx").read_bytes() == b"onnx"
    assert m["version"] == "aaaaaaa"


def test_wrong_key_is_refused_before_extracting(tmp_path):
    with pytest.raises(up.PackageError, match="signature"):
        up.verify_and_extract(str(_pkg(tmp_path, key=b"x" * 32)), KEY, str(tmp_path / "x"))
    assert not (tmp_path / "x").exists()


def test_tampered_file_is_refused(tmp_path):
    pkg = _pkg(tmp_path)
    with zipfile.ZipFile(pkg) as z:
        items = {n: z.read(n) for n in z.namelist()}
    items["models/rgb_model.onnx"] = b"evil"
    with zipfile.ZipFile(pkg, "w") as z:
        for n, d in items.items():
            z.writestr(n, d)
    with pytest.raises(up.PackageError, match="checksum"):
        up.verify_and_extract(str(pkg), KEY, str(tmp_path / "x"))


def test_unlisted_or_path_escaping_files_are_refused(tmp_path):
    with pytest.raises(up.PackageError):
        _pkg(tmp_path, files={"code.bundle": b"b", "../evil.sh": b"x"})
    pkg = _pkg(tmp_path)
    with zipfile.ZipFile(pkg, "a") as z:
        z.writestr("../../etc/x", b"x")
    with pytest.raises(up.PackageError, match="not listed"):
        up.verify_and_extract(str(pkg), KEY, str(tmp_path / "x"))


class FakeShell:
    """Records commands; fails the ones whose text contains ``fail``."""

    def __init__(self, fail=(), selfcheck_rc=0):
        self.cmds, self.fail, self.selfcheck_rc = [], fail, selfcheck_rc

    def __call__(self, cmd, cwd=None, timeout=None):
        text = " ".join(map(str, cmd))
        self.cmds.append(text)
        if any(f in text for f in self.fail):
            return 1, "boom"
        if "pi_selfcheck" in text:
            return self.selfcheck_rc, "[PASS] RGB model\n7 pass, 0 warn, 0 fail"
        if text.startswith("git rev-parse"):
            return 0, "b" * 40
        if text.startswith("git status"):
            return 0, ""
        if text.startswith("git diff --quiet"):
            return 0, ""
        return 0, ""


def _setup(tmp_path, shell):
    root = tmp_path / "repo"
    (root / "pi5" / "models").mkdir(parents=True)
    (root / "pi5" / "models" / "rgb_model.onnx").write_bytes(b"old")
    (root / "pi5" / "models" / "rgb_model.hef").write_bytes(b"old hef")
    keyf = tmp_path / "update.key"
    keyf.write_text(KEY.hex())
    u = updmod.Updater(root=str(root), work=str(tmp_path / "work"), key_path=str(keyf), runner=shell)
    updmod.ESPTOOL = "esptool"
    return u, root


def test_update_installs_models_flashes_and_restarts(tmp_path, monkeypatch):
    monkeypatch.setattr(updmod.shutil, "which", lambda x: "/usr/bin/" + x)
    sh = FakeShell()
    u, root = _setup(tmp_path, sh)
    u.apply(str(_pkg(tmp_path)))
    assert u.result == "ok", u.log_lines
    models = root / "pi5" / "models"
    assert (models / "rgb_model.onnx").read_bytes() == b"onnx"
    assert not (models / "rgb_model.hef").exists()          # HEF of the old model removed
    assert any("write-flash" in c for c in sh.cmds)
    assert any(c.endswith("systemctl start ricescanner") for c in sh.cmds)
    assert json.loads((tmp_path / "work" / "state.json").read_text())["version"] == "aaaaaaa"
    # Same firmware again: not flashed a second time.
    sh.cmds.clear()
    u.apply(str(_pkg(tmp_path)))
    assert u.result == "ok" and not any("write-flash" in c for c in sh.cmds)


def test_failed_selfcheck_rolls_everything_back(tmp_path, monkeypatch):
    monkeypatch.setattr(updmod.shutil, "which", lambda x: "/usr/bin/" + x)
    sh = FakeShell(selfcheck_rc=1)
    u, root = _setup(tmp_path, sh)
    u.apply(str(_pkg(tmp_path)))
    assert u.result == "rolled back"
    models = root / "pi5" / "models"
    assert (models / "rgb_model.onnx").read_bytes() == b"old"
    assert (models / "rgb_model.hef").read_bytes() == b"old hef"
    assert any(c == "git reset -q --hard " + "b" * 40 for c in sh.cmds)
    assert sh.cmds[-1].endswith("systemctl start ricescanner")


def test_bad_package_changes_nothing(tmp_path):
    sh = FakeShell()
    u, root = _setup(tmp_path, sh)
    u.apply(str(_pkg(tmp_path, key=b"y" * 32)))
    assert u.result == "failed" and not any("systemctl" in c for c in sh.cmds)
    assert (root / "pi5" / "models" / "rgb_model.onnx").read_bytes() == b"old"


def test_page_needs_the_password(tmp_path):
    u, _ = _setup(tmp_path, FakeShell())
    app = updmod.create_app(u, password="s3cret").test_client()
    assert app.get("/").status_code == 302
    assert app.post("/upload").status_code == 401
    assert app.post("/login", data={"password": "nope"}).status_code == 401
    assert app.post("/login", data={"password": "s3cret"}).status_code == 302
    assert app.get("/").status_code == 200


def test_make_update_builds_a_verifiable_package(tmp_path, monkeypatch):
    """The real PC script, with the key in a temporary home."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if not os.path.exists(os.path.join(root, "pi5", "models", "rgb_model.onnx")):
        pytest.skip("no model on this machine")
    env = dict(os.environ, USERPROFILE=str(tmp_path), HOME=str(tmp_path))
    r = subprocess.run(["python", "scripts/make_update.py", "--no-firmware"], cwd=root, env=env,
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
    pkg = [line.split(" ", 1)[1] for line in r.stdout.splitlines() if line.startswith("[file] ")][0]
    key = up.load_key(str(tmp_path / ".ricescanner" / "update.key"))
    m = up.verify_and_extract(pkg, key, str(tmp_path / "x"))
    assert "code.bundle" in m["files"] and "models/rgb_model.onnx" in m["files"]
    os.remove(pkg)


def test_firmware_only_package_leaves_the_code_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(updmod.shutil, "which", lambda x: "/usr/bin/" + x)
    sh = FakeShell()
    u, root = _setup(tmp_path, sh)
    u.apply(str(_pkg(tmp_path, files={"firmware/esp32.bin": b"fw2"})))
    assert u.result == "ok", u.log_lines
    assert any("write-flash" in c for c in sh.cmds)
    assert not any(c.startswith("git reset") or c.startswith("git fetch") for c in sh.cmds)
    assert (root / "pi5" / "models" / "rgb_model.onnx").read_bytes() == b"old"
