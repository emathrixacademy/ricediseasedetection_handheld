"""The "Sample tests" page: real public photos through the scanner's real model.

Reads samples/samples.json written by training/sample_tests.py. Nothing is
computed here: every number on the page was produced by that script.
"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
SAMPLES_DIR = HERE / "samples"
SAMPLE_FILE = re.compile(r"^(sample_\d{2}_(rgb\.jpg|index\.png)|samples\.json)$")
LABELS = {"healthy": "Healthy", "rice_blast": "Rice blast",
          "bacterial_leaf_blight": "Bacterial leaf blight"}

SAMPLES_CSS = """
.sample{border:1px solid var(--line);border-left:6px solid var(--bad);border-radius:14px;
padding:14px 16px;margin:18px 0}
.sample.ok{border-left-color:var(--brand)}
.sample h2{margin:0 0 10px;font-size:19px;display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.badge{font-size:12.5px;font-weight:600;padding:2px 10px;border-radius:999px;background:#fde3e3;color:#9b1c1c}
.ok .badge{background:#ddf3e5;color:#17663a}
.pics{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.pics img{width:100%;border-radius:8px;display:block;aspect-ratio:3/4;object-fit:cover}
.pics figcaption{font-size:12px;color:var(--muted);margin-top:4px}
.sample table{margin-top:10px}
.bars{margin:10px 0}
.bar{display:grid;grid-template-columns:150px 1fr 48px;gap:8px;align-items:center;font-size:13px;margin:4px 0}
.bar span.track{height:9px;border-radius:5px;background:var(--line);overflow:hidden}
.bar span.fill{display:block;height:100%;background:var(--brand)}
.bar b{text-align:right}
.read{background:var(--tint);border-radius:10px;padding:10px 12px;font-size:14.5px;margin-top:8px}
.foot{font-size:12px;color:var(--muted);margin-top:8px}
.metrics{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px;margin:10px 0}
.metric{border:1px solid var(--line);border-radius:12px;padding:10px 12px}
.metric b{display:block;font-size:22px;color:var(--brand)}
.metric span{font-size:13px;color:var(--muted)}
@media (max-width:560px){.bar{grid-template-columns:110px 1fr 42px}}
"""


def load() -> dict | None:
    try:
        return json.loads((SAMPLES_DIR / "samples.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _e(s: object) -> str:
    return html.escape(str(s))


def _idx(s: dict) -> str:
    i = s.get("index", {})
    return f'{i["vari_mean"]:+.2f}' if "vari_mean" in i else "not measured (too little plant tissue)"


def _spot(s: dict) -> str:
    i = s.get("index", {})
    if "vari_spot" not in i:
        return "none measured"
    return f'{i["vari_spot"]:+.2f}, {i["spot_drop"]:.2f} below the plant average (green +)'


def _card(s: dict, classes: list[str]) -> str:
    ok = s["correct"]
    truth, pred = LABELS[s["dataset_label"]], LABELS[s["predicted"]]
    bars = "".join(
        f'<div class="bar"><span>{_e(LABELS[c])}</span><span class="track"><span class="fill" '
        f'style="width:{100 * s["probabilities"][c]:.1f}%"></span></span>'
        f'<b>{100 * s["probabilities"][c]:.0f}%</b></div>' for c in classes)
    adv = s["advice"]
    advice = (f'<b>{_e(adv["title"])}</b>: ' + "; ".join(_e(a) for a in adv["actions"])
              + ("" if adv.get("reviewed") else ' <span class="muted">(draft advice)</span>'))
    col = s["colour"]
    n = s["n"]
    return f"""<article class="sample{' ok' if ok else ''}" id="s{n}">
<h2>Sample {n} <span class="badge">{'Matches the dataset label' if ok else 'Does not match'}</span></h2>
<div class="pics">
<figure style="margin:0"><img src="/samples/sample_{n:02d}_rgb.jpg" alt="Rice leaf photo, sample {n}" loading="lazy">
<figcaption>Photo (Paddy Doctor dataset, smartphone, field)</figcaption></figure>
<figure style="margin:0"><img src="/samples/sample_{n:02d}_index.png" alt="Vegetation index map, sample {n}" loading="lazy">
<figcaption>Vegetation index (VARI) from the photo's colours: yellow = green and vigorous, violet =
discoloured; white outline = plant area measured, green + = most discoloured spot (5 &times; 5 pixel
average). The scanner's NoIR camera gives true NDVI.</figcaption></figure>
</div>
<div class="wrap"><table>
<tr><td>Label given by the dataset's authors</td><td><b>{_e(truth)}</b></td></tr>
<tr><td>Model output</td><td><b>{_e(pred)}</b>, confidence {100 * s["confidence"]:.0f}%</td></tr>
<tr><td>Plant pixels that are yellow or brown</td><td>{col["yellow_brown_pct"]:.0f}% (plant pixels: {col["plant_cover_pct"]:.0f}% of the photo)</td></tr>
<tr><td>Vegetation index (VARI), plant average</td><td>{_idx(s)}</td></tr>
<tr><td>Most discoloured spot</td><td>{_spot(s)}</td></tr>
<tr><td>What the scanner would advise</td><td>{advice}</td></tr>
</table></div>
<div class="bars">{bars}</div>
<div class="read"><b>Reading:</b> {_e(s["reading"])}</div>
<div class="foot">File {_e(s["source_file"])} &middot; test group {_e(s["group"])}</div>
</article>"""


def body() -> str:
    d = load()
    if not d:
        return "<h1>Sample tests</h1><p>No sample results have been published yet.</p>"
    classes = d["model"]["classes"]
    t = d["test"]
    order = ["healthy", "rice_blast", "bacterial_leaf_blight"]
    idx = {c: i for i, c in enumerate(classes)}
    cm = t["confusion"]
    cm_rows = "".join(
        f"<tr><th>{_e(LABELS[a])}</th>" + "".join(
            f'<td class="n">{cm[idx[a]][idx[b]]}</td>' for b in order) + "</tr>" for a in order)
    per = "".join(
        f'<div class="metric"><b>{100 * t["per_class"][c]["recall"]:.0f}%</b>'
        f'<span>{_e(LABELS[c])} found (recall), {t["per_class"][c]["test_photos"]} test photos</span></div>'
        for c in order)
    sp = d["split"]
    split_rows = "".join(
        f'<tr><td>{_e(LABELS[c])}</td><td class="n">{sp[c]["photos"]}</td><td class="n">{sp[c]["groups"]}</td>'
        f'<td class="n">{sp[c]["train"]}</td><td class="n">{sp[c]["val"]}</td><td class="n">{sp[c]["test"]}</td></tr>'
        for c in order)
    matched = sum(s["correct"] for s in d["samples"])
    cards = "".join(_card(s, order) for s in d["samples"])
    ds = d["dataset"]
    return f"""<p><a href="/">&larr; Project page</a></p>
<h1>Sample tests on real photos</h1>
<p class="muted">The scanner's colour-image model, trained and tested on real rice-leaf photos
from a public dataset. Run on {_e(d["created"])}.</p>
<p class="note"><b>What this is, and what it is not.</b> These are real field photos and the
model's real answers on photos it never saw during training. It is a <b>stand-in</b> for the
scanner: the photos come from another camera and another country, only the colour model is
tested (the public photos have no near-infrared image and no biosensor reading), and only
three of the scanner's six conditions have public photos. Nitrogen deficiency, water deficit and
heat stress need the research team's own field captures. Labels are the dataset authors', not
re-checked by an agriculturist.</p>

<h2>Test result</h2>
<div class="metrics"><div class="metric"><b>{100 * t["accuracy"]:.0f}%</b><span>correct on {t["photos"]}
unseen test photos</span></div>{per}</div>
<h3>Confusion matrix (rows: dataset label, columns: model output)</h3>
<div class="wrap"><table><tr><th></th>{''.join(f'<th class="n">{_e(LABELS[b])}</th>' for b in order)}</tr>{cm_rows}</table></div>

<h3>How the test was done</h3>
<ol>
<li>Photos: {_e(ds["name"])}. {_e(ds["note"])}</li>
<li>Near-duplicate photos (repeated shots of one leaf) were grouped, and whole groups were split
70 / 15 / 15 into training, validation and test, so no leaf is in both training and test.</li>
<li>Model: {_e(d["model"]["architecture"])}, {d["model"]["epochs"]} epochs, input
{_e(d["model"]["input"])}: the same model and training code the scanner uses.</li>
<li>The 10 samples below were picked by rule (classes in turn, groups in turn), without looking at
the model's answers: {matched} of 10 match the dataset label.</li>
<li>The violet map is VARI, a vegetation index computed from each photo's red, green and blue
values, drawn on an inferno colour scale. The public photos have no near-infrared band; on the
scanner the same view comes from the NoIR camera as true NDVI.</li>
<li>The reading text is generated by fixed rules. The colour measurements describe the photo; they
are not agronomic thresholds.</li>
</ol>
<div class="wrap"><table><tr><th>Class</th><th class="n">Photos</th><th class="n">Groups</th>
<th class="n">Train</th><th class="n">Validation</th><th class="n">Test</th></tr>{split_rows}</table></div>
<p class="muted">Dataset: {_e(ds["citation"])} Source: <a href="{_e(ds["source"])}">{_e(ds["source"])}</a>.</p>

<h2>Samples</h2>
{cards}
<p class="muted">eMathrix Technologies &middot; Rice Plant Health Scanner research prototype. Not a
substitute for an agriculturist's diagnosis.</p>"""
