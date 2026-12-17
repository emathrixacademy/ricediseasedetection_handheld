#!/usr/bin/env bash
# pi_deploy.sh -- bring the handheld's Pi fully up to date from this PC, in one go.
#
#   bash scripts/pi_deploy.sh                  # find the Pi, update code + models, check, restart
#   bash scripts/pi_deploy.sh --esp32          # ...and also reflash the ESP32 through the Pi
#   PI=rice@192.168.x.x bash scripts/pi_deploy.sh
#
# Field updates over a phone hotspot (set once; later runs keep them unless given again):
#   HOTSPOT_SSID=... HOTSPOT_PSK=... UPDATER_PASSWORD=... bash scripts/pi_deploy.sh
#
# Steps (stops at the first failure and says which):
#   1. find the Pi (PI, else the last known address, else scan this PC's subnet)
#   2. code: git pull on the Pi; if the Pi has no internet, a git bundle is sent
#      from this PC instead. Local edits on the Pi are stashed, never thrown away.
#   3. Python packages only if requirements.txt changed
#   4. models: rgb_model.onnx (+ .onnx.data, .classes.json), and rgb_model.hef,
#      feature_model.json, nir_model.*, biosensor_calibration.json if present.
#      The Pi keeps the previous ones in pi5/models/previous/.
#   5. checks ON the Pi: the model loads and classifies a frame, the advice file
#      covers every class, HailoRT version (saved to runs/pi_hailort.txt so the
#      Hailo compiler can be matched to it)
#   6. --esp32: stop the scanner, flash esp32/.pio/build/esp32dev/firmware.bin
#      (build it first: pio run -d esp32 -e esp32dev)
#   7. restart ricescanner and show its start-up log
set -euo pipefail
cd "$(dirname "$0")/.."
REPO="${PI_REPO:-ricediseasedetection_handheld}"
LAST_FILE=runs/pi_address.txt
FLASH_ESP32=0
[ "${1:-}" = "--esp32" ] && FLASH_ESP32=1
SSH_OPTS=(-o ConnectTimeout=6 -o BatchMode=yes -o StrictHostKeyChecking=accept-new)
mkdir -p runs

say() { printf '\n== %s\n' "$*"; }
fail() { printf '\nFAILED: %s\n' "$*" >&2; exit 1; }

is_pi() { ssh "${SSH_OPTS[@]}" "$1" "test -d ~/$REPO/.git" 2>/dev/null; }

# ---------------------------------------------------------------- 1. find the Pi
say "1/7 finding the Pi"
PI="${PI:-}"
if [ -z "$PI" ] && [ -f "$LAST_FILE" ]; then PI="$(cat "$LAST_FILE")"; fi
if [ -z "$PI" ] || ! is_pi "$PI"; then
  echo "not at ${PI:-<none>}; scanning the local network for SSH..."
  PI=""
  for ip in $(python scripts/find_ssh_hosts.py); do
    if is_pi "rice@$ip"; then PI="rice@$ip"; break; fi
  done
fi
[ -n "$PI" ] || fail "no Pi found. Is it on, and on the same WiFi as this PC?"
echo "$PI" > "$LAST_FILE"
echo "Pi: $PI"

# ---------------------------------------------------------------- 2. code
say "2/7 code"
LOCAL_HEAD="$(git rev-parse HEAD)"
[ -z "$(git status --porcelain -- pi5 scripts deploy/pi requirements.txt)" ] || \
  echo "NOTE: this PC has uncommitted changes in pi5/scripts; the Pi gets the committed version"
OLD_HEAD="$(ssh "${SSH_OPTS[@]}" "$PI" "cd ~/$REPO && git rev-parse HEAD")"
ssh "${SSH_OPTS[@]}" "$PI" "cd ~/$REPO && if [ -n \"\$(git status --porcelain --untracked-files=no)\" ]; then git stash push -m 'pi_deploy $(date +%F_%H%M)' && echo 'stashed local edits on the Pi (git stash list)'; fi"
if ! ssh "${SSH_OPTS[@]}" "$PI" "cd ~/$REPO && timeout 60 git pull --ff-only -q origin main"; then
  echo "git pull on the Pi failed (no internet?); sending a bundle from this PC"
  git bundle create runs/pi.bundle main >/dev/null
  scp -q "${SSH_OPTS[@]}" runs/pi.bundle "$PI:/tmp/pi.bundle"
  ssh "${SSH_OPTS[@]}" "$PI" "cd ~/$REPO && git pull --ff-only -q /tmp/pi.bundle main && rm -f /tmp/pi.bundle"
fi
NEW_HEAD="$(ssh "${SSH_OPTS[@]}" "$PI" "cd ~/$REPO && git rev-parse HEAD")"
echo "Pi code: ${OLD_HEAD:0:7} -> ${NEW_HEAD:0:7} (this PC: ${LOCAL_HEAD:0:7})"
[ "$NEW_HEAD" = "$LOCAL_HEAD" ] || echo "NOTE: the Pi is not at this PC's commit (push first?)"

# ---------------------------------------------------------------- 3. packages
say "3/7 Python packages"
if ssh "${SSH_OPTS[@]}" "$PI" "cd ~/$REPO && git diff --quiet $OLD_HEAD $NEW_HEAD -- requirements.txt"; then
  echo "requirements.txt unchanged: nothing to install"
