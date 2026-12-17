#!/usr/bin/env python3
"""label_photos.py -- label the farm photos, one click per photo, in a browser.

The farm photos are private, so this runs only on the computer that holds
them: a small web page on http://localhost, nothing uploaded anywhere.
Labels are saved after every click to a CSV next to the photos, so the work
can stop and resume at any time.

    python scripts/label_photos.py
    python scripts/label_photos.py --dir "path/to/photos" --port 8765
    python scripts/label_photos.py --dir training/dataset/device/images --suffix _rgb.png

Keyboard: the key shown on a button picks it, Left/Right move between photos,
U jumps to the next unlabelled photo.

The label must come from someone who knows rice diseases (an agriculturist
or a trained eye), never from the scanner's own guess: a model trained on its
own answers only learns its own mistakes.
"""
import argparse
import csv
import html
import json
import os
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DIR = os.path.join(ROOT, "training", "dataset", "raw", "from real farm",
                           "PALAY IMAGE PARTICIPANT 1")

# (key, stored value, button text). The first five are what the scanner's
# model knows; the rest are kept so a photo is never forced into a wrong box.
LABELS = [
    ("1", "healthy", "Healthy"),
    ("2", "rice_blast", "Rice blast (leaf)"),
    ("3", "bacterial_leaf_blight", "Bacterial leaf blight"),
    ("4", "bacterial_leaf_streak", "Bacterial leaf streak"),
    ("5", "brown_spot", "Brown spot"),
    ("6", "tungro", "Tungro"),
    ("7", "leaf_scald", "Leaf scald"),
    ("8", "bacterial_panicle_blight", "Bacterial panicle blight / grain rot"),
    ("9", "stem_borer", "Stem borer (dead heart / white head)"),
    ("0", "hispa", "Rice hispa"),
    ("q", "leaf_folder", "Rice leaf folder"),
    ("w", "nitrogen_deficiency", "Nitrogen deficiency"),
    ("e", "other_nutrient_deficiency", "Other nutrient deficiency"),
    # Not in the model yet (no training photos): labelled now so they can be added.
    ("r", "neck_blast", "Neck / panicle blast"),
    ("t", "sheath_blight", "Sheath blight"),
    ("y", "sheath_rot", "Sheath rot"),
    ("i", "false_smut", "False smut"),
    ("o", "rice_bug", "Rice bug / stink bug damage"),
    ("p", "other_insect", "Other insect damage"),
    ("a", "water_deficit", "Water deficit"),
    ("s", "heat_stress", "Heat stress"),
    ("d", "other_problem", "Other problem"),
    ("f", "not_rice", "Not rice (weed, grass)"),
    ("z", "unclear", "Can't tell / bad photo"),
]
FIELDS = ["file", "label", "labelled_by", "note", "time"]


