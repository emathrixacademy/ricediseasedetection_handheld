# Deploying to the handheld

With the Pi switched on and on the same WiFi as this PC, from the repository folder
(Git Bash):

```
bash scripts/pi_deploy.sh            # code + models + self-check + restart
bash scripts/pi_deploy.sh --esp32    # ...and reflash the ESP32 (pio run -d esp32 -e esp32dev first)
```

It finds the Pi even if its address changed, pulls the code on the Pi (or sends a git
bundle if the Pi has no internet), installs packages only if `requirements.txt`
changed, copies the models (old ones kept in `pi5/models/previous/`), runs
`scripts/pi_selfcheck.py` on the Pi, records the Pi's HailoRT version in
`runs/pi_hailort.txt`, and restarts the scanner. A failed self-check restarts the
scanner without the change and says why.

Hailo-8 HEF for the current model (needs about 4 GB free for WSL; restart the PC first
if WSL reports "insufficient system resources"):

```
wsl -d Ubuntu -- bash scripts/hailo_compile.sh --make-calib training/dataset/public/_cache512 --calib-count 64 --opt-level 1
bash scripts/pi_deploy.sh
```

The compiler writes a HEF only if its 8-bit answers agree with the float model on at
least 90 % of the calibration images; otherwise the scanner keeps the CPU model.

## Field updates over a phone hotspot (no PC at the farm)

One-time set-up, with the Pi on the same WiFi as the PC (chooses the hotspot name and
password and the update page password):

```
HOTSPOT_SSID="..." HOTSPOT_PSK="..." UPDATER_PASSWORD="..." bash scripts/pi_deploy.sh
```

This copies the update key (`~/.ricescanner/update.key` on the PC) to the Pi, saves the
hotspot as a preferred WiFi network, and starts the update page (port 8090).

Each update:

1. **PC:** commit the change, then `python scripts/make_update.py` (Pi code + models + ESP32
   firmware), or `--only pi` / `--only esp32`. It builds and signs
   `runs/updates/ricescanner-update-<commit>.zip`.
2. **Website:** Team sign-in → *Scanner updates* → choose the file → Upload
   (or `LABEL_PASSWORD=... python scripts/make_update.py --upload`).
3. **Phone, at the farm:** download the file from the same page; turn on the hotspot; switch
   the scanner on; press MENU until STATUS, which shows **UPDATE PAGE** (e.g. `10.42.0.23:8090`).
4. Open `http://<that address>` on the phone, sign in, choose the file, **Install**.

The Pi checks the signature and every file, stops the scanner, switches code, installs the
models, flashes the ESP32 through its USB cable if the firmware changed, runs the
self-check, and starts the scanner. If any step fails it puts back the previous code,
models and ESP32 image. A file not signed with the team's key is refused before anything
changes, so the update key must stay private (never in the repository or the website).

# Retraining and calibration runbook

Everything below is ready in the repository. Each step needs only its data.

| Part | Needs | Command | Lands on the Pi as |
|---|---|---|---|
| RGB model + colour features | farm photos labelled on the site's /label page (augmented copies optional) | `training/train_farm.py --export` | `rgb_model.onnx`, `feature_model.json` |
| Hailo-8 | the Hailo Dataflow Compiler wheel (Hailo Developer Zone account) | `scripts/hailo_compile.sh` (WSL) | `rgb_model.hef` |
| NoIR model | the scanner's own scans, labelled | `training/train_nir_device.py --export` | `nir_model.onnx` |
| Biosensor, concentration | scans of standard solutions | `training/calibrate_standards.py` | `biosensor_calibration.json` ("standards") |
| Biosensor, in the diagnosis | scans of plants with a confirmed condition | `training/calibrate_biosensor.py --device` | `biosensor_calibration.json` ("analytes") |

Send whatever was made with `bash scripts/deploy_models.sh` (keeps the old files in
`pi5/models/previous/` on the Pi). Nothing installs itself if it does not beat what
is there; each script prints why.

## 0. Faster labelling: the model's suggestions

```
python scripts/suggest_labels.py        # the model's guess for every farm photo -> the /label page
```

On the label page the suggested button is outlined (dashed) with its confidence;
**Enter** accepts it. Accept only what you agree with: the model has not seen this farm
yet (on its first run it called about half the farm photos rice blast). Each label
records what was suggested, so acceptance can be audited.

## 1. RGB model with the farm photos

