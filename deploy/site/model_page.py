"""The "Model details" page: a model card for the scanner's AI.

Training numbers are read from samples/samples.json and samples/nir_report.json,
written by training/sample_tests.py and training/train_nir_ndvi.py, so the page
follows the model whenever it is retrained. DEPLOYMENT below is the one part
kept by hand: update it when the model is compiled for the Hailo-8 or
retrained on the scanner's own photos.
"""

from __future__ import annotations

import html
import json

from samples_page import LABELS, SAMPLES_DIR

# Hand-kept deployment status (update with each step).
DEPLOYMENT = {
    "steps": [
        ("Train in PyTorch", "done", "On a PC, from the public datasets (section 3)."),
        ("Export to ONNX", "done",
         "rgb_model.onnx (ONNX opset 18), with a file recording the class order. If the Hailo "
         "compiler does not accept opset 18, the model is exported again at a lower opset."),
        ("Compile to HEF for the Hailo-8", "pending",
         "Hailo Dataflow Compiler: parse ONNX, INT8 quantisation calibrated on sample images, "
         "compile for Hailo-8. Needs a Hailo Developer Zone account to download the compiler."),
        ("Run on the scanner", "running on CPU",
         "Until the HEF exists, the Raspberry Pi 5 runs the ONNX model with ONNX Runtime on its "
         "processor. The scanner uses the HEF on the Hailo-8 automatically once it is installed."),
    ],
    "scanner_photos": "Not started: needs labelled scans from the finished scanner (capture session).",
}

# Hand-kept: the team's own field data collection (photos stay private, only counts are shown).
# The scanner_shows counts are the current model run on the photos before any labelling.
FIELD_DATA = {
    "collected_by": "Audrey Denise",
    "photos": 505,
    "scenes": 319,
    "camera": "phone camera, whole plants in the field",
    "labelled": False,
    # All 505 photos are of diseased plants (the team photographed only sick rice). A first
    # AI-assisted labelling was rejected because it called many of them healthy.
    "status": "all photos show diseased plants; a first AI-assisted labelling was rejected "
              "(it called diseased plants healthy); to be labelled by someone who knows the field",
    # Model public_v4 on the photos, with the scanner's own rules (mirror averaging,
    # "Uncertain result" below the advice confidence threshold).
    "scanner_shows": [("Rice blast", 153), ("Healthy", 143), ("Rice hispa", 119),
                      ("Uncertain result", 52), ("Tungro", 21), ("Brown spot", 11),
                      ("Bacterial leaf blight", 5), ("Bacterial panicle blight", 1)],
}

PDF_NAME = "rice-scanner-model-details.pdf"

ORDER = list(LABELS)        # every model class, in display order


def _e(s: object) -> str:
    return html.escape(str(s))


