"""Field update page for the handheld: upload a signed update file from a phone.

Runs as its own service (deploy/pi/ricescanner-updater.service, port 8090),
separate from the scanner, so it can stop, update and restart the scanner.

At the farm: the phone's hotspot is the network (the Pi joins it by itself,
scripts/pi_setup_remote.sh). Open http://<address on the scanner's STATUS
screen>:8090 on the phone, sign in, choose the ricescanner-update-*.zip
downloaded from the website, press Install. Steps:

  1. check the package: signature (update key) and every file's checksum
  2. stop the scanner; save the current code commit, models and ESP32 image
  3. code: the commit in the package's git bundle (local edits are stashed)
  4. Python packages, only if requirements.txt changed (needs internet)
  5. models into pi5/models (a .hef for an older model is removed)
  6. ESP32 firmware, only if it differs from the last one flashed
  7. self-check (scripts/pi_selfcheck.py)
  8. start the scanner

If any step from 3 on fails, the code, models and ESP32 image are put back
and the scanner is started on the previous version.

Settings (environment, or ~/.config/ricescanner/updater.env):
    UPDATER_PASSWORD   sign-in password (required)
    UPDATE_KEY         path of the update key (default ~/.config/ricescanner/update.key)
    ESPTOOL, ESP32_PORT, SCANNER_SERVICE, UPDATER_PORT
"""
from __future__ import annotations

import datetime
import hmac
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
from functools import wraps

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from pi5 import update_package as up  # noqa: E402

CONF_DIR = os.path.expanduser("~/.config/ricescanner")
WORK = os.path.expanduser("~/ricescanner-updates")


def _load_env_file(path=os.path.join(CONF_DIR, "updater.env")):
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                k, sep, v = line.strip().partition("=")
                if sep and not k.startswith("#"):
                    os.environ.setdefault(k.strip(), v.strip())
    except OSError:
        pass


_load_env_file()
PASSWORD = os.environ.get("UPDATER_PASSWORD", "")
KEY_PATH = os.environ.get("UPDATE_KEY", os.path.join(CONF_DIR, "update.key"))
ESPTOOL = os.environ.get("ESPTOOL", os.path.expanduser("~/esptool-venv/bin/esptool"))
ESP32_PORT = os.environ.get("ESP32_PORT", "/dev/ttyUSB0")
SERVICE = os.environ.get("SCANNER_SERVICE", "ricescanner")
PORT = int(os.environ.get("UPDATER_PORT", "8090"))
MODELS = os.path.join(ROOT, "pi5", "models")
STATE = os.path.join(WORK, "state.json")


class StepFailed(Exception):
    pass


