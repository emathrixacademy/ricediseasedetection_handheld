#!/usr/bin/env bash
# Install the Hailo Dataflow Compiler (DFC) into ~/hailo-dfc, inside WSL Ubuntu.
#
# The DFC is not on PyPI: download the "Dataflow Compiler" .whl (x86_64, Linux)
# from https://hailo.ai/developer-zone/software-downloads/ (free account). Pick the
# Hailo-8 suite release whose HailoRT matches the Pi (`hailortcli --version` on the
# Pi), or the Pi will refuse the HEF. Hailo-8 needs DFC 3.x (DFC 5.x is Hailo-10/15).
#
# From PowerShell, with the wheel in Downloads:
#   wsl -d Ubuntu -- bash scripts/hailo_setup_wsl.sh "/mnt/c/Users/<you>/Downloads/hailo_dataflow_compiler-3.xx.x-py3-none-linux_x86_64.whl"
set -euo pipefail
WHL="${1:?usage: hailo_setup_wsl.sh <path to hailo_dataflow_compiler .whl>}"
VENV="$HOME/hailo-dfc"
[ -f "$WHL" ] || { echo "no such file: $WHL"; exit 1; }

echo "== system packages (asks for your WSL password)"
sudo apt-get update -qq
sudo apt-get install -y -qq build-essential python3-venv python3-dev python3-tk graphviz libgraphviz-dev

echo "== Python venv at $VENV (Ubuntu 24.04's Python 3.12; DFC 3.34 supports 3.10/3.12/3.13)"
python3 -m venv "$VENV"
# shellcheck disable=SC1091
. "$VENV/bin/activate"
pip install -q --upgrade pip
pip install -q "$WHL" onnx onnxruntime pillow

echo "== check"
python -c "import hailo_sdk_client, sys; print('DFC', hailo_sdk_client.__version__, 'python', sys.version.split()[0])"
echo "NOTE: the DFC asks for 16 GB RAM; this small model (MobileNetV3-Small) compiles in WSL's 4 GB."
echo "ready: run scripts/hailo_compile.sh"
