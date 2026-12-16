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
PY="${HAILO_PY:-3.10}"          # the Python version the DFC release supports
VENV="$HOME/hailo-dfc"
[ -f "$WHL" ] || { echo "no such file: $WHL"; exit 1; }

echo "== system packages (asks for your WSL password)"
sudo apt-get update -qq
sudo apt-get install -y -qq build-essential graphviz graphviz-dev curl

echo "== Python $PY venv at $VENV (via uv)"
command -v uv >/dev/null || { curl -LsSf https://astral.sh/uv/install.sh | sh; }
export PATH="$HOME/.local/bin:$PATH"
uv venv --python "$PY" "$VENV"
# shellcheck disable=SC1091
. "$VENV/bin/activate"
uv pip install "$WHL" onnx onnxruntime pillow

echo "== check"
python -c "import hailo_sdk_client, sys; print('DFC', hailo_sdk_client.__version__, 'python', sys.version.split()[0])"
free -g | awk '/Mem:/{ if ($2 < 7) print "NOTE: WSL has only " $2 " GB RAM; if compiling runs out of memory, add [wsl2] memory=8GB to %UserProfile%\.wslconfig and run: wsl --shutdown" }'
echo "ready: run scripts/hailo_compile.sh"
