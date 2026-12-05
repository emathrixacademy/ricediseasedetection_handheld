#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────
# Rice Disease Detection Handheld — one-command setup (no Docker)
# Run on the Raspberry Pi 5:  bash setup.sh
#
# Order matters here. The hardware stack (display, cameras, UART, I2C) is
# installed and verified BEFORE the optional AI stack, and a failure in the
# AI stack is reported but does not abort the run. Previously everything
# lived in one requirements.txt behind `set -e`: picamera2 cannot be built by
# pip, so the install died at step 2 and luma.lcd / spidev / rpi-lgpio were
# never installed. The symptom was a dark TFT, and nothing pointed at setup.
# ─────────────────────────────────────────────────────────────
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$REPO_ROOT"

AI_OK=1
DB_OK=1

echo "==> [1/7] Installing system dependencies..."
sudo apt update
sudo apt install -y \
    python3-pip python3-venv \
    postgresql postgresql-contrib libpq-dev \
    libcamera-dev python3-picamera2 python3-libcamera \
    python3-libgpiod \
    i2c-tools

echo "==> [2/7] Enabling interfaces (UART, SPI, I2C)..."
# Done before the Python work so that /dev/spidev0.0 and /dev/i2c-1 exist for
# the self-test at the end on every run after the first reboot.
sudo raspi-config nonint do_serial_hw 0   || true   # UART hardware ON
sudo raspi-config nonint do_serial_cons 1 || true   # serial login shell OFF
sudo raspi-config nonint do_spi 0         || true   # SPI ON
sudo raspi-config nonint do_i2c 0         || true   # I2C ON
CONFIG_TXT=/boot/firmware/config.txt
if [ -f "$CONFIG_TXT" ]; then
    grep -q "^enable_uart=1"   "$CONFIG_TXT" || echo "enable_uart=1"   | sudo tee -a "$CONFIG_TXT"
    grep -q "^dtoverlay=uart0" "$CONFIG_TXT" || echo "dtoverlay=uart0" | sudo tee -a "$CONFIG_TXT"
    # SPI0 drives the ILI9341. raspi-config normally adds this, but a config
    # written by an image builder sometimes carries dtparam=spi=off instead.
    grep -q "^dtparam=spi=on"  "$CONFIG_TXT" || echo "dtparam=spi=on"  | sudo tee -a "$CONFIG_TXT"
    grep -q "^dtparam=i2c_arm=on" "$CONFIG_TXT" || echo "dtparam=i2c_arm=on" | sudo tee -a "$CONFIG_TXT"
fi
# SPI and I2C need the user in those groups to be opened without sudo.
sudo usermod -aG spi,i2c,gpio,dialout "$USER" 2>/dev/null || true

echo "==> [3/7] Creating Python virtual environment..."
# --system-site-packages is required, not a preference: picamera2 and
# libcamera come from apt (step 1) and cannot be pip-installed, so the venv
# has to be able to see the system packages. A venv made without the flag is
# recreated rather than silently left broken.
if [ -d venv ] && grep -qi "include-system-site-packages *= *false" venv/pyvenv.cfg 2>/dev/null; then
    echo "    existing venv cannot see system packages (no picamera2) -- recreating"
    rm -rf venv
fi
if [ ! -d venv ]; then
    python3 -m venv --system-site-packages venv
fi
# The activate script reads unset variables; -u would abort on it.
set +u
# shellcheck disable=SC1091
source venv/bin/activate
set -u
pip install --upgrade pip wheel

echo "==> [4/7] Installing device dependencies (display, serial, I2C, DB)..."
pip install -r requirements.txt

# Fail here, loudly, rather than let a missing display package show up later
# as a panel that simply stays dark.
python - <<'PY'
import importlib, sys

