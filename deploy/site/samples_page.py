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
          "bacterial_leaf_blight": "Bacterial leaf blight",
          "bacterial_leaf_streak": "Bacterial leaf streak",
          "brown_spot": "Brown spot", "tungro": "Tungro", "leaf_scald": "Leaf scald",
          "bacterial_panicle_blight": "Bacterial panicle blight",
          "stem_borer": "Stem borer (dead heart)", "hispa": "Rice hispa",
          "leaf_folder": "Rice leaf folder",
          "nitrogen_deficiency": "Nitrogen deficiency",
          "other_nutrient_deficiency": "Other deficiency (P/K, not shown by the scanner)"}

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


def _src_name(d: dict, key: str) -> str:
    ds = d.get("datasets", {}).get(key)
    return f'{ds["name"]} ({ds["place"]})' if ds else key


def _card(s: dict, classes: list[str], d: dict) -> str:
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
    src = _src_name(d, s.get("source", "paddy_doctor"))
    return f"""<article class="sample{' ok' if ok else ''}" id="s{n}">
<h2>Sample {n} <span class="badge">{'Matches the dataset label' if ok else 'Does not match'}</span></h2>
<div class="pics">
<figure style="margin:0"><img src="/samples/sample_{n:02d}_rgb.jpg" alt="Rice leaf photo, sample {n}" loading="lazy">
<figcaption>Photo: {_e(src)}</figcaption></figure>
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
<div class="foot">File {_e(s["source_file"])} &middot; {_e(src)} &middot; test group {_e(s["group"])}</div>
</article>"""


ORDER = list(LABELS)


def _confusion(t: dict, classes: list[str]) -> str:
    idx = {c: i for i, c in enumerate(classes)}
    cm = t["confusion"]
    order = [c for c in ORDER if c in idx]
    present = [c for c in order if sum(cm[idx[c]]) > 0]
    rows = "".join(
        f"<tr><th>{_e(LABELS[a])}</th>" + "".join(
            f'<td class="n">{cm[idx[a]][idx[b]]}</td>' for b in order) + "</tr>" for a in present)
    head = "".join(f'<th class="n">{_e(LABELS[b])}</th>' for b in order)
    return (f'<div class="wrap"><table><tr><th>Label (rows) / model output (columns)</th>{head}</tr>'
            f"{rows}</table></div>")


def _metrics(t: dict, d: dict, headline: str) -> str:
    cls = "".join(
        f'<div class="metric"><b>{100 * t["per_class"][c]["recall"]:.0f}%</b>'
        f'<span>{_e(LABELS[c])} found (recall), {t["per_class"][c]["test_photos"]} photos</span></div>'
        for c in ORDER if c in t["per_class"] and t["per_class"][c]["test_photos"])
    src = "".join(
        f'<div class="metric"><b>{100 * v["accuracy"]:.0f}%</b>'
        f'<span>{_e(_src_name(d, k))}, {v["photos"]} photos</span></div>'
        for k, v in t.get("per_source", {}).items())
    return (f'<div class="metrics"><div class="metric"><b>{100 * t["accuracy"]:.0f}%</b>'
            f'<span>{headline}, {t["photos"]} photos</span></div>{cls}</div>'
            + (f'<p class="muted" style="margin:4px 0">By dataset:</p><div class="metrics">{src}</div>'
               if len(t.get("per_source", {})) > 1 else ""))


