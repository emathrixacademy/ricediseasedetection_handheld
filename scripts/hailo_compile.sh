#!/usr/bin/env bash
# Compile pi5/models/rgb_model.onnx into pi5/models/rgb_model.hef (Hailo-8), in WSL.
#
# From PowerShell, in the repository folder:
#   wsl -d Ubuntu -- bash scripts/hailo_compile.sh
#   wsl -d Ubuntu -- bash scripts/hailo_compile.sh --make-calib training/dataset/public/_cache512
# Arguments go to training/hailo_compile.py. Needs scripts/hailo_setup_wsl.sh once,
# and a calibration set (training/train_farm.py --export writes one).
set -euo pipefail
cd "$(dirname "$0")/.."
VENV="$HOME/hailo-dfc"
[ -f "$VENV/bin/activate" ] || { echo "DFC not installed: run scripts/hailo_setup_wsl.sh first"; exit 1; }
# shellcheck disable=SC1091
. "$VENV/bin/activate"
python training/hailo_compile.py "$@"
echo "next: copy pi5/models/rgb_model.hef and rgb_model.classes.json to the Pi"
echo "      (scripts/deploy_models.sh), then run scripts/check_hef.py on the Pi"