class Updater:
    """The update steps, with the shell runner injectable for tests."""

    def __init__(self, root=ROOT, work=WORK, key_path=KEY_PATH, runner=None):
        self.root, self.work, self.key_path = root, work, key_path
        self.models = os.path.join(root, "pi5", "models")
        self.state_path = os.path.join(work, "state.json")
        self.run_cmd = runner or self._run
        self.log_lines: list[str] = []
        self.busy = False
        self.result = ""            # "", "ok", "failed", "rolled back"
        self.lock = threading.Lock()

    # -- helpers -------------------------------------------------------------
    def log(self, msg):
        line = f"{datetime.datetime.now():%H:%M:%S} {msg}"
        self.log_lines.append(line)
        print("[updater]", msg, flush=True)
        try:
            os.makedirs(self.work, exist_ok=True)
            with open(os.path.join(self.work, "update.log"), "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass

    @staticmethod
    def _run(cmd, cwd=None, timeout=600):
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout + r.stderr).strip()

    def sh(self, cmd, what, cwd=None, timeout=600, ok=(0,)):
        rc, out = self.run_cmd(cmd, cwd=cwd or self.root, timeout=timeout)
        if rc not in ok:
            raise StepFailed(f"{what} failed: {out[-400:]}")
        return out

    def state(self):
        try:
            with open(self.state_path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def save_state(self, st):
        os.makedirs(self.work, exist_ok=True)
        with open(self.state_path, "w", encoding="utf-8") as f:
            json.dump(st, f, indent=1)

    def current(self):
        try:
            commit = self.sh(["git", "rev-parse", "HEAD"], "git")
        except StepFailed:
            commit = "?"
        st = self.state()
        return {"commit": commit[:7], "package": st.get("version", ""),
                "installed": st.get("installed", ""), "esp32": st.get("esp32_sha", "")[:12]}

    # -- the update ----------------------------------------------------------
    def apply(self, zip_path):
        with self.lock:
            if self.busy:
                raise StepFailed("an update is already running")
            self.busy, self.result, self.log_lines = True, "", []
        try:
            self._apply(zip_path)
        finally:
            self.busy = False

    def _apply(self, zip_path):
        incoming = os.path.join(self.work, "incoming")
        backup = os.path.join(self.work, "rollback")
        shutil.rmtree(incoming, ignore_errors=True)
        self.log("1/8 checking the package")
        try:
            manifest = up.verify_and_extract(zip_path, up.load_key(self.key_path), incoming)
        except (up.PackageError, OSError, ValueError) as exc:
            self.log(f"REFUSED: {exc}. Nothing was changed.")
            self.result = "failed"
            return
        files = manifest["files"]
        self.log(f"   package {manifest.get('version')} ({manifest.get('subject', '')}), "
                 f"{len(files)} files, signature OK")

        self.log("2/8 stopping the scanner, saving the current version")
        old = self.sh(["git", "rev-parse", "HEAD"], "git")
        shutil.rmtree(backup, ignore_errors=True)
        os.makedirs(os.path.join(backup, "models"))
        for m in up.MODEL_FILES:
            p = os.path.join(self.models, m)
            if os.path.exists(p):
                shutil.copy2(p, os.path.join(backup, "models", m))
        st = self.state()
        self.sh(["sudo", "-n", "systemctl", "stop", SERVICE], "stopping the scanner", ok=(0, 5))
        flashed = False
        try:
            self.log("3/8 code")
            new, reqs_changed = old, False
            if "code.bundle" not in files:
                self.log("   no code in this package: unchanged")
            else:
                if self.sh(["git", "status", "--porcelain", "--untracked-files=no"], "git"):
                    self.sh(["git", "stash", "push", "-m", f"updater {time.strftime('%F_%H%M')}"],
                            "saving local edits")
                    self.log("   local edits on the Pi saved with git stash")
                bundle = os.path.join(incoming, "code.bundle")
                self.sh(["git", "fetch", "-q", bundle, "main:refs/update/main"], "reading the code")
                new = manifest["commit"]
                self.sh(["git", "cat-file", "-e", new + "^{commit}"], "finding the commit")
                reqs_changed = self.run_cmd(["git", "diff", "--quiet", old, new, "--",
                                             "requirements.txt"], cwd=self.root, timeout=60)[0] != 0
                self.sh(["git", "reset", "-q", "--hard", new], "switching code")
                self.log(f"   code {old[:7]} -> {new[:7]}")

            self.log("4/8 Python packages")
            if reqs_changed:
                self.sh([sys.executable, "-m", "pip", "install", "-q", "-r", "requirements.txt"],
                        "installing packages (needs internet on the hotspot)", timeout=1800)
                self.log("   requirements installed")
            else:
                self.log("   unchanged")

            self.log("5/8 models")
            new_onnx = files.get("models/rgb_model.onnx", {}).get("sha256")
            cur_onnx = os.path.join(self.models, "rgb_model.onnx")
            if new_onnx and os.path.exists(cur_onnx) and up.sha256_file(cur_onnx) != new_onnx \
                    and "models/rgb_model.hef" not in files:
                for stale in ("rgb_model.hef", "rgb_model.hailo.json"):
                    p = os.path.join(self.models, stale)
                    if os.path.exists(p):
                        os.remove(p)
                        self.log(f"   removed {stale} (made for the previous model)")
            os.makedirs(self.models, exist_ok=True)
            for name in files:
                if name.startswith("models/"):
                    shutil.copy2(os.path.join(incoming, "models", name[7:]),
                                 os.path.join(self.models, name[7:]))
            self.log(f"   {sum(n.startswith('models/') for n in files)} model files installed")

            self.log("6/8 ESP32 firmware")
            fw = files.get("firmware/esp32.bin")
            if fw and fw["sha256"] != st.get("esp32_sha"):
                self._flash(os.path.join(incoming, "firmware", "esp32.bin"))
                flashed = True
                prev = os.path.join(self.work, "esp32-current.bin")
                if os.path.exists(prev):
                    shutil.copy2(prev, os.path.join(self.work, "esp32-previous.bin"))
                shutil.copy2(os.path.join(incoming, "firmware", "esp32.bin"), prev)
                st["esp32_previous_sha"], st["esp32_sha"] = st.get("esp32_sha", ""), fw["sha256"]
                self.log("   flashed")
            else:
                self.log("   unchanged" if fw else "   not in this package")

            self.log("7/8 self-check")
            rc, out = self.run_cmd([sys.executable, "scripts/pi_selfcheck.py"], cwd=self.root,
                                   timeout=300)
            for line in out.splitlines():
                if line.startswith("[") or "pass," in line:
                    self.log("   " + line)
            if rc != 0:
                raise StepFailed("self-check failed")

            st.update({"version": manifest.get("version"), "commit": new,
                       "installed": time.strftime("%Y-%m-%d %H:%M")})
            self.save_state(st)
            self.result = "ok"
        except (StepFailed, OSError, subprocess.SubprocessError) as exc:
            self.log(f"FAILED: {exc}")
            self._rollback(old, backup, flashed, st)
            self.result = "rolled back"
        finally:
            self.log("8/8 starting the scanner")
            rc, out = self.run_cmd(["sudo", "-n", "systemctl", "start", SERVICE], cwd=self.root,
                                   timeout=60)
            self.log("   scanner started" if rc == 0 else f"   could not start the scanner: {out}")
            shutil.rmtree(incoming, ignore_errors=True)
        if self.result == "ok":
            self.log(f"DONE: version {manifest.get('version')} installed")
            if "code.bundle" in files and self._updater_changed(old, manifest["commit"]):
                self.log("the update page itself changed: it restarts in a few seconds")
                threading.Timer(3.0, lambda: os._exit(0)).start()   # systemd restarts it

    def _flash(self, image):
        if not os.path.exists(ESPTOOL) and not shutil.which(ESPTOOL):
            raise StepFailed(f"esptool not found at {ESPTOOL}")
        self.sh([ESPTOOL, "--chip", "esp32", "--port", ESP32_PORT, "--baud", "115200",
                 "write-flash", "0x10000", image], "flashing the ESP32 (is its USB cable in?)",
                timeout=300)

    def _rollback(self, old, backup, flashed, st):
        self.log("ROLLING BACK to the previous version")
        rc, out = self.run_cmd(["git", "reset", "-q", "--hard", old], cwd=self.root, timeout=120)
        self.log(f"   code back to {old[:7]}" if rc == 0 else f"   code rollback failed: {out}")
        for m in up.MODEL_FILES:
            p, b = os.path.join(self.models, m), os.path.join(backup, "models", m)
            if os.path.exists(b):
                shutil.copy2(b, p)
            elif os.path.exists(p):
                os.remove(p)
        self.log("   models restored")
        if flashed:
            prev = os.path.join(self.work, "esp32-previous.bin")
            if os.path.exists(prev):
                try:
                    self._flash(prev)
                    shutil.copy2(prev, os.path.join(self.work, "esp32-current.bin"))
                    st["esp32_sha"] = st.get("esp32_previous_sha", "")
                    self.log("   ESP32 restored")
                except StepFailed as exc:
                    self.log(f"   ESP32 restore failed: {exc}")
            else:
                self.log("   no earlier ESP32 image saved: the ESP32 keeps the new firmware")
        self.save_state(st)

    def _updater_changed(self, old, new):
        rc, _ = self.run_cmd(["git", "diff", "--quiet", old, new, "--", "pi5/updater.py",
                              "pi5/update_package.py"], cwd=self.root, timeout=60)
        return rc != 0


# ------------------------------------------------------------------------------------------
# Device health


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def _cmd(args, timeout=5):
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def device_health(root=ROOT):
    """Rows (label, value, ok) for the page: the scanner's own snapshot plus the Pi itself."""
    rows = []
    hp = os.path.join(root, os.environ.get("HEALTH_PATH", "pi5/data/health.json"))
    try:
        with open(hp, encoding="utf-8") as f:
            h = json.load(f)
    except (OSError, ValueError):
        h = {}
    scanner = _cmd(["systemctl", "is-active", SERVICE]) or "unknown"
    age = time.time() - float(h.get("time", 0)) if h else None
    fresh = age is not None and age < 90
    rows.append(("Scanner", scanner + ("" if fresh or age is None else
                                      f" (no news for {int(age // 60)} min)"),
                 scanner == "active" and fresh))
    if h:
        rows.append(("Battery", h.get("battery", "unknown"),
                     bool(h.get("charging")) or (h.get("battery_v") or 0) >= 10.2))
        rows.append(("ESP32 link", h.get("esp32_link", "?"), h.get("esp32_link") == "connected"))
        rows.append(("RGB model", h.get("rgb_model", "?"), h.get("rgb_model", "none") != "none"))
        rows.append(("Biosensor", "calibrated" if h.get("biosensor_calibrated")
                     else "not calibrated (left out of diagnosis)", True))
        et = h.get("electrode_test")
        rows.append(("Electrode test",
                     f"{et.get('verdict')} ({et.get('time', '')}), real reading > "
                     f"{float(et.get('limit_ua') or 0):.2f} uA" if et else "not run yet (MENU)",
                     bool(et) and et.get("verdict") == "PASS"))
        deg = h.get("degraded") or []
        rows.append(("Subsystems", "all OK" if not deg else "; ".join(deg), not deg))
        ls = h.get("last_scan")
        if ls and ls.get("id"):
            conf = ls.get("confidence")
            rows.append(("Last scan", f"{ls.get('diagnosis')}"
                         + (f" {100 * float(conf):.0f}%" if conf is not None else ""), True))
    t = _read("/sys/class/thermal/thermal_zone0/temp")
    if t:
        c = int(t) / 1000
        rows.append(("CPU temperature", f"{c:.0f} C", c < 75))
    thr = _cmd(["vcgencmd", "get_throttled"])
    if thr:
        bits = int(thr.split("=")[-1], 16)
        now_bad = bits & 0xF
        text = "OK" if bits == 0 else " ".join(
            x for x in ("UNDER-VOLTAGE now" if bits & 0x1 else "",
                        "throttled now" if bits & 0x4 else "",
                        "(under-voltage earlier)" if bits & 0x10000 else "") if x)
        rows.append(("Power / throttling", text, not now_bad))
    try:
        import psutil
        vm = psutil.virtual_memory()
        rows.append(("Memory", f"{vm.percent:.0f}% used", vm.percent < 90))
    except ImportError:
        pass
    du = shutil.disk_usage(root)
    rows.append(("Storage free", f"{du.free / 1e9:.1f} GB", du.free > 1e9))
    up = _read("/proc/uptime")
    if up:
        s = int(float(up.split()[0]))
        rows.append(("Uptime", f"{s // 3600} h {s % 3600 // 60} min", True))
    ssid = _cmd(["iwgetid", "-r"])
    if ssid:
        lines = _read("/proc/net/wireless").splitlines()
        sig = lines[2].split()[2].rstrip(".") if len(lines) > 2 else ""
        rows.append(("WiFi", ssid + (f", signal {sig}/70" if sig else ""), True))
    hailo = os.path.exists("/dev/hailo0")
    rows.append(("Hailo-8", "present" if hailo else "not detected", hailo))
    return rows


# ------------------------------------------------------------------------------------------
# Web page


PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Scanner update</title>
<style>:root{{--bg:#f6f7f5;--ink:#1c2420;--muted:#5d6a63;--line:#d9dfdb;--acc:#1f7a4d;--bad:#b3261e}}
@media (prefers-color-scheme:dark){{:root{{--bg:#141917;--ink:#e8ede9;--muted:#9aa8a0;--line:#2c3631;--acc:#4fbf86;--bad:#ff8a80}}}}
body{{margin:0;background:var(--bg);color:var(--ink);font:16px/1.45 system-ui,sans-serif}}
main{{max-width:560px;margin:0 auto;padding:16px}}h1{{font-size:22px;margin:8px 0}}.muted{{color:var(--muted);font-size:14px}}
input,button{{font:inherit;padding:12px;border-radius:10px;border:1px solid var(--line);background:transparent;color:var(--ink);width:100%;box-sizing:border-box;margin:6px 0}}
button{{background:var(--acc);color:#fff;border:0;font-weight:600}}button:disabled{{opacity:.5}}
pre{{background:#0e1311;color:#d8e6dd;padding:12px;border-radius:10px;white-space:pre-wrap;font-size:13px;min-height:80px}}
.bad{{color:var(--bad)}}table{{width:100%;font-size:14px}}td{{padding:3px 0}}</style></head><body><main>{body}</main></body></html>"""

LOGIN = """<h1>Scanner update</h1><p class="muted">Rice Plant Health Scanner. Team only.</p>{msg}
<form method="post" action="/login"><input type="password" name="password" placeholder="Update password"
autocomplete="current-password" required><button>Sign in</button></form>"""

HOME = """<h1>Scanner update</h1>
<table><tr><td class="muted">Code</td><td>{commit}</td></tr><tr><td class="muted">Package</td><td>{package}</td></tr>
<tr><td class="muted">Installed</td><td>{installed}</td></tr><tr><td class="muted">ESP32 image</td><td>{esp32}</td></tr></table>
<p class="muted">Choose the <b>ricescanner-update-....zip</b> downloaded from the project website
(Team sign-in &rarr; Updates). Keep the scanner switched on until it says DONE.</p>
<input type="file" id="f" accept=".zip"><button id="go" disabled>Install</button>
<pre id="log">{log}</pre>
<h1 style="margin-top:24px">Device health</h1>
<table id="health">{health}</table>
<p class="muted">Refreshes every 10 s.</p>
<p><a href="/logout">Sign out</a></p>
<script>
const f=document.getElementById('f'),go=document.getElementById('go'),log=document.getElementById('log');
f.onchange=()=>{{go.disabled=!f.files.length}};
go.onclick=()=>{{go.disabled=true;const x=new XMLHttpRequest();x.open('POST','/upload');
 x.upload.onprogress=e=>{{if(e.lengthComputable)log.textContent='uploading '+Math.round(100*e.loaded/e.total)+'%'}};
 x.onload=()=>{{if(x.status!==202){{log.textContent='Not accepted: '+x.responseText;go.disabled=false;return}}poll()}};
 x.onerror=()=>{{log.textContent='Upload failed: check the hotspot connection';go.disabled=false}};
 const d=new FormData();d.append('file',f.files[0]);x.send(d)}};
function poll(){{fetch('/api/status').then(r=>r.json()).then(s=>{{log.textContent=s.log.join('\\n');
 if(s.busy)setTimeout(poll,1500);else{{go.disabled=false;
  log.textContent+='\\n\\n'+(s.result==='ok'?'DONE':s.result==='rolled back'?'NOT INSTALLED: the previous version is running again':'NOT INSTALLED')}}}})
 .catch(()=>setTimeout(poll,3000))}}
function health(){{fetch('/api/health').then(r=>r.json()).then(rows=>{{
 document.getElementById('health').innerHTML=rows.map(r=>'<tr><td class="muted">'+esc(r[0])+'</td><td'+(r[2]?'':' class="bad"')+'>'+esc(r[1])+'</td></tr>').join('')}}).catch(()=>{{}})}}
function esc(s){{return String(s).replace(/[<>&]/g,c=>({{'<':'&lt;','>':'&gt;','&':'&amp;'}})[c])}}
setInterval(health,10000);
{autopoll}
</script>"""


def create_app(updater: Updater | None = None, password: str = PASSWORD):
    from flask import Flask, Response, redirect, request, session

    app = Flask(__name__)
    app.secret_key = _secret()
    app.config.update(MAX_CONTENT_LENGTH=up.MAX_BYTES, SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE="Strict")
    upd = updater or Updater()

    def page(body, status=200):
        return Response(PAGE.format(body=body), status, mimetype="text/html",
                        headers={"Cache-Control": "no-store"})

    def signed_in(f):
        @wraps(f)
        def wrapper(*a, **k):
            if not session.get("ok"):
                return redirect("/login") if request.method == "GET" else ("sign in first", 401)
            return f(*a, **k)
        return wrapper

    @app.get("/login")
    def login_page():
        if not password:
            return page("<h1>Scanner update</h1><p>Not set up: no UPDATER_PASSWORD on the scanner.</p>", 503)
        return page(LOGIN.format(msg=""))

    @app.post("/login")
    def login():
        if password and hmac.compare_digest(request.form.get("password", "").encode(), password.encode()):
            session["ok"] = True
            return redirect("/")
        time.sleep(1.5)
        return page(LOGIN.format(msg='<p class="bad">Wrong password.</p>'), 401)

    @app.get("/logout")
    def logout():
        session.clear()
        return redirect("/login")

    @app.get("/")
    @signed_in
    def home():
        import html
        cur = upd.current()
        health = "".join(
            f'<tr><td class="muted">{html.escape(a)}</td>'
            f'<td{"" if ok else " class=bad"}>{html.escape(str(b))}</td></tr>'
            for a, b, ok in device_health(upd.root))
        return page(HOME.format(**{k: html.escape(str(v) or "-") for k, v in cur.items()},
                                health=health,
                                log=html.escape("\n".join(upd.log_lines)),
                                autopoll="poll();" if upd.busy else ""))

    @app.get("/api/health")
    @signed_in
    def health():
        return json.dumps(device_health(upd.root)), 200, {"Content-Type": "application/json"}

    @app.get("/api/status")
    @signed_in
    def status():
        return {"busy": upd.busy, "result": upd.result, "log": upd.log_lines[-200:]}

    @app.post("/upload")
    @signed_in
    def upload():
        f = request.files.get("file")
        if not f or not f.filename.lower().endswith(".zip"):
            return "choose the update .zip file", 400
        if upd.busy:
            return "an update is already running", 409
        os.makedirs(upd.work, exist_ok=True)
        dest = os.path.join(upd.work, "upload.zip")
        f.save(dest)
        upd.busy, upd.result, upd.log_lines = True, "", ["received, checking..."]

        def run():
            upd.busy = False          # apply() takes the flag itself
            try:
                upd.apply(dest)
            except StepFailed as exc:
                upd.log(str(exc))
        threading.Thread(target=run, daemon=True).start()
        return "accepted", 202

    return app


def _secret():
    path = os.path.join(CONF_DIR, "updater.secret")
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        s = secrets.token_bytes(32)
        try:
            os.makedirs(CONF_DIR, exist_ok=True)
            with open(path, "wb") as f:
                f.write(s)
            os.chmod(path, 0o600)
        except OSError:
            pass
        return s


if __name__ == "__main__":
    create_app().run(host="0.0.0.0", port=PORT, threaded=True)