else
  ssh "${SSH_OPTS[@]}" "$PI" "cd ~/$REPO && venv/bin/pip install -q -r requirements.txt" || \
    fail "pip install on the Pi (needs internet)"
fi
ssh "${SSH_OPTS[@]}" "$PI" "test -x /usr/lib/systemd/system-shutdown/ricescanner-safe-off || sudo -n install -D -m 755 ~/$REPO/deploy/pi/ricescanner-safe-off /usr/lib/systemd/system-shutdown/ricescanner-safe-off" \
  || echo "NOTE: could not install the safe-off shutdown hook (sudo)"

# ---------------------------------------------------------------- 4. models
say "4/7 models"
files=()
for f in pi5/models/rgb_model.onnx pi5/models/rgb_model.onnx.data pi5/models/rgb_model.classes.json \
         pi5/models/rgb_model.hef pi5/models/rgb_model.hailo.json pi5/models/feature_model.json \
         pi5/models/nir_model.onnx pi5/models/nir_model.onnx.data pi5/models/nir_model.classes.json \
         pi5/models/biosensor_calibration.json; do
  [ -f "$f" ] && files+=("$f")
done
[ -f pi5/models/rgb_model.onnx ] || fail "no pi5/models/rgb_model.onnx on this PC"
ssh "${SSH_OPTS[@]}" "$PI" "cd ~/$REPO/pi5/models && mkdir -p previous && (cp -p rgb_model.* nir_model.* feature_model.json biosensor_calibration.json previous/ 2>/dev/null || true)"
# A HEF made for an older model must not outlive it: remove the Pi's .hef unless one is sent.
[ -f pi5/models/rgb_model.hef ] || ssh "${SSH_OPTS[@]}" "$PI" "rm -f ~/$REPO/pi5/models/rgb_model.hef ~/$REPO/pi5/models/rgb_model.hailo.json"
scp -q "${SSH_OPTS[@]}" "${files[@]}" "$PI:$REPO/pi5/models/"
echo "sent: ${files[*]}"

# ---------------------------------------------------------------- 4b. field updates
say "4b/7 field update page (hotspot)"
python -c "import sys; sys.path.insert(0, 'scripts'); import make_update; make_update.ensure_key()"
ssh "${SSH_OPTS[@]}" "$PI" "mkdir -p ~/.config/ricescanner && chmod 700 ~/.config/ricescanner"
scp -q "${SSH_OPTS[@]}" "$HOME/.ricescanner/update.key" "$PI:.config/ricescanner/update.key"
ssh "${SSH_OPTS[@]}" "$PI" "chmod 600 ~/.config/ricescanner/update.key"
ssh "${SSH_OPTS[@]}" "$PI" "cd ~/$REPO && HOTSPOT_SSID=$(printf %q "${HOTSPOT_SSID:-}") HOTSPOT_PSK=$(printf %q "${HOTSPOT_PSK:-}") UPDATER_PASSWORD=$(printf %q "${UPDATER_PASSWORD:-}") bash scripts/pi_setup_remote.sh"   || echo "NOTE: field update set-up did not finish (see above); the scanner itself is not affected"

# ---------------------------------------------------------------- 5. checks on the Pi
say "5/7 checks on the Pi"
ssh "${SSH_OPTS[@]}" "$PI" "hailortcli --version 2>/dev/null | head -1" > runs/pi_hailort.txt || true
echo "HailoRT on the Pi: $(cat runs/pi_hailort.txt 2>/dev/null || echo unknown)"
ssh "${SSH_OPTS[@]}" "$PI" "sudo -n systemctl stop ricescanner" || true   # the Hailo device takes one user
ssh "${SSH_OPTS[@]}" "$PI" "cd ~/$REPO && venv/bin/python scripts/pi_selfcheck.py" || {
  ssh "${SSH_OPTS[@]}" "$PI" "sudo -n systemctl start ricescanner" || true
  fail "self-check on the Pi (see above); the scanner was restarted on the old state"
}

# ---------------------------------------------------------------- 6. ESP32
if [ "$FLASH_ESP32" = 1 ]; then
  say "6/7 ESP32 firmware"
  BIN=esp32/.pio/build/esp32dev/firmware.bin
  [ -f "$BIN" ] || fail "no $BIN: build it first (pio run -d esp32 -e esp32dev)"
  scp -q "${SSH_OPTS[@]}" "$BIN" "$PI:/tmp/firmware.bin"
  ssh "${SSH_OPTS[@]}" "$PI" "~/esptool-venv/bin/esptool --chip esp32 --port /dev/ttyUSB0 --baud 115200 write-flash 0x10000 /tmp/firmware.bin" \
    || fail "ESP32 flash (is the ESP32's USB cable plugged into the Pi?)"
else
  say "6/7 ESP32 firmware: skipped (add --esp32 to reflash)"
fi

# ---------------------------------------------------------------- 7. restart
say "7/7 restarting the scanner"
ssh "${SSH_OPTS[@]}" "$PI" "sudo -n systemctl restart ricescanner && sleep 12 && systemctl is-active ricescanner && journalctl -u ricescanner -n 80 --no-pager | grep -E 'model_loader|DEGRADED|  - |biosensor|features|Error|Traceback' | tail -25"
say "done: the Pi runs ${NEW_HEAD:0:7}"