def _load(name: str) -> dict | None:
    try:
        return json.loads((SAMPLES_DIR / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _advisory_min_conf() -> float:
    try:
        return float(json.loads((SAMPLES_DIR.parent / "advisory.json").read_text(
            encoding="utf-8"))["min_confidence"])
    except (OSError, ValueError, KeyError):
        return 0.5


TERMS = [
    ("Held-out test", "photos kept aside and never used in training, from the same datasets"),
    ("Cross-dataset test", "photos from datasets the model never saw, taken with other cameras "
     "and settings; closer to real use"),
    ("Recall", "of the photos that truly have a condition, the share the model found"),
    ("Precision", "of the photos the model gave a condition, the share that truly have it"),
    ("F1 score", "the balance of precision and recall in one number"),
    ("Transfer learning", "starting from a model already trained on general images (ImageNet) "
     "and retraining it for rice"),
    ("ONNX", "a standard model file format; the Raspberry Pi runs it with ONNX Runtime"),
    ("HEF", "the model compiled for the Hailo-8 AI accelerator"),
    ("INT8 quantisation", "storing the model's numbers as 8-bit integers so the Hailo-8 can run "
     "it; accuracy must be re-checked afterwards"),
]


def body(for_pdf: bool = False) -> str:
    d = _load("samples.json")
    if not d:
        return "<h1>Model details</h1><p>No trained model has been published yet.</p>"
    nir = _load("nir_report.json")
    m, tr = d["model"], d["model"].get("training", {})
    t, x = d["test"], d.get("cross_dataset") or {}
    off = d.get("disabled_on_scanner") or []

    # Data allocation per class, summed over datasets.
    per = {}
    for src in d["split"].values():
        for c, v in src.items():
            row = per.setdefault(c, {"train": 0, "val": 0, "test": 0})
            for k in row:
                row[k] += v[k]
    tot = {k: sum(r[k] for r in per.values()) for k in ("train", "val", "test")}
    n = sum(tot.values())
    split_rows = "".join(
        f'<tr><td>{_e(LABELS.get(c, c))}</td><td class="n">{per[c]["train"]}</td>'
        f'<td class="n">{per[c]["val"]}</td><td class="n">{per[c]["test"]}</td></tr>'
        for c in ORDER if c in per)
    split_rows += (f'<tr class="sub"><td>Total ({n} photos)</td>'
                   + "".join(f'<td class="n">{tot[k]} ({100 * tot[k] / n:.1f}%)</td>'
                             for k in ("train", "val", "test")) + "</tr>")

    recall_rows = "".join(
        f'<tr><td>{_e(LABELS.get(c, c))}</td><td class="n">{100 * t["per_class"][c]["recall"]:.1f}%</td>'
        f'<td class="n">{100 * t["per_class"][c]["precision"]:.1f}%</td>'
        f'<td class="n">{t["per_class"][c]["test_photos"]}</td></tr>'
        for c in ORDER if c in t["per_class"])
    outputs = ", ".join(LABELS.get(c, c) for c in ORDER if c in m["classes"])
    status_rows = "".join(
        f'<tr><td>{_e(a)}</td><td><b>{_e(b)}</b></td><td>{_e(c)}</td></tr>'
        for a, b, c in DEPLOYMENT["steps"])
    nir_line = (f'A trial on the only public NoIR rice dataset scored {100 * nir["test"]["accuracy"]:.0f}% '
                f'on an unseen capture day (chance level), so it is not used.' if nir else "")
    off_txt = ", ".join(LABELS.get(c, c) for c in off) or "none"
    fd = FIELD_DATA
    sc = (d.get("shortcut_check") or {}).get("held_out_pk")
    shortcut = (f'<p><b>Shortcut check:</b> of {sc["photos"]} held-out phosphorus- or '
                f'potassium-deficient photos, {sc["called_nitrogen_pct"]:.1f}% were wrongly called '
                f'nitrogen deficiency. Within its training data the model tells nitrogen '
                f'deficiency apart from other deficiencies; the cross-dataset test below shows '
                f'this does not yet carry over to other cameras.</p>') if sc else ""
    min_conf = 100 * _advisory_min_conf()
    field_rows = "".join(f'<tr><td>{_e(a)}</td><td class="n">{b}</td></tr>'
                         for a, b in fd["scanner_shows"])
    pdf = "" if for_pdf else (f'<p class="noprint"><a class="big" href="/{PDF_NAME}" download>'
                              f'Download as PDF</a></p>')
    source = ('<p class="muted">From the project page: '
              'https://ricediseasedetectionhandheld-production.up.railway.app/model. The citations '
              'and licences of the public datasets are on its Sample tests page.</p>'
              if for_pdf else "")
    nav = "" if for_pdf else ('<p><a href="/">&larr; Project page</a> &middot; '
                              '<a href="/samples">Sample tests</a></p>')

    return f"""{nav}
<h1>Model details</h1>
<p class="muted">Model card for the scanner's AI. Numbers are read from the training run's own
records (model version {_e(m.get("version", ""))}).</p>
{pdf}

<h2>At a glance</h2>
<div class="wrap"><table>
<tr><th>Part</th><th>Status</th></tr>
<tr><td>Colour (RGB) model</td><td><b>Trained</b> on public photos for {len(m.get("classes", [])) - len(off) - 1}
conditions common in the Philippines. Accurate on photos like its training data, but
<b>not yet on photos from other cameras and fields</b> (cross-dataset test below); it needs the
team's own labelled photos</td></tr>
<tr><td>Nitrogen deficiency</td><td>Trained but <b>switched off</b> on the scanner until checked on
scanner photos (it learned the photo setting of its single source)</td></tr>
<tr><td>Water deficit, heat stress</td><td><b>Not trained</b>: no public photos; need the team's own
captures</td></tr>
<tr><td>NIR model (NoIR camera)</td><td><b>Not trained</b>. {_e(nir_line)} NIR is left out of the
diagnosis.</td></tr>
<tr><td>Biosensor</td><td><b>Not calibrated</b>; recorded but left out of the diagnosis</td></tr>
<tr><td>Hailo-8</td><td><b>HEF not compiled yet</b>; runs on the Pi 5 processor (ONNX)</td></tr>
<tr><td>Own farm field photos</td><td><b>{fd["photos"]} photos collected</b> by
{_e(fd["collected_by"])}; {"labelled" if fd["labelled"] else _e(fd["status"])}</td></tr>
<tr><td>Training on scanner photos</td><td><b>{_e(DEPLOYMENT["scanner_photos"])}</b></td></tr>
</table></div>

<h2>1. Architecture and model version</h2>
<p><b>{_e(m["architecture"].split(",")[0])}</b> (torchvision), transfer learning from
{_e(tr.get("pretrained", "ImageNet"))}. Input: {_e(m["input"])}. Model version
<b>{_e(m.get("version", ""))}</b>.</p>
<p>Outputs: {_e(outputs)}. "Other nutrient deficiency" is a training-only class (phosphorus and
potassium photos) that teaches the model the nitrogen symptom rather than the photo setting; the
scanner never shows it. Switched off on the scanner: {_e(off_txt)}.</p>

<h2>2. Framework</h2>
<p>{_e(tr.get("framework", "PyTorch"))}.</p>

<h2>3. Training, validation and testing allocation</h2>
<p>{_e(tr.get("split_rule", "70 / 15 / 15"))} Because whole groups are assigned, the actual split
is close to, not exactly, 70 / 15 / 15.</p>
<div class="wrap"><table><tr><th>Class</th><th class="n">Training</th><th class="n">Validation</th>
<th class="n">Testing</th></tr>{split_rows}</table></div>
<p>Photos come from {len(d.get("datasets", {}))} public datasets; citations, licences and the
per-dataset split are on the <a href="/samples">Sample tests</a> page.</p>

<h2>4. Epochs and optimizer</h2>
<p>{m["epochs"]} epochs, batch size {_e(tr.get("batch_size", ""))}, random seed
{_e(tr.get("seed", ""))}. Optimizer: {_e(tr.get("optimizer", ""))}. {_e(tr.get("schedule", ""))}.</p>

<h2>5. Loss function</h2>
<p>{_e(tr.get("loss", "Cross-entropy"))}.</p>

<h2>6. Data augmentation</h2>
<p>{_e(tr.get("augmentation", ""))}</p>

<h2>7. Conversion for Hailo-8 deployment</h2>
<div class="wrap"><table><tr><th>Step</th><th>Status</th><th>Details</th></tr>{status_rows}</table></div>

<h2>8. Reported accuracy: before or after deployment?</h2>
<p><b>Before deployment.</b> All figures below come from testing the PyTorch model on a computer,
on photos it never saw during training. Accuracy after deployment (Hailo-8, INT8) has not been
measured yet and must be re-tested after the HEF is compiled.</p>
<div class="metrics"><div class="metric"><b>{100 * t["accuracy"]:.1f}%</b><span>held-out test
({t["photos"]} photos, same datasets as training)</span></div>
<div class="metric"><b>{100 * x.get("accuracy", 0):.1f}%</b><span>cross-dataset test ({x.get("photos", 0)}
photos from datasets never seen in training)</span></div></div>
<div class="wrap"><table><tr><th>Class (held-out test)</th><th class="n">Recall</th>
<th class="n">Precision</th><th class="n">Photos</th></tr>{recall_rows}</table></div>
{shortcut}
<p>The scanner shows "Uncertain result" instead of a diagnosis when its confidence is below
{min_conf:.0f}%.</p>
<p>The cross-dataset score shows that the held-out score does not yet represent field
performance: photos from an unfamiliar camera were often taken for a nutrient deficiency.
Details and confusion matrices are on the <a href="/samples">Sample tests</a> page.</p>

<h2>9. Own farm data collection</h2>
<p>{fd["photos"]} rice plant photos (about {fd["scenes"]} different scenes) were collected in the
farm field by <b>{_e(fd["collected_by"])}</b> ({_e(fd["camera"])}). They belong to the project and
are kept private; only the counts are shown here.</p>
<p>The photos are <b>not yet labelled</b> by condition, so they give no accuracy figure yet. As a
first check, the current model was run on all of them. This is what the scanner would show:</p>
<div class="wrap"><table style="max-width:360px"><tr><th>Scanner shows</th><th class="n">Photos</th></tr>
{field_rows}</table></div>
<p>Until the photos are labelled it is not known which of these answers are right, so this is an
observation, not a result. One pattern is already clear: the model answered rice blast with close
to 100% confidence on photos showing grain heads (panicles) and old yellowing leaves, which do not
appear in its training photos. The public training photos are close-ups of single leaves, while the
farm photos show whole plants in the field. Two conclusions: the scanner should be held close to one
leaf, and the farm photos must be labelled by condition (ideally confirmed by an agriculturist) and
added to training. They will then be used both to train the model and to test it on farm photos it
never saw.</p>

<h2>Final evaluation plan</h2>
<p>The final accuracy will be measured after deployment on the scanner, on a held-out test set
captured with the scanner's own cameras, and reported per class as precision, recall and F1 score
with a confusion matrix. The test photos will include farm photos collected by
{_e(fd["collected_by"])}, labelled by condition.</p>

<h2>Terms used</h2>
<div class="wrap"><table>{"".join(f"<tr><td><b>{_e(a)}</b></td><td>{_e(b)}</td></tr>" for a, b in TERMS)}</table></div>
{source}
<p class="muted" style="margin-top:2em">eMathrix Technologies &middot; Rice Plant Health Scanner
research prototype</p>"""
