#!/usr/bin/env bash
# provision.sh — bring a freshly imaged Pi 5 all the way up, in one run.
#
#     bash provision.sh            # run ON the Pi, over SSH
#
# Everything here was learned the hard way on the previous card, so a note on
# what is deliberately NOT in this script:
#
#   * No systemd.run= boot hook, and no cmdline.txt tricks. That mechanism is
#     what destroyed the last installation: systemd.run_success_action=reboot
#     rebooted the machine before the page cache had been flushed, and the
#     files it had just written came back as binary garbage. Everything below
#     runs over SSH on a fully booted system instead, where a write that
#     returns has actually been committed.
#
#   * No cloud-init edits. cloud-init applies user-data once per instance-id;
#     editing it after first boot changes nothing and only wastes an hour.
#
#   * No reboot in the middle. SPI, I2C and UART are enabled first, and the
#     one reboot needed to create /dev/spidev0.0 happens at the very end,
#     after all the software is in place and verified.
#
# Idempotent: safe to run again.

set -uo pipefail          # not -e: every step reports for itself

REPO_URL=https://github.com/emathrixacademy/ricediseasedetection_handheld.git
REPO_DIR="$HOME/ricediseasedetection_handheld"
CONFIG_TXT=/boot/firmware/config.txt

G=$'\033[92m'; R=$'\033[91m'; Y=$'\033[93m'; B=$'\033[1m'; O=$'\033[0m'
step(){ printf '\n%s==> %s%s\n' "$B" "$1" "$O"; }
ok(){   printf '    %sOK%s   %s\n' "$G" "$O" "$1"; }
bad(){  printf '    %sFAIL%s %s\n' "$R" "$O" "$1"; }
note(){ printf '    %sNOTE%s %s\n' "$Y" "$O" "$1"; }

FAILED=0

# ── 0. Confirm we are on a healthy filesystem ────────────────────────────
# The whole reason this script exists is that the last card's root
# filesystem was corrupt and its dpkg database full of binary garbage. There
# is no point installing onto another one, so this is checked before
# anything else and the script refuses to continue.
step "[0/7] Filesystem sanity"
state=$(sudo dumpe2fs -h /dev/mmcblk0p2 2>/dev/null | sed -n 's/^Filesystem state: *//p')
echo "    filesystem state: ${state:-unknown}"
if [ "$state" != "clean" ]; then
    bad "root filesystem is '$state', not 'clean' -- stopping"
    note "a fresh image should read exactly 'clean'"
    exit 1
fi
if ! sudo apt-get --version >/dev/null 2>&1; then
    bad "apt is not runnable on this system -- stopping"
    exit 1
fi
ok "filesystem clean and apt runnable"

# ── 1. Interfaces, before any Python work ────────────────────────────────
# Enabling these first means the reboot at the end is the only one needed.
# dtparam=spi=on was commented out on the last card, which is why there was
# no /dev/spidev0.0 and why the panel could never be opened; it is asserted
# explicitly here rather than trusted to raspi-config.
step "[1/7] Enabling SPI, I2C and UART"
sudo raspi-config nonint do_spi 0         || true
sudo raspi-config nonint do_i2c 0         || true
sudo raspi-config nonint do_serial_hw 0   || true   # UART on GPIO14/15
sudo raspi-config nonint do_serial_cons 1 || true   # but NO console on it
if [ -f "$CONFIG_TXT" ]; then
    for line in "dtparam=spi=on" "dtparam=i2c_arm=on" "enable_uart=1"; do
        if grep -qE "^${line}$" "$CONFIG_TXT"; then
            ok "$line already set"
        else
            # An existing commented-out form is rewritten, not duplicated.
            key=${line%%=*}
            sudo sed -i "s|^#\s*${line}$|${line}|" "$CONFIG_TXT"
            grep -qE "^${line}$" "$CONFIG_TXT" || echo "$line" | sudo tee -a "$CONFIG_TXT" >/dev/null
            ok "$line set"
        fi
    done
fi
# A serial console on GPIO14/15 would fight the ESP32 for the same wires and
# corrupt that link. Make sure nothing put one back.
if grep -q "console=serial0" /boot/firmware/cmdline.txt 2>/dev/null; then
    sudo cp /boot/firmware/cmdline.txt /boot/firmware/cmdline.txt.bak-provision
    sudo sed -i 's|console=serial0,[0-9]* ||g; s| console=serial0,[0-9]*||g' /boot/firmware/cmdline.txt
    ok "removed the serial console from GPIO14/15 (it clashes with the ESP32)"
else
    ok "no serial console on GPIO14/15"
fi
sudo usermod -aG spi,i2c,gpio,dialout "$USER" 2>/dev/null || true

# ── 2. System packages ───────────────────────────────────────────────────
step "[2/7] System packages"
sudo apt-get update -qq || { bad "apt update failed"; FAILED=1; }
# picamera2 must come from apt: it needs the libcamera Python bindings built
# against the system libcamera, and pip can only try to build it from source
# and fail. The venv below is created with --system-site-packages so this
# copy is visible inside it.
if sudo apt-get install -y python3-venv python3-pip python3-picamera2 \
                           python3-libcamera libcamera-dev i2c-tools git; then
    ok "apt packages installed"
else
    bad "apt install failed -- nothing below will work"
    exit 1
fi

