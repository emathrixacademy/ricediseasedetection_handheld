#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────
# install_display.sh — get the TFT working, and nothing else.
#
#     bash scripts/install_display.sh
#
# setup.sh installs the whole system, including torch and tensorflow, which
# on a Pi 5 can take half an hour and are not needed to light up a screen.
# This installs only what the display, the UART link and the I2C bus need:
# a few megabytes, about two minutes.
#
# Run setup.sh later, once the panel works.
# ─────────────────────────────────────────────────────────────
set -uo pipefail          # deliberately NOT -e: each step reports for itself

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

GREEN=$'\033[92m'; RED=$'\033[91m'; YEL=$'\033[93m'; BOLD=$'\033[1m'; OFF=$'\033[0m'
step() { printf '\n%s==> %s%s\n' "$BOLD" "$1" "$OFF"; }
ok()   { printf '    %sOK%s   %s\n' "$GREEN" "$OFF" "$1"; }
bad()  { printf '    %sFAIL%s %s\n' "$RED" "$OFF" "$1"; }
warn() { printf '    %sNOTE%s %s\n' "$YEL" "$OFF" "$1"; }

if [ ! -f pi5/display/lcd_driver.py ]; then
    bad "run this from the project, e.g. cd ~/ricediseasedetection_handheld"
    exit 1
fi

# ── 1. system packages ───────────────────────────────────────
step "[1/5] System packages"
sudo apt update -qq
# python3-picamera2 is pulled in now so the venv can see it later; pip cannot
# build it, and leaving it out is what used to break the whole install.
if sudo apt install -y python3-venv python3-pip python3-picamera2 \
                       python3-libcamera libcamera-dev i2c-tools; then
    ok "apt packages installed"
else
    bad "apt failed — fix that first, nothing below will work"
    exit 1
fi

# ── 2. the virtualenv ────────────────────────────────────────
step "[2/5] Virtual environment"
# A venv without --system-site-packages cannot see the apt-installed
# picamera2, and pip then tries to build it from source and dies. An existing
# venv in that state is rebuilt, not patched.
if [ -d venv ] && grep -qi "include-system-site-packages *= *false" venv/pyvenv.cfg 2>/dev/null; then
    warn "existing venv cannot see system packages — rebuilding it"
    rm -rf venv
fi
if [ ! -d venv ]; then
    python3 -m venv --system-site-packages venv || { bad "venv creation failed"; exit 1; }
    ok "venv created"
else
    ok "venv already usable"
fi
set +u; source venv/bin/activate; set -u
python -m pip install --upgrade pip -q
ok "using $(python --version 2>&1), pip $(pip --version | cut -d' ' -f2)"

# ── 3. the device packages ───────────────────────────────────
step "[3/5] Display, serial and I2C packages"
if pip install -r requirements.txt; then
    ok "requirements.txt installed"
else
    bad "pip install failed — send the output above, do not continue"
    exit 1
fi

step "[4/5] Verifying the imports"
python - <<'PY'
import importlib, sys
need = [("luma.lcd", "the ILI9341 driver"), ("spidev", "SPI access"),
        ("RPi.GPIO", "DC/RST pins"), ("serial", "the ESP32 link"),
        ("smbus2", "I2C"), ("PIL", "drawing"), ("numpy", "images")]
missing = []
for name, why in need:
    try:
        importlib.import_module(name)
    except Exception as exc:
        missing.append((name, why, exc))
if missing:
    for name, why, exc in missing:
        print(f"    MISSING {name} ({why}): {type(exc).__name__}: {exc}")
    sys.exit(1)
import RPi.GPIO
if "lgpio" not in sys.modules and not hasattr(RPi.GPIO, "LGPIO_VERSION"):
    # The original RPi.GPIO talks to a register map the Pi 5 does not have.
    print(f"    WARNING: RPi.GPIO came from {RPi.GPIO.__file__}")
    print("             That looks like the original, which cannot drive a Pi 5.")
    print("             Fix: pip uninstall -y RPi.GPIO && pip install rpi-lgpio")
else:
    print("    rpi-lgpio shim in place (correct for the Pi 5)")
print("    every display import resolved")
PY
if [ $? -ne 0 ]; then
    bad "imports incomplete — send the lines above"
    exit 1
fi
ok "software is ready"

# ── 5. interfaces ────────────────────────────────────────────
step "[5/5] Enabling SPI, I2C and UART"
sudo raspi-config nonint do_spi 0         || true
sudo raspi-config nonint do_i2c 0         || true
sudo raspi-config nonint do_serial_hw 0   || true
sudo raspi-config nonint do_serial_cons 1 || true
CONFIG_TXT=/boot/firmware/config.txt
if [ -f "$CONFIG_TXT" ]; then
    grep -q "^dtparam=spi=on"     "$CONFIG_TXT" || echo "dtparam=spi=on"     | sudo tee -a "$CONFIG_TXT" >/dev/null
    grep -q "^dtparam=i2c_arm=on" "$CONFIG_TXT" || echo "dtparam=i2c_arm=on" | sudo tee -a "$CONFIG_TXT" >/dev/null
    grep -q "^enable_uart=1"      "$CONFIG_TXT" || echo "enable_uart=1"      | sudo tee -a "$CONFIG_TXT" >/dev/null
fi
sudo usermod -aG spi,i2c,gpio,dialout "$USER" 2>/dev/null || true
ok "interfaces enabled"

if [ -e /dev/spidev0.0 ]; then
    ok "/dev/spidev0.0 already present"
    NEEDS_REBOOT=0
else
    warn "/dev/spidev0.0 not there yet — it appears after a reboot"
    NEEDS_REBOOT=1
fi

printf '\n%s────────────────────────────────────────────────%s\n' "$BOLD" "$OFF"
printf '%sDisplay software installed.%s\n\n' "$GREEN$BOLD" "$OFF"
if [ "$NEEDS_REBOOT" = 1 ]; then
    cat <<'EOF'
Next, in order:

  sudo reboot

then, once it is back:

  cd ~/ricediseasedetection_handheld
  source venv/bin/activate
  python scripts/lcd_probe.py --hz 1000000
EOF
else
    cat <<'EOF'
Next:

  python scripts/lcd_probe.py --hz 1000000

That talks to the panel with spidev and two GPIO pins, with no driver in
between. If it paints three solid colours, the hardware is sound.
EOF
fi
printf '────────────────────────────────────────────────\n'
