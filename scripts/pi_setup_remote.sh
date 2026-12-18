#!/usr/bin/env bash
# pi_setup_remote.sh -- ON THE PI: set up field updates over a phone hotspot. Safe to run again.
#
#   HOTSPOT_SSID=... HOTSPOT_PSK=... UPDATER_PASSWORD=... bash scripts/pi_setup_remote.sh
#
# 1. the hotspot as a saved WiFi network, preferred when it is in range (the Pi
#    then joins the phone by itself; other saved networks still work at home)
# 2. the update page password in ~/.config/ricescanner/updater.env (only readable by you)
# 3. sudo rule: the update page may stop/start/restart the scanner service, nothing else
# 4. the update page service (ricescanner-updater, port 8090), started now and at boot
# Any variable left empty keeps what is already set up.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
ME="$(id -un)"
CONF="$HOME/.config/ricescanner"
mkdir -p "$CONF"; chmod 700 "$CONF"

if [ -n "${HOTSPOT_SSID:-}" ]; then
  [ "${#HOTSPOT_PSK}" -ge 8 ] || { echo "HOTSPOT_PSK must be at least 8 characters"; exit 1; }
  sudo -n nmcli connection delete ricescanner-hotspot >/dev/null 2>&1 || true
  sudo -n nmcli connection add type wifi ifname wlan0 con-name ricescanner-hotspot ssid "$HOTSPOT_SSID" \
      wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$HOTSPOT_PSK" \
      802-11-wireless.hidden yes connection.autoconnect yes connection.autoconnect-priority 100 >/dev/null
  echo "hotspot saved: $HOTSPOT_SSID (joined automatically when in range)"
fi

if [ -n "${UPDATER_PASSWORD:-}" ]; then
  umask 077
  printf 'UPDATER_PASSWORD=%s\n' "$UPDATER_PASSWORD" > "$CONF/updater.env"
  echo "update page password set"
fi
[ -s "$CONF/updater.env" ] || echo "WARNING: no update password yet (UPDATER_PASSWORD): the page stays locked"
[ -s "$CONF/update.key" ] || echo "WARNING: no update key at $CONF/update.key: every package will be refused"

SYSTEMCTL="$(command -v systemctl)"
RULE="$ME ALL=(root) NOPASSWD: $SYSTEMCTL stop ricescanner, $SYSTEMCTL start ricescanner, $SYSTEMCTL restart ricescanner"
TMP="$(mktemp)"; echo "$RULE" > "$TMP"
if sudo -n visudo -cf "$TMP" >/dev/null; then
  sudo -n install -m 440 "$TMP" /etc/sudoers.d/ricescanner-updater
fi
rm -f "$TMP"

sed -e "s#@USER@#$ME#g" -e "s#@REPO@#$REPO#g" "$REPO/deploy/pi/ricescanner-updater.service" \
  | sudo -n tee /etc/systemd/system/ricescanner-updater.service >/dev/null
sudo -n systemctl daemon-reload
sudo -n systemctl enable --now ricescanner-updater >/dev/null 2>&1
sudo -n systemctl restart ricescanner-updater
sleep 2
systemctl is-active ricescanner-updater >/dev/null && \
  echo "update page running: http://$(hostname -I | awk '{print $1}'):8090"