# ── 3. The repository ────────────────────────────────────────────────────
step "[3/7] Repository"
if [ -d "$REPO_DIR/.git" ]; then
    git -C "$REPO_DIR" fetch --depth 1 origin && git -C "$REPO_DIR" reset --hard origin/main \
        && ok "repo updated" || { bad "repo update failed"; FAILED=1; }
else
    git clone --depth 1 "$REPO_URL" "$REPO_DIR" \
        && ok "repo cloned" || { bad "clone failed"; exit 1; }
fi
echo "    HEAD: $(git -C "$REPO_DIR" rev-parse --short HEAD) $(git -C "$REPO_DIR" log -1 --format=%s)"

# ── 4. Virtualenv and device packages ────────────────────────────────────
step "[4/7] Virtualenv and device packages"
cd "$REPO_DIR"
if [ -d venv ] && grep -qi "include-system-site-packages *= *false" venv/pyvenv.cfg 2>/dev/null; then
    note "existing venv cannot see system packages -- rebuilding"
    rm -rf venv
fi
[ -d venv ] || python3 -m venv --system-site-packages venv || { bad "venv failed"; exit 1; }
set +u; source venv/bin/activate; set -u
python -m pip install --upgrade pip -q
# Only requirements.txt. The AI layer (torch, tensorflow) is hundreds of
# megabytes, is not needed to light a panel or talk to the ESP32, and a
# failure in it used to take luma.lcd down with it. Install it later with
# requirements-ai.txt once the hardware is proven.
if pip install -r requirements.txt; then
    ok "device packages installed"
else
    bad "pip install failed"; FAILED=1
fi

# ── 5. Verify the imports ────────────────────────────────────────────────
step "[5/7] Verifying imports"
python - <<'PY'
import importlib, sys
need = [("luma.lcd","ILI9341 driver"), ("spidev","SPI"), ("RPi.GPIO","DC/RST pins"),
        ("serial","ESP32 link"), ("smbus2","I2C"), ("PIL","drawing"),
        ("numpy","images"), ("picamera2","cameras")]
bad = []
for n, why in need:
    try:
        importlib.import_module(n); print(f"    OK      {n:12} ({why})")
    except Exception as e:
        print(f"    MISSING {n:12} ({why}): {type(e).__name__}: {e}"); bad.append(n)
import RPi.GPIO as G
# The original RPi.GPIO cannot drive a Pi 5: its GPIO lines hang off the RP1
# south-bridge and it writes to a register map that no longer exists. Only
# the rpi-lgpio shim works, and it is silent about being the wrong one.
src = getattr(G, "__file__", "?")
print(f"    RPi.GPIO from {src}")
if "lgpio" in sys.modules or hasattr(G, "LGPIO_VERSION"):
    print("    rpi-lgpio shim in place (correct for a Pi 5)")
else:
    print("    WARNING: that looks like the original RPi.GPIO, which cannot drive a Pi 5")
sys.exit(1 if bad else 0)
PY
[ $? -eq 0 ] && ok "every import resolved" || { bad "imports incomplete"; FAILED=1; }

# ── 6. Devices ───────────────────────────────────────────────────────────
step "[6/7] Device nodes"
NEEDS_REBOOT=0
for d in /dev/spidev0.0 /dev/i2c-1 /dev/ttyAMA0; do
    if [ -e "$d" ]; then ok "$d present"; else note "$d not yet -- appears after reboot"; NEEDS_REBOOT=1; fi
done

# ── 7. Protect against the thing that caused all this ────────────────────
# The corruption came from pulling power on a running Pi, not from a bad
# card: every check showed zero I/O errors. On a battery-powered handheld
# that will happen again and again, so journald is told to keep less on
# disk and to flush, which narrows the window in which a sudden cut can
# leave metadata half-written. It is a mitigation, not a cure -- the real
# answer for the shipped device is a read-only root with an overlay.
step "[7/7] Reducing the blast radius of a sudden power cut"
sudo mkdir -p /etc/systemd/journald.conf.d
sudo tee /etc/systemd/journald.conf.d/10-handheld.conf >/dev/null <<'CONF'
[Journal]
Storage=volatile
RuntimeMaxUse=32M
CONF
ok "journal moved to RAM (less metadata churn on the card)"
echo "mmcblk0" | sudo tee /sys/block/mmcblk0/queue/scheduler >/dev/null 2>&1 || true

# MENU -> SHUT DOWN? -> SCAN powers the Pi off; this hook puts
# "SAFE TO SWITCH OFF" on the ESP32's screen once the card is unmounted.
# -D: Trixie does not ship the system-shutdown folder; systemd still runs it.
if sudo install -D -m 755 "$REPO_DIR/deploy/pi/ricescanner-safe-off" \
        /usr/lib/systemd/system-shutdown/ricescanner-safe-off; then
    ok "shutdown hook installed (SAFE TO SWITCH OFF on the TFT)"
else
    bad "could not install the shutdown hook"; FAILED=1
fi

printf '\n%s────────────────────────────────────────────────%s\n' "$B" "$O"
if [ "$FAILED" = 0 ]; then
    printf '%sProvisioning complete.%s\n' "$G$B" "$O"
else
    printf '%sProvisioning finished WITH FAILURES -- read the FAIL lines above.%s\n' "$R$B" "$O"
fi
if [ "$NEEDS_REBOOT" = 1 ]; then
    printf '\nOne reboot is needed for the device nodes:  sudo reboot\n'
fi
printf '────────────────────────────────────────────────\n'
exit "$FAILED"
