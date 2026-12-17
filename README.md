# Rice Disease Detection Handheld Scanner

**Statement No.:** EMX-2026-RICEBOT-02
**Builder:** Emathrix Technologies, Cabuyao City, Laguna

Solar-powered, AI-assisted handheld multimodal diagnostic device integrating
**RGB–NIR spectral imaging** and a **κ-carrageenan microneedle electrochemical
biosensor** for in-field rice disease detection.

---

## Hardware Target

| Subsystem | Component |
|-----------|-----------|
| Compute | Raspberry Pi 5 (4 GB) + Hailo-8 AI HAT+ (26 TOPS, PCIe) |
| Cameras | RGB Camera Module 3 (CSI 0), NoIR / NIR Module 3 (CSI 1) |
| Display | 2.4" TFT, ILI9341, 240 × 320 colour (SPI0) |
| MCU | ESP32 DevKit (potentiostat, ADC, buttons, LED) |
| Biosensor | DIY potentiostat — MCP4725 DAC + MCP6004 (control amp, RE buffer, TIA, virtual-ground buffer) + ADS1115 16-bit ADC, three-electrode microneedle (WE / RE Ag/AgCl / CE) |
| Power | LiPo + buck-boost 5V/5A + 20 W solar top-up |
| Link | Pi 5 ↔ ESP32 over UART @ 115200 (Pi GPIO14/15 ↔ ESP32 GPIO16/17) |

---

## Repository Layout

```
pi5/         Raspberry Pi 5 Python — cameras, AI, fusion, TFT display, UART, DB, Flask monitor
esp32/       ESP32 C++/Arduino — potentiostat DPV, ADS1115, buttons, LED, UART (PlatformIO)
training/    Workstation model training — PyTorch → ONNX → HEF, dataset tooling
docs/        WIRING.md, ARCHITECTURE.md, CAPTURE_GUIDE.md, schematic generator
scripts/     setup_db, run, hardware self-test
tests/       pytest suites (hardware-aware, mock fallbacks)
setup.sh     One-command Pi 5 setup (no Docker)
```

Dependencies are split in three, so a failed install in one layer cannot take
the others down with it:

| file | what it holds | where |
|---|---|---|
| `requirements.txt` | display, cameras, UART, I2C, database | the device — required |
| `requirements-ai.txt` | ONNX / torch / tensorflow backends | the device — optional, large |
| `requirements-training.txt` | training and report tooling | workstation only |

`picamera2` is deliberately in none of them: it comes from apt
(`python3-picamera2`) and pip cannot build it. The venv must therefore be
created with `--system-site-packages`, which `setup.sh` does.

---

## Quick Start