class Store:
    def __init__(self, photo_dir, out, suffix=None):
        self.dir = photo_dir
        self.out = out
        ends = (suffix.lower(),) if suffix else (".jpg", ".jpeg", ".png")
        self.files = sorted(f for f in os.listdir(photo_dir) if f.lower().endswith(ends))
        self.rows = {}
        if os.path.exists(out):
            with open(out, newline="", encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    self.rows[r["file"]] = r
        self.lock = threading.Lock()

    def save(self, file, label, who, note):
        with self.lock:
            if label:
                self.rows[file] = {"file": file, "label": label, "labelled_by": who,
                                   "note": note, "time": time.strftime("%Y-%m-%d %H:%M")}
            else:
                self.rows.pop(file, None)
            tmp = self.out + ".tmp"
            with open(tmp, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, FIELDS)
                w.writeheader()
                for name in self.files:
                    if name in self.rows:
                        w.writerow({k: self.rows[name].get(k, "") for k in FIELDS})
            os.replace(tmp, self.out)     # never a half-written CSV


PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Farm photo labels</title><style>
:root{--bg:#f6f7f5;--ink:#1c2420;--muted:#5d6a63;--line:#d9dfdb;--acc:#1f7a4d;--card:#fff}
@media (prefers-color-scheme:dark){:root{--bg:#141917;--ink:#e8ede9;--muted:#9aa8a0;--line:#2c3631;--acc:#4fbf86;--card:#1c2320}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.4 system-ui,sans-serif}
header{display:flex;gap:12px;align-items:center;flex-wrap:wrap;padding:10px 16px;border-bottom:1px solid var(--line)}
header b{font-size:16px}.bar{flex:1;min-width:160px;height:8px;background:var(--line);border-radius:4px;overflow:hidden}
.bar i{display:block;height:100%;background:var(--acc)}main{display:grid;grid-template-columns:1fr 300px;gap:16px;padding:16px}
@media (max-width:800px){main{grid-template-columns:1fr}}
.photo{background:#000;border-radius:10px;display:flex;align-items:center;justify-content:center;min-height:60vh;overflow:hidden}
.photo img{max-width:100%;max-height:78vh;cursor:zoom-in}.photo img.zoom{max-width:none;max-height:none;cursor:zoom-out}
.side{display:flex;flex-direction:column;gap:8px}.btn{display:flex;gap:8px;align-items:center;padding:10px 12px;border:1px solid var(--line);
border-radius:8px;background:var(--card);color:var(--ink);font:inherit;text-align:left;cursor:pointer}
.btn kbd{font:12px monospace;border:1px solid var(--line);border-radius:4px;padding:1px 6px;color:var(--muted)}
.btn.on{border-color:var(--acc);outline:2px solid var(--acc)}.nav{display:flex;gap:8px}.nav .btn{flex:1;justify-content:center}
input{font:inherit;padding:8px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--ink);width:100%}
.muted{color:var(--muted);font-size:13px}</style></head><body>
<header><b>Farm photo labels</b><span id="count" class="muted"></span><div class="bar"><i id="prog"></i></div>
<input id="who" placeholder="Your name (who is labelling)" style="max-width:240px"></header>
<main><div class="photo"><img id="img" alt="farm photo"></div><div class="side">
<div id="name" class="muted"></div><div id="btns" class="side"></div>
<input id="note" placeholder="Note (optional)">
<div class="nav"><button class="btn" id="prev">&larr; Back</button><button class="btn" id="next">Next &rarr;</button></div>
<button class="btn" id="unl" style="justify-content:center">Next unlabelled (U)</button>
<button class="btn" id="clr" style="justify-content:center">Clear this label</button>
<p class="muted">Saved after every click to<br><code>__OUT__</code><br>Click the photo to zoom.</p>
</div></main><script>
const LABELS=__LABELS__;let files=[],rows={},i=0;
const $=id=>document.getElementById(id);
try{$('who').value=localStorage.getItem('who')||''}catch(e){}
$('who').onchange=()=>{try{localStorage.setItem('who',$('who').value)}catch(e){}};
LABELS.forEach(([k,v,t])=>{const b=document.createElement('button');b.className='btn';b.dataset.v=v;
 b.innerHTML='<kbd>'+k+'</kbd>'+t;b.onclick=()=>pick(v);$('btns').appendChild(b)});
async function load(){const r=await fetch('/api/state');const s=await r.json();files=s.files;rows=s.rows;
 i=Math.max(0,files.findIndex(f=>!rows[f]));show()}
function show(){const f=files[i];$('img').src='/photo/'+encodeURIComponent(f);$('img').classList.remove('zoom');
 $('name').textContent=(i+1)+' / '+files.length+'  ·  '+f;const r=rows[f]||{};$('note').value=r.note||'';
 document.querySelectorAll('#btns .btn').forEach(b=>b.classList.toggle('on',b.dataset.v===r.label));
 const n=Object.keys(rows).length;$('count').textContent=n+' of '+files.length+' labelled';
 $('prog').style.width=(100*n/files.length)+'%'}
async function save(label){const f=files[i];const body={file:f,label,who:$('who').value,note:$('note').value};
 const r=await fetch('/api/label',{method:'POST',body:JSON.stringify(body)});if(!r.ok){alert('Not saved: '+await r.text());return false}
 if(label)rows[f]={label,note:body.note};else delete rows[f];return true}
async function pick(v){if(!$('who').value.trim()){alert('Type your name first, so the labels say who made them.');$('who').focus();return}
 if(await save(v)){if(i<files.length-1)i++;show()}}
$('prev').onclick=()=>{if(i>0){i--;show()}};$('next').onclick=()=>{if(i<files.length-1){i++;show()}};
$('unl').onclick=()=>{const j=files.findIndex((f,k)=>k>i&&!rows[f]);const k=j<0?files.findIndex(f=>!rows[f]):j;if(k>=0){i=k;show()}};
$('clr').onclick=async()=>{if(await save('')) show()};$('img').onclick=()=>$('img').classList.toggle('zoom');
document.onkeydown=e=>{if(e.target.tagName==='INPUT')return;const l=LABELS.find(x=>x[0]===e.key);
 if(l)pick(l[1]);else if(e.key==='ArrowLeft')$('prev').click();else if(e.key==='ArrowRight')$('next').click();
 else if(e.key.toLowerCase()==='u')$('unl').click()};load();
</script></body></html>"""


def make_handler(store):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype):
            data = body if isinstance(body, bytes) else body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = urllib.parse.unquote(urllib.parse.urlparse(self.path).path)
            if path == "/":
                page = (PAGE.replace("__LABELS__", json.dumps(LABELS))
                        .replace("__OUT__", html.escape(store.out)))
                return self._send(200, page, "text/html; charset=utf-8")
            if path == "/api/state":
                rows = {k: {"label": v["label"], "note": v.get("note", "")}
                        for k, v in store.rows.items()}
                return self._send(200, json.dumps({"files": store.files, "rows": rows}),
                                  "application/json")
            if path.startswith("/photo/"):
                name = path[len("/photo/"):]
                if name not in store.files:          # only the listed photos, no paths
                    return self._send(404, "not found", "text/plain")
                with open(os.path.join(store.dir, name), "rb") as f:
                    return self._send(200, f.read(), "image/jpeg")
            self._send(404, "not found", "text/plain")

        def do_POST(self):
            if self.path != "/api/label":
                return self._send(404, "not found", "text/plain")
            try:
                n = int(self.headers.get("Content-Length", 0))
                d = json.loads(self.rfile.read(n))
                valid = {v for _, v, _ in LABELS}
                if d["file"] not in store.files or (d["label"] and d["label"] not in valid):
                    return self._send(400, "bad label or file", "text/plain")
                store.save(d["file"], d["label"], str(d.get("who", ""))[:60],
                           str(d.get("note", ""))[:200])
                self._send(200, "ok", "text/plain")
            except Exception as exc:  # noqa: BLE001
                self._send(500, str(exc), "text/plain")
    return H


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dir", default=DEFAULT_DIR, help="folder of photos")
    ap.add_argument("--out", help="CSV to write (default: labels.csv in --dir)")
    ap.add_argument("--suffix", help="only files ending in this, e.g. _rgb.png for scanner captures")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    store = Store(a.dir, a.out or os.path.join(a.dir, "labels.csv"), a.suffix)
    # 127.0.0.1 only: the photos are private and must not be served to the network.
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), make_handler(store))
    url = f"http://127.0.0.1:{a.port}/"
    print(f"{len(store.files)} photos, {len(store.rows)} already labelled")
    print(f"labels saved to: {store.out}")
    print(f"open {url}   (Ctrl+C to stop)")
    if not a.no_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped; labels are saved")


if __name__ == "__main__":
    main()
