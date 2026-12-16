#!/usr/bin/env bash
# Copy the trained models from this PC to the Pi and restart the scanner.
#
#   bash scripts/deploy_models.sh                    # default Pi address
#   PI=rice@192.168.x.x bash scripts/deploy_models.sh
#
# Sends whatever exists of: rgb_model.{onnx,onnx.data,classes.json,hef,hailo.json},
# nir_model.*, biosensor_calibration.json. The Pi keeps a copy of the old files
# in pi5/models/previous/ so a bad model can be put back.
set -euo pipefail
cd "$(dirname "$0")/.."
PI="${PI:-rice@192.168.254.179}"
REPO="${PI_REPO:-ricediseasedetection_handheld}"
files=()
for f in pi5/models/rgb_model.onnx pi5/models/rgb_model.onnx.data pi5/models/rgb_model.classes.json \
         pi5/models/rgb_model.hef pi5/models/rgb_model.hailo.json \
         pi5/models/nir_model.onnx pi5/models/nir_model.onnx.data pi5/models/nir_model.classes.json \
         pi5/models/biosensor_calibration.json pi5/models/feature_model.json; do
  [ -f "$f" ] && files+=("$f")
done
[ ${#files[@]} -gt 0 ] || { echo "nothing to send in pi5/models/"; exit 1; }
echo "sending to $PI: ${files[*]}"
ssh "$PI" "cd $REPO/pi5/models && mkdir -p previous && cp -p * previous/ 2>/dev/null || true"
scp "${files[@]}" "$PI:$REPO/pi5/models/"
ssh "$PI" "sudo -n systemctl restart ricescanner && sleep 8 && journalctl -u ricescanner -n 60 --no-pager | grep -i 'model_loader\|biosensor\|feature' || true"
echo "done. If an .hef was sent, check it on the Pi: scripts/check_hef.py (see its header)"