def body() -> str:
    d = load()
    if not d:
        return "<h1>Sample tests</h1><p>No sample results have been published yet.</p>"
    classes = d["model"]["classes"]
    t, x = d["test"], d.get("cross_dataset")
    sets = d.get("datasets", {})
    matched = sum(s["correct"] for s in d["samples"])
    cards = "".join(_card(s, ORDER, d) for s in d["samples"])

    cross = ""
    if x:
        trained = ", ".join(_src_name(d, k) for k in x["trained_on"])
        tested = ", ".join(_src_name(d, k) for k in x["tested_on"])
        cross = f"""<h2>Test 1: on datasets the model never saw</h2>
<p>Trained only on {_e(trained)}, then tested on every photo (up to {d.get("cap_per_source_class", "")}
per class) of {_e(tested)}: other fields, other cameras, other seasons. <b>This is the best
estimate of how the model does in a new field.</b></p>
{_metrics(x, d, "correct on photos from unseen datasets")}
<h3>Confusion matrix</h3>{_confusion(x, classes)}
<p>Read the matrix row by row. When the only nitrogen-deficiency photos come from a single
experiment, the model learns "a photo from an unfamiliar camera is a nutrient deficiency": it
called almost every healthy leaf from the unseen datasets nitrogen deficiency. The scanner's own
camera is unfamiliar too, which is why that output is switched off on the scanner (below).</p>"""

    off = d.get("disabled_on_scanner") or []
    disabled = ""
    if off:
        disabled = ('<p class="note"><b>Switched off on the scanner: '
                    + _e(", ".join(LABELS.get(c, c) for c in off))
                    + '.</b> The model can output it, but the scanner treats that output as "not '
                    'one of my conditions": it lowers the confidence and leads to "Uncertain result", '
                    'never to a fertilizer recommendation. It will be switched on after it is checked '
                    'on the scanner\'s own labelled photos of nitrogen-deficient plants. The sample cards '
                    'below show what the scanner would do.</p>')
    nir = ""
    try:
        nr = json.loads((SAMPLES_DIR / "nir_report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        nr = None
    if nr:
        t_ = nr["test"]
        day_rows = "".join(f"<tr><td>{_e(r[0])}</td><td>{_e(r[1])}</td><td class=\"n\">{r[2]:.0f}</td>"
                           f"<td class=\"n\">{r[3]}</td></tr>" for r in nr.get("day_effect", {}).get("rows", []))
        nir = f"""<h2>NIR model (NoIR camera): not ready</h2>
<p>Tried on the only public NoIR rice set, {_e(nr["dataset"]["name"])} ({_e(nr["dataset"]["licence"])}):
NDVI images labelled healthy or diseased, taken on three days. Trained on the first two days and
tested on the third, it scored <b>{100 * t_["accuracy"]:.0f}%</b> on {sum(map(sum, t_["confusion"]))} photos:
no better than a coin flip. <b>It is not used on the scanner</b>; NIR stays out of the diagnosis.</p>
<p>The reason is in the data. Within one day, diseased leaves have lower NDVI than healthy ones,
but the whole scale moves from day to day with light and camera conditions:</p>
<div class="wrap"><table><tr><th>Day</th><th>Label</th><th class="n">Leaf NDVI index (0-255)</th>
<th class="n">Photos</th></tr>{day_rows}</table></div>
<p>So the scanner's NDVI needs a reference in every shot (a white or grey card in the NoIR view, or
the scanner's own shaded lighting) before an NIR model can work across days. The NIR model will be
trained on the scanner's own NoIR captures, taken with that reference.</p>"""
    sc = d.get("shortcut_check") or {}
    shortcut = ""
    if sc:
        rows = "".join(
            f'<tr><td>{_e(v["label"])}</td><td class="n">{v["photos"]}</td>'
            f'<td class="n"><b>{v["called_nitrogen_pct"]:.0f}%</b></td><td>'
            + ", ".join(f'{_e(LABELS.get(c, c))} {n}' for c, n in v["predicted"].items() if n)
            + "</td></tr>" for v in sc.values())
        shortcut = f"""<h2>Shortcut check: nitrogen deficiency</h2>
<p>All nitrogen-deficiency photos come from one experiment, so a model could learn "photos that
look like this experiment" instead of the yellowing itself. A first model did exactly that: it
called 98% of the phosphorus-deficient and 88% of the potassium-deficient photos from the same
experiment "nitrogen deficiency". The model below is trained on those phosphorus- and
potassium-deficient photos as a separate class that the scanner never shows, so it has to tell the
nitrogen symptom apart within the same setting. The check uses phosphorus- and potassium-deficient
photos it never saw. On the scanner, probability given to that extra class counts as "not one of
my conditions" and lowers the confidence.</p>
<div class="wrap"><table><tr><th>Photos from the same experiment</th><th class="n">Photos</th>
<th class="n">Called nitrogen deficiency</th><th>All model outputs</th></tr>{rows}</table></div>"""

    split_rows = "".join(
        f'<tr><td>{_e(_src_name(d, src))}</td><td>{_e(LABELS[c])}</td><td class="n">{v["photos"]}</td>'
        f'<td class="n">{v["groups"]}</td><td class="n">{v["train"]}</td><td class="n">{v["val"]}</td>'
        f'<td class="n">{v["test"]}</td></tr>'
        for src, per in d["split"].items() for c in ORDER if c in per for v in [per[c]])
    refs = "".join(
        f'<li><b>{_e(v["name"])}</b> ({_e(v["place"])}). {_e(v["note"])} Classes used: '
        f'{_e(", ".join(f"{a} -> {LABELS[b]}" for a, b in v["classes_used"].items()))}. '
        f'Licence: {_e(v["licence"])}<br><span class="muted">{_e(v["citation"])} '
        f'<a href="{_e(v["source"])}">source</a></span></li>' for v in sets.values())

    return f"""<p><a href="/">&larr; Project page</a> &middot; <a href="/model">Model details</a></p>
<h1>Sample tests on real photos</h1>
<p class="muted">The scanner's colour-image model, trained and tested on real rice-leaf field
photos from {len(sets)} public datasets.</p>
<p class="note"><b>What this is, and what it is not.</b> These are real field photos and the
model's real answers on photos it never saw during training. It is a <b>stand-in</b> for the
scanner: the photos come from other cameras and other countries, only the colour model is
tested (the public photos have no near-infrared image and no biosensor reading), and the
conditions were chosen for the Philippines (tungro, brown spot, stem borer and others added),
but six of them come from a single dataset each, so the model may partly recognise the dataset
rather than the disease. Water deficit and heat stress need the research team's own captures. Labels are the datasets' authors', not
re-checked by an agriculturist.</p>

{cross}

<h2>{'Test 2: ' if x else ''}Combined model on its held-out test photos</h2>
<p>Trained on all {len(sets)} datasets; tested on photos held out from each of them. This is the
model the scanner uses. It scores higher than Test 1 because its test photos come from the same
datasets as its training photos.</p>
{_metrics(t, d, "correct on unseen test photos")}
<h3>Confusion matrix</h3>{_confusion(t, classes)}

{shortcut}
{disabled}
{nir}

<h3>How the tests were done</h3>
<ol>
<li>Near-duplicate photos (repeated shots of one leaf) were grouped, and whole groups were split
70 / 15 / 15 into training, validation and test per dataset and class, so no leaf is in both
training and test. Each dataset and class was capped at {d.get("cap_per_source_class", "")} photos
so that no single dataset dominates.</li>
<li>Model: {_e(d["model"]["architecture"])}, {d["model"]["epochs"]} epochs, input
{_e(d["model"]["input"])}: the same model and training code the scanner uses.</li>
<li>The {len(d["samples"])} samples below come from the combined model's test photos, picked by rule (classes in
turn, datasets in turn, groups in turn) without looking at the model's answers: {matched} of {len(d["samples"])}
match the dataset label.</li>
<li>The violet map is VARI, a vegetation index computed from each photo's red, green and blue
values, drawn on an inferno colour scale. The public photos have no near-infrared band; on the
scanner the same view comes from the NoIR camera as true NDVI.</li>
<li>The reading text is generated by fixed rules. The colour measurements describe the photo; they
are not agronomic thresholds.</li>
</ol>
<div class="wrap"><table><tr><th>Dataset</th><th>Class</th><th class="n">Photos</th><th class="n">Groups</th>
<th class="n">Train</th><th class="n">Validation</th><th class="n">Test</th></tr>{split_rows}</table></div>
<h3>Datasets</h3><ol>{refs}</ol>

<h2>Samples</h2>
{cards}
<p class="muted">eMathrix Technologies &middot; Rice Plant Health Scanner research prototype. Not a
substitute for an agriculturist's diagnosis.</p>"""