```
$env:LABEL_USER="rice"; $env:LABEL_PASSWORD="..."
python scripts/fetch_farm_labels.py        # -> training/dataset/farm/farm_labels.csv
python training/train_farm.py              # report only
python training/train_farm.py --export     # install if not worse on the farm test
```

* Starts from the public-dataset model (`runs/public_v4/model.pt`) and fine-tunes on
  public + farm photos; farm photos are drawn 4x as often (`--farm-weight`).
* Farm photos are split 60/20/20 by whole groups (near-duplicates and photos taken
  within 90 s are one plant). The farm test set is never trained on.
* **Augmented photos from the team:** put them in `training/dataset/augmented/<class>/`
  (class folder names as on the label page: `healthy`, `rice_blast`,
  `bacterial_leaf_blight`, `nitrogen_deficiency`, `other_nutrient_deficiency`). Start
  each file name with the original's name (e.g. `IMG_1234_rot90.jpg`): copies of
  validation/test photos are then refused automatically, so the test stays honest.
  Do not put augmented copies anywhere else.
* **Augmentation:** 10 changed copies of every farm training photo are made automatically
  (`--augment 10`; `training/augment_farm.py`: mirror, tilt up to 15 degrees cropped
  inside, zoom, light, white balance, blur, noise; never hue, because yellowing is the
  nitrogen symptom). Copies are made after the split, so no copy of a test photo exists.
* **Pseudo-labels (optional):** `--pseudo` adds unlabelled photos the model is >= 95 %
  sure of, to training only; photos of the same plant as a test photo are refused.
* Colour features (`pi5/ai/leaf_features.py`: green/yellow/brown/grey shares, VARI,
  ExG, hue) are fitted as a second model; its blend weight is chosen on the farm
  validation photos. Weight 0 = not used.
* Report: `runs/farm_v1/report.json` (farm test: new vs current model, CNN vs blended,
  per class, confusion matrix).
* `--export` also writes `training/models/hailo_calib.npy` for step 2.

## 2. Hailo-8 (once per new RGB model)

One time, in WSL Ubuntu (download the DFC wheel first; match the Pi's
`hailortcli --version` release; Hailo-8 needs DFC 3.x):

```
wsl -d Ubuntu -- bash scripts/hailo_setup_wsl.sh "/mnt/c/Users/<you>/Downloads/hailo_dataflow_compiler-3.xx.x-py3-none-linux_x86_64.whl"
```

Each time:

```
wsl -d Ubuntu -- bash scripts/hailo_compile.sh
bash scripts/deploy_models.sh
# on the Pi:
sudo systemctl stop ricescanner; venv/bin/python scripts/check_hef.py; sudo systemctl start ricescanner
```

The compiler refuses to write a HEF whose 8-bit answers agree with the float model on
fewer than 90 % of the calibration images; `check_hef.py` repeats the check on the Pi
with the scanner's own photos. If the HEF fails to load on the Pi, the scanner falls
back to the ONNX model on the CPU (never to random output).

## 3. The scanner's own captures (NoIR model and biosensor)

Every scan is appended to `pi5/data/scans.jsonl` on the Pi (photos, NDVI, model
outputs, biosensor features and curves).

```
bash scripts/pull_scans.sh                                         # -> training/dataset/device/
python scripts/label_photos.py --dir training/dataset/device/images --suffix _rgb.png
```

Label each scan with the plant's condition **as confirmed by an agriculturist**, never
from the scanner's own answer.

* NoIR model: `python training/train_nir_device.py --export`. Needs >= 10 scans per
  class; installs only if it beats always-guessing-the-commonest-class by 10 points on
  >= 20 test scans.
* Biosensor in the diagnosis: `python training/calibrate_biosensor.py --device
  training/dataset/device --output pi5/models/biosensor_calibration.json` (>= 5 valid
  readings per class and analyte).

## 4. Biosensor standard curve (concentration)

Scan standard solutions (blank + >= 4 levels, 3 repeats each), note each scan id, then
write `standards.csv`:

```
scan_id,analyte,concentration_um
a1b2c3d4,H2O2,0
...
```

```
bash scripts/pull_scans.sh
python training/calibrate_standards.py --standards standards.csv
```

Accepted only with R² >= 0.98; reports LOD/LOQ. The result screen then shows the
concentration (never extrapolated beyond the standards) instead of the peak current.