# (import name, what breaks without it)
needed = [
    ("luma.lcd",   "the ILI9341 TFT driver"),
    ("spidev",     "SPI access to the panel"),
    ("RPi.GPIO",   "DC/RST/backlight pins (provided by rpi-lgpio on the Pi 5)"),
    ("serial",     "the UART link to the ESP32"),
    ("smbus2",     "the I2C link to the ADS1115/MCP4725"),
    ("PIL",        "drawing the screens"),
    ("numpy",      "image handling"),
]
missing = []
for name, why in needed:
    try:
        importlib.import_module(name)
    except Exception as exc:
        missing.append((name, why, exc))

if missing:
    print("    DEVICE DEPENDENCIES MISSING:")
    for name, why, exc in missing:
        print(f"      {name:<10} -- needed for {why}")
        print(f"                    {type(exc).__name__}: {exc}")
    sys.exit(1)
print("    device dependencies OK (display, serial, I2C, imaging)")

# RPi.GPIO importing is not enough: the name is claimed by two packages. The
# original RPi.GPIO cannot drive a Pi 5 -- its pins hang off the RP1
# south-bridge and the old register map is gone -- and Raspberry Pi OS ships
# it as a system package, which --system-site-packages now makes visible
# inside the venv. The venv's own copy wins on sys.path, so rpi-lgpio should
# shadow it; this proves that rather than assuming it.
import RPi.GPIO  # noqa: E402
if "lgpio" not in sys.modules and not hasattr(RPi.GPIO, "LGPIO_VERSION"):
    print(f"    WARNING: RPi.GPIO resolved to {RPi.GPIO.__file__}")
    print("             This looks like the original RPi.GPIO, which fails")
    print("             on a Pi 5. The display and backlight will not work.")
    print("               pip uninstall -y RPi.GPIO && pip install rpi-lgpio")
else:
    print("    RPi.GPIO is the rpi-lgpio shim (correct for the Pi 5)")

try:
    import picamera2  # noqa: F401
    print("    picamera2 OK (from apt, visible through --system-site-packages)")
except Exception as exc:
    print(f"    WARNING: picamera2 not importable ({exc}).")
    print("             Install it with apt, not pip:")
    print("               sudo apt install -y python3-picamera2 python3-libcamera")
    print("             and make sure the venv was created with --system-site-packages.")
PY

echo "==> [5/7] Installing AI backends (optional, large)..."
# Deliberately non-fatal. The device runs without these -- model_loader.py
# falls back to a flagged mock -- and a missing aarch64 wheel must not take
# the working hardware down with it.
if pip install -r requirements-ai.txt; then
    echo "    AI backends installed"
else
    AI_OK=0
    echo "    WARNING: AI backends failed to install."
    echo "             The device still runs: cameras, display, UART and the"
    echo "             potentiostat all work, but predictions will be RANDOM"
    echo "             MOCKS until a backend is present. Retry with:"
    echo "               source venv/bin/activate && pip install -r requirements-ai.txt"
fi

echo "==> [6/7] Setting up PostgreSQL database (ricescanner)..."
if bash scripts/setup_db.sh; then
    echo "    database ready"
else
    DB_OK=0
    echo "    WARNING: database setup failed -- scans will not be saved."
    echo "             Retry with: bash scripts/setup_db.sh"
fi

mkdir -p pi5/data/images pi5/models

echo "==> [7/7] Running hardware self-test..."
python scripts/test_hardware.py || echo "    (hardware test reported issues — review above)"

echo
echo "────────────────────────────────────────────────────────────"
echo "Setup complete."
[ "$AI_OK" = 1 ] || echo "  !! AI backends NOT installed — predictions are random mocks."
[ "$DB_OK" = 1 ] || echo "  !! Database NOT set up — scans will not be saved."
cat <<'EOF'

  * TFT still dark? Stage the display stack and find the bad wire:
      source venv/bin/activate && python scripts/lcd_bringup.py
  * Install the Hailo runtime separately:
      https://github.com/hailo-ai/hailo-rpi5-examples
  * Flash the ESP32 firmware:
      pip install platformio && pio run -d esp32 --target upload
  * Reboot to apply UART/SPI/I2C and group changes:  sudo reboot
  * Start the system:                                bash scripts/run.sh
────────────────────────────────────────────────────────────
EOF
