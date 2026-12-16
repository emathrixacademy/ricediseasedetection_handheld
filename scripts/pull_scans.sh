#!/usr/bin/env bash
# Copy the scanner's own captures (photos + scan log) from the Pi to this PC.
#
#   bash scripts/pull_scans.sh                       # into training/dataset/device/
#   PI=rice@192.168.x.x bash scripts/pull_scans.sh
#
# Then label them (the plant's confirmed condition, from an agriculturist):
#   python scripts/label_photos.py --dir training/dataset/device/images --suffix _rgb.png
# and train / calibrate:
#   python training/train_nir_device.py
#   python training/calibrate_biosensor.py --device training/dataset/device --output pi5/models/biosensor_calibration.json
set -euo pipefail
cd "$(dirname "$0")/.."
PI="${PI:-rice@192.168.254.179}"
REPO="${PI_REPO:-ricediseasedetection_handheld}"
DST=training/dataset/device
mkdir -p "$DST/images"
scp -q "$PI:$REPO/pi5/data/scans.jsonl" "$DST/scans.jsonl"
# Only files not here yet (scp has no skip; list first).
have=$(ls "$DST/images" 2>/dev/null || true)
ssh "$PI" "ls $REPO/pi5/data/images" | grep -E '_(rgb|nir)\.png$' | while read -r f; do
  grep -qxF "$f" <<<"$have" || echo "$f"
done > "$DST/.todo"
n=$(wc -l < "$DST/.todo")
echo "$(wc -l < "$DST/scans.jsonl") scans in the log; $n new image(s) to copy"
if [ "$n" -gt 0 ]; then
  ssh "$PI" "cd $REPO/pi5/data/images && tar cf - $(tr '\n' ' ' < "$DST/.todo")" | tar xf - -C "$DST/images"
fi
rm -f "$DST/.todo"
echo "done: $DST"
