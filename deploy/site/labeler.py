"""Password-protected page for labelling the private farm photos (/label).

The farm photos are private: they are never in the repository (it is
public) or in the site image. They live on the Railway volume mounted at
DATA_DIR, uploaded with scripts/upload_farm_photos.py, and every label is
written to DATA_DIR/farm_labels.csv on the same volume after each click.

Nothing is served unless LABEL_PASSWORD is set in the service's variables:
without it /label only says the page is not set up. Sign-in sets a cookie
derived from the password, so changing the password signs everyone out.
"""
from __future__ import annotations

import csv
import hashlib
import hmac
import html
import json
import os
import re
import threading
import time
from pathlib import Path

PASSWORD = os.environ.get("LABEL_PASSWORD", "")
USERNAME = os.environ.get("LABEL_USER", "")
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
PHOTOS = DATA_DIR / "farm_photos"
LABELS_CSV = DATA_DIR / "farm_labels.csv"
SUGGEST = DATA_DIR / "farm_suggestions.json"
UPDATES = DATA_DIR / "updates"                 # signed scanner update files (scripts/make_update.py)
UPDATE_NAME = re.compile(r"^ricescanner-update-[0-9a-f]{7}(-pi|-esp32)?\.zip$")
KEEP_UPDATES = 5   # the model's guesses (scripts/suggest_labels.py)
COOKIE = "rs_label"
NAME_OK = re.compile(r"^[A-Za-z0-9_.-]{1,120}\.(jpe?g|png)$", re.I)
# "suggested": what the model proposed when the person labelled the photo, so
# it can be measured later how often people just accepted the suggestion.
FIELDS = ["file", "label", "labelled_by", "note", "time", "suggested"]

# (key, stored value, button text): the model's classes first, then the
# rest, so a photo is never forced into a wrong box.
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
VALID = {v for _, v, _ in LABELS}
_lock = threading.Lock()


def enabled() -> bool:
    return bool(PASSWORD)


def _token() -> str:
    return hmac.new((USERNAME + "|" + PASSWORD).encode(), b"rice-scanner-labels",
                    hashlib.sha256).hexdigest()


def password_ok(given: str) -> bool:
    return enabled() and hmac.compare_digest(given.encode(), PASSWORD.encode())


def login_ok(user: str, given: str) -> bool:
    """Username (LABEL_USER, if set) and password must both match."""
    user_ok = hmac.compare_digest(user.strip().lower().encode(), USERNAME.lower().encode())
    return password_ok(given) and (user_ok or not USERNAME)


def signed_in(cookie_header: str) -> bool:
    if not enabled():
        return False
    for part in (cookie_header or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == COOKIE and hmac.compare_digest(v, _token()):
            return True
    return False


def cookie_value(clear: bool = False) -> str:
    v = "" if clear else _token()
    age = 0 if clear else 30 * 24 * 3600
    return f"{COOKIE}={v}; Path=/label; Max-Age={age}; HttpOnly; Secure; SameSite=Strict"


def photos() -> list[str]:
    if not PHOTOS.is_dir():
        return []
    return sorted(p.name for p in PHOTOS.iterdir() if NAME_OK.match(p.name))


def read_labels() -> dict:
    if not LABELS_CSV.is_file():
        return {}
    with LABELS_CSV.open(newline="", encoding="utf-8") as f:
        return {r["file"]: r for r in csv.DictReader(f)}


def save_label(file: str, label: str, who: str, note: str, suggested: str = "") -> None:
    with _lock:
        rows = read_labels()
        if label:
            rows[file] = {"file": file, "label": label, "labelled_by": who[:60],
                          "note": note[:200], "time": time.strftime("%Y-%m-%d %H:%M"),
                          "suggested": suggested if suggested in VALID else ""}
        else:
            rows.pop(file, None)
        tmp = LABELS_CSV.with_suffix(".tmp")
        with tmp.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, FIELDS)
            w.writeheader()
            for name in sorted(rows):
                w.writerow({k: rows[name].get(k, "") for k in FIELDS})
        os.replace(tmp, LABELS_CSV)        # never a half-written file