### Raspberry Pi 5
```bash
git clone https://github.com/emathrixacademy/ricediseasedetection_handheld.git
cd ricediseasedetection_handheld
bash setup.sh            # system deps, venv, PostgreSQL, interfaces, self-test
sudo reboot             # apply UART/SPI/I2C changes
bash scripts/run.sh     # start main.py + monitoring dashboard
```
Install the Hailo runtime separately per
[hailo-rpi5-examples](https://github.com/hailo-ai/hailo-rpi5-examples).

**TFT stays dark?** Bring the display up one layer at a time — the stages fail
differently, so the first failure names the fault:
```bash
source venv/bin/activate
python scripts/lcd_bringup.py          # 0 environment, 1 backlight, 2 init, 3 colour, 4 geometry, 5 app
LCD_BL=-1 python scripts/lcd_bringup.py   # if the module's LED pin goes straight to 3.3 V
LCD_SPI_HZ=8000000 python scripts/lcd_bringup.py  # if the picture is noisy or torn
```

### ESP32 Firmware
```bash
pip install platformio
pio run -d esp32 --target upload --upload-port /dev/ttyUSB0
pio device monitor --baud 115200
```

### Running Components Individually
```bash
python -m pi5.main                 # scanner (one mock scan cycle)
python -m pi5.monitor.dashboard    # http://<pi-ip>:5000
python scripts/simulate.py         # hardware-in-the-loop simulation
```

> **Run modules with `-m` from the project root.** `pi5/` and `training/utils/`
> use relative imports, so invoking them by file path (`python
> pi5/monitor/dashboard.py`) raises `ImportError: attempted relative import
> with no known parent package`. Worse, `python pi5/main.py` does *not* error —
> it silently disables every subsystem and reports `unknown`. Always use
> `python -m pi5.main` and `python -m pi5.monitor.dashboard`.

---

## Disease Classes

Chosen for the Philippines: common there, visible to the camera, and with public
training photos (see `docs/RETRAINING.md`). The RGB model has 13 outputs; the scanner
reports 14 conditions (water deficit and heat stress come from the NIR/biosensor side).

| Label | Type |
|-------|------|
| `healthy` | Control |
| `rice_blast` | Fungal: *Pyricularia oryzae* |
| `bacterial_leaf_blight` | Bacterial: *Xanthomonas oryzae* pv. *oryzae* |
| `bacterial_leaf_streak` | Bacterial: *X. oryzae* pv. *oryzicola* |
| `brown_spot` | Fungal: *Cochliobolus miyabeanus* |
| `tungro` | Viral (RTBV + RTSV), carried by the green leafhopper |
| `leaf_scald` | Fungal |
| `bacterial_panicle_blight` | Bacterial: *Burkholderia glumae* (grain rot) |
| `stem_borer` | Insect: dead heart / white head |
| `hispa` | Insect: rice hispa |
| `leaf_folder` | Insect: rice leaf folder |
| `nitrogen_deficiency` | Nutrient (switched off on the device until checked on own captures) |
| `water_deficit`, `heat_stress` | Abiotic (NIR / biosensor) |

Not yet in the model (no training photos): neck blast, sheath blight, sheath rot,
false smut, rice bug damage. They can already be labelled on the site's label page.

-----|-------|------|
| 0 | `healthy` | Control |
| 1 | `rice_blast` | Biotic — *Magnaporthe oryzae* |
| 2 | `bacterial_leaf_blight` | Biotic — *Xanthomonas oryzae* pv. *oryzae* |
| 3 | `nitrogen_deficiency` | Abiotic |
| 4 | `water_deficit` | Abiotic |
| 5 | `heat_stress` | Abiotic |

---

## Signal Flow

```
Plant Sap → Hydrogel → WE redox → MCP6004 TIA → ADS1115 → ESP32 DPV → UART ─┐
RGB Camera → Pi 5 CSI0 → Hailo-8 → disease classification ─────────────────┤
NoIR Camera → Pi 5 CSI1 → NDVI + AI → stress classification ────────────────┤
                                                                            ↓
                                              Decision Fusion (RGB 0.5 / NIR 0.3 / Bio 0.2)
                                                                            ↓
                                                    TFT result  +  PostgreSQL log
```

See [docs/WIRING.md](docs/WIRING.md), [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md),
and [docs/CAPTURE_GUIDE.md](docs/CAPTURE_GUIDE.md) for full detail.

---

## UART Protocol (115200 baud, text, newline-terminated)

**Pi → ESP32:** `CMD:SCAN` · `CMD:LED:ON` · `CMD:LED:OFF` · `CMD:LED:BLINK` · `CMD:BATTERY` · `CMD:STATUS`

**ESP32 → Pi:**
```
DATA:BIOSENSOR:<peak_current_ua>,<peak_voltage_v>,<re_voltage_v>,<raw_json>
DATA:BATTERY:<voltage_v>
DATA:BUTTON:<1|2|3>
DATA:STATUS:OK
ERR:<message>
```

---

## Build Rules

1. Pi 5 = Python only; ESP32 = C++/Arduino only.
2. Local PostgreSQL (`ricescanner`), no cloud, no Docker.
3. PyTorch primary → ONNX → HEF (Hailo); TensorFlow secondary.
4. Config lives in one place: `pi5/config.py` (Python), `esp32/src/config.h` (C++).
5. UART protocol strings match exactly on both sides.
6. All images saved to disk **and** logged to PostgreSQL with metadata.

---

## License

Proprietary — Emathrix Technologies. Background IP per service agreement EMX-2026-RICEBOT-02.