def save_photo(name: str, data: bytes) -> str:
    if not NAME_OK.match(name):
        raise ValueError("bad file name")
    if not (data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n"):
        raise ValueError("not a JPEG or PNG")
    PHOTOS.mkdir(parents=True, exist_ok=True)
    (PHOTOS / name).write_bytes(data)
    return name


def read_suggestions() -> dict:
    try:
        return json.loads(SUGGEST.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_suggestions(body: bytes) -> int:
    """{photo: {"label": ..., "confidence": 0..1}} from scripts/suggest_labels.py."""
    data = json.loads(body)
    clean = {}
    for name, v in data.items():
        if NAME_OK.match(name) and isinstance(v, dict) and v.get("label") in VALID:
            clean[name] = {"label": v["label"], "confidence": round(float(v.get("confidence", 0)), 3)}
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SUGGEST.with_suffix(".tmp")
    tmp.write_text(json.dumps(clean), encoding="utf-8")
    os.replace(tmp, SUGGEST)
    return len(clean)


def state() -> str:
    rows = {k: {"label": v["label"], "note": v.get("note", "")} for k, v in read_labels().items()}
    return json.dumps({"files": photos(), "rows": rows, "suggest": read_suggestions()})


def updates() -> list[dict]:
    """The update files on the volume, newest first."""
    if not UPDATES.is_dir():
        return []
    files = [p for p in UPDATES.iterdir() if UPDATE_NAME.match(p.name)]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return [{"name": p.name, "mb": round(p.stat().st_size / 1e6, 1),
             "time": time.strftime("%Y-%m-%d %H:%M", time.localtime(p.stat().st_mtime))}
            for p in files]


def save_update(name: str, data: bytes) -> str:
    if not UPDATE_NAME.match(name):
        raise ValueError("bad update file name")
    if data[:4] != b"PK\x03\x04":
        raise ValueError("not a zip file")
    UPDATES.mkdir(parents=True, exist_ok=True)
    tmp = UPDATES / (name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, UPDATES / name)
    for old in updates()[KEEP_UPDATES:]:         # keep the newest few
        (UPDATES / old["name"]).unlink(missing_ok=True)
    return name


UPLOAD_JS = """<script>
const uf=document.getElementById('uf'),ub=document.getElementById('ub'),us=document.getElementById('us');
uf.onchange=()=>{ub.disabled=!uf.files.length};
ub.onclick=()=>{const f=uf.files[0];ub.disabled=true;const x=new XMLHttpRequest();
 x.open('POST','/label/updates/upload?name='+encodeURIComponent(f.name));
 x.upload.onprogress=e=>{if(e.lengthComputable)us.textContent='Uploading '+Math.round(100*e.loaded/e.total)+'%'};
 x.onload=()=>{us.textContent=x.status===200?'Stored. Reloading...':'Not stored: '+x.responseText;
  if(x.status===200)setTimeout(()=>location.reload(),800);else ub.disabled=false};
 x.onerror=()=>{us.textContent='Upload failed';ub.disabled=false};x.send(f)};
</script>"""


def updates_body() -> str:
    rows = "".join(
        f'<li><a href="/label/updates/{html.escape(u["name"])}" download><b>{html.escape(u["name"])}</b></a>'
        f' <span class="muted">{u["mb"]} MB &middot; {u["time"]}</span></li>' for u in updates())
    return f"""<h1>Scanner updates</h1>
<p class="muted"><a href="/label">&larr; Photo labelling</a></p>
<p>Newest first. <b>-pi</b>: Raspberry Pi code and models only; <b>-esp32</b>: ESP32 firmware
only; no suffix: both.</p>
{f"<ol>{rows}</ol>" if rows else "<p>No update files yet.</p>"}
<h2>Add an update file</h2>
<p class="muted">Make it on the team's PC with <code>python scripts/make_update.py</code> (it is signed
there; the scanner refuses unsigned files), then choose it here.</p>
<input type="file" id="uf" accept=".zip"><button class="lb" id="ub" disabled>Upload</button>
<p id="us" class="muted"></p>
""" + UPLOAD_JS + """
<h2>How to install at the farm</h2>
<ol><li>On the phone, download the newest file above (keep the phone's internet on for this).</li>
<li>Turn on the phone's hotspot (the scanner's hotspot name and password); switch the scanner on and
wait until it is connected.</li>
<li>On the scanner press <b>MENU</b> until the <b>STATUS</b> screen: it shows the update address,
for example <b>http://10.42.0.23:8090</b>.</li>
<li>Open that address on the phone, sign in with the update password, choose the downloaded file and
press <b>Install</b>. Keep the scanner on until the page says <b>DONE</b> (about 1&ndash;3 minutes;
longer when the ESP32 is updated).</li></ol>
<p class="muted">Every file is signed on the team's PC; the scanner refuses any file that was not.
If anything fails, the scanner goes back to the version it had.</p>"""


def labels_csv_bytes() -> bytes:
    return LABELS_CSV.read_bytes() if LABELS_CSV.is_file() else (",".join(FIELDS) + "\n").encode()


# ------------------------------------------------------------------------------------------
# pages

LOGIN = """<h1>Photo labelling</h1>
<p class="muted">Team only. The farm photos are private.</p>
{msg}<form method="post" action="/label/login" style="display:flex;gap:8px;flex-wrap:wrap">
<input type="hidden" name="next" value="{next}">
<input name="username" placeholder="Username" autocomplete="username" required
style="flex:1;min-width:160px;font:inherit;padding:10px;border:1px solid var(--line);border-radius:10px;background:var(--bg);color:var(--ink)">
<input type="password" name="password" placeholder="Password" autocomplete="current-password" required
style="flex:1;min-width:200px;font:inherit;padding:10px;border:1px solid var(--line);border-radius:10px;background:var(--bg);color:var(--ink)">
<button class="big" style="margin:0;border:0;cursor:pointer;padding:10px 20px">Sign in</button></form>"""

NOT_SET_UP = """<h1>Photo labelling</h1><p>This page is not set up yet.</p>
<p><a href="/">Project page</a></p>"""

APP_CSS = """main.wide{max-width:1200px}
.lab{display:grid;grid-template-columns:1fr 300px;gap:16px}@media (max-width:820px){.lab{grid-template-columns:1fr}}
.photo{background:#000;border-radius:12px;display:flex;align-items:center;justify-content:center;min-height:55vh;overflow:auto}
.photo img{max-width:100%;max-height:78vh;cursor:zoom-in}.photo img.zoom{max-width:none;max-height:none;cursor:zoom-out}
.side{display:flex;flex-direction:column;gap:8px}
.lb{display:flex;gap:8px;align-items:center;padding:10px 12px;border:1px solid var(--line);border-radius:10px;
background:var(--bg);color:var(--ink);font:inherit;text-align:left;cursor:pointer}
.lb kbd{font:12px monospace;border:1px solid var(--line);border-radius:4px;padding:1px 6px;color:var(--muted)}
.lb.on{border-color:var(--brand);outline:2px solid var(--brand)}
.lb.sug{border:2px dashed var(--brand)}.lb .pct{margin-left:auto;font-size:12px;color:var(--muted)}
.sugline{padding:8px 10px;border-radius:10px;background:var(--line);font-size:14px}.row{display:flex;gap:8px}.row .lb{flex:1;justify-content:center}
.lab input{font:inherit;padding:9px;border:1px solid var(--line);border-radius:10px;background:var(--bg);color:var(--ink);width:100%}
.bar{height:8px;background:var(--line);border-radius:4px;overflow:hidden;margin:6px 0 14px}.bar i{display:block;height:100%;background:var(--brand)}"""

APP = """<h1>Photo labelling</h1>
<p class="muted"><span id="count">Loading...</span> &middot; <a href="/label/labels.csv">Download the labels (CSV)</a>
&middot; <a href="/label/updates">Scanner updates</a>
&middot; <a href="#" id="out">Sign out</a></p><div class="bar"><i id="prog"></i></div>
<div class="lab"><div class="photo"><img id="img" alt="farm photo"></div><div class="side">
<input id="who" placeholder="Your name (who is labelling)"><div id="name" class="muted"></div>
<div id="sug" class="sugline" hidden></div>
<div id="btns" class="side"></div><input id="note" placeholder="Note (optional)">
<div class="row"><button class="lb" id="prev">&larr; Back</button><button class="lb" id="next">Next &rarr;</button></div>
<button class="lb" id="unl" style="justify-content:center">Next unlabelled (U)</button>
<button class="lb" id="clr" style="justify-content:center">Clear this label</button>
<p class="muted">Saved after every click. <b>Enter</b> accepts the model's suggestion (dashed box)
&mdash; only if you agree: it is a guess, and a wrong suggestion accepted teaches the model its own
mistake. Keys: the letter or digit on a button picks it, &larr; &rarr; move, U skips to the
next unlabelled photo. Click the photo to zoom.</p></div></div>
<script>
const LABELS=__LABELS__;let files=[],rows={},sug={},i=0;const $=id=>document.getElementById(id);
try{$('who').value=localStorage.getItem('who')||''}catch(e){}
$('who').onchange=()=>{try{localStorage.setItem('who',$('who').value)}catch(e){}};
LABELS.forEach(([k,v,t])=>{const b=document.createElement('button');b.className='lb';b.dataset.v=v;
 b.innerHTML='<kbd>'+k+'</kbd>'+t;b.onclick=()=>pick(v);$('btns').appendChild(b)});
async function load(){const r=await fetch('/label/api/state');if(r.status===401){location.reload();return}
 const s=await r.json();files=s.files;rows=s.rows;sug=s.suggest||{};
 if(!files.length){$('count').textContent='No photos uploaded yet.';return}
 i=Math.max(0,files.findIndex(f=>!rows[f]));show()}
function show(){const f=files[i];$('img').src='/label/photo/'+encodeURIComponent(f);$('img').classList.remove('zoom');
 $('name').textContent=(i+1)+' / '+files.length+'  \\u00b7  '+f;const r=rows[f]||{};$('note').value=r.note||'';
 document.querySelectorAll('#btns .lb').forEach(b=>b.classList.toggle('on',b.dataset.v===r.label));
 const g=sug[f];document.querySelectorAll('#btns .lb').forEach(b=>{b.classList.toggle('sug',!!g&&b.dataset.v===g.label);
  const p=b.querySelector('.pct');if(p)p.remove();if(g&&b.dataset.v===g.label){const q=document.createElement('span');q.className='pct';
  q.textContent=Math.round(100*g.confidence)+'%';b.appendChild(q)}});
 const L=g&&LABELS.find(x=>x[1]===g.label);$('sug').hidden=!g;
 if(g)$('sug').textContent='Model suggests: '+(L?L[2]:g.label)+' ('+Math.round(100*g.confidence)+'%). Press Enter if you agree.';
 const n=Object.keys(rows).length;$('count').textContent=n+' of '+files.length+' labelled';
 $('prog').style.width=(100*n/files.length)+'%';if(i+1<files.length){new Image().src='/label/photo/'+encodeURIComponent(files[i+1])}}
async function save(label){const f=files[i];const body={file:f,label,who:$('who').value,note:$('note').value,
 suggested:(sug[f]||{}).label||''};
 const r=await fetch('/label/api/label',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
 if(!r.ok){alert('Not saved: '+await r.text());return false}
 if(label)rows[f]={label,note:body.note};else delete rows[f];return true}
async function pick(v){if(!$('who').value.trim()){alert('Type your name first, so the labels say who made them.');$('who').focus();return}
 if(await save(v)){if(i<files.length-1)i++;show()}}
$('prev').onclick=()=>{if(i>0){i--;show()}};$('next').onclick=()=>{if(i<files.length-1){i++;show()}};
$('unl').onclick=()=>{const j=files.findIndex((f,k)=>k>i&&!rows[f]);const k=j<0?files.findIndex(f=>!rows[f]):j;if(k>=0){i=k;show()}};
$('clr').onclick=async()=>{if(await save(''))show()};$('img').onclick=()=>$('img').classList.toggle('zoom');
$('out').onclick=async e=>{e.preventDefault();await fetch('/label/logout',{method:'POST'});location.reload()};
document.onkeydown=e=>{if(e.target.tagName==='INPUT')return;const l=LABELS.find(x=>x[0]===e.key);
 if(l)pick(l[1]);else if(e.key==='ArrowLeft')$('prev').click();else if(e.key==='ArrowRight')$('next').click();
 else if(e.key.toLowerCase()==='u')$('unl').click();
 else if(e.key==='Enter'&&sug[files[i]]){e.preventDefault();pick(sug[files[i]].label)}};load();
</script>"""


# Pages a sign-in may return to (never an arbitrary URL).
LOGIN_RETURN = ("/label", "/label/updates")


def safe_next(path: str) -> str:
    return path if path in LOGIN_RETURN else "/label"


def login_body(error: bool = False, next_path: str = "/label") -> str:
    msg = '<p class="note">Wrong username or password.</p>' if error else ""
    return LOGIN.format(msg=msg, next=safe_next(next_path))


def app_body() -> str:
    return APP.replace("__LABELS__", json.dumps(LABELS))


def not_set_up_body() -> str:
    return NOT_SET_UP


def esc(s: str) -> str:
    return html.escape(s)
