"""Central configuration for the Pi5 rice disease scanner."""

import os

# Conditions the scanner can report. The RGB model's outputs are matched to these
# by name (pi5/ai/model_loader.probs_in_config_order), so the order here is the
# display order, not the model's. Chosen for the Philippines (docs/RETRAINING.md,
# "Classes"): common there, visible to the camera, with public training photos.
# water_deficit / heat_stress come from the NIR and biosensor side, not the RGB model.
CLASSES = [
    "healthy",
    "rice_blast",
    "bacterial_leaf_blight",
    "bacterial_leaf_streak",
    "brown_spot",
    "tungro",
    "leaf_scald",
    "bacterial_panicle_blight",
    "stem_borer",
    "hispa",
    "leaf_folder",
    "nitrogen_deficiency",
    "water_deficit",
    "heat_stress",
]
NUM_CLASSES = len(CLASSES)

# Model outputs the scanner does not trust yet: their probability is treated as
# "not one of my conditions" (it lowers the confidence, leading to "Uncertain
# result") instead of producing a diagnosis. Nitrogen deficiency is trained on a
# single public experiment; on photos from other cameras the model called almost
# everything nitrogen deficiency (see the website's Sample tests). Remove it from
# this list only after checking it on the scanner's own labelled captures.
DISABLED_MODEL_CLASSES = [c for c in os.getenv(
    "DISABLED_MODEL_CLASSES", "nitrogen_deficiency").split(",") if c]

# Late-fusion default weights (should sum to ~1.0)
FUSION_WEIGHTS = {
    "rgb": 0.5,
    "nir": 0.3,
    "biosensor": 0.2,
}

# Model input geometry
IMAGE_SIZE = (224, 224)

# ImageNet normalization constants (MobileNetV3-style preprocessing)
NORM_MEAN = [0.485, 0.456, 0.406]
NORM_STD = [0.229, 0.224, 0.225]

# Model artifacts. Each classifier loads the first file that exists, in this
# order: the compiled Hailo-8 .hef (runs on the accelerator), the .onnx
# (CPU fallback), then the PyTorch .pt from training. RGB_MODEL_PATH /
# NIR_MODEL_PATH force one file. None found -> random mock, flagged as such.
MODEL_DIR = os.getenv("MODEL_DIR", "pi5/models")
RGB_MODEL_CANDIDATES = [os.path.join(MODEL_DIR, f) for f in
                        ("rgb_model.hef", "rgb_model.onnx", "rgb_model.pt")]
NIR_MODEL_CANDIDATES = [os.path.join(MODEL_DIR, f) for f in
                        ("nir_model.hef", "nir_model.onnx", "nir_model.pt")]
RGB_MODEL_PATH = os.getenv("RGB_MODEL_PATH")
NIR_MODEL_PATH = os.getenv("NIR_MODEL_PATH")
HAILO_HEF_PATH = os.path.join(MODEL_DIR, "rgb_model.hef")  # hailo_inference demo
# Leaf check before any diagnosis: the share of the RGB frame that is plant
# (green, yellow or brown tissue; pi5/ai/leaf_features.py). The models answer
# with high confidence even for a workbench (Dec 2026: a desk scan came out
# "rice blast 99.9 %"), so a frame with too little plant is refused. Farm
# photos: at least 0.84 (1st percentile of 505); the desk scan: 0.31. But a
# single rice blade is narrow: held close it fills only a strip of the frame,
# and 0.40 refused a real leaf. The leaf-green share below is what tells a
# leaf from a desk, so the plant share only has to rule out an empty frame.
LEAF_MIN_COVER = float(os.getenv("LEAF_MIN_COVER", "0.12"))
# ...and at least this share of the frame must be leaf-green (hue 55-130):
# farm photos >= 0.82, the desk with a green cutting mat 0.05.
LEAF_MIN_GREEN = float(os.getenv("LEAF_MIN_GREEN", "0.08"))

# Test-time averaging of the RGB model (pi5/ai/rgb_classifier.predict_many):
# frames of the same leaf per scan, each also seen mirrored.
RGB_TTA_FRAMES = int(os.getenv("RGB_TTA_FRAMES", "3"))
RGB_TTA_FLIP = os.getenv("RGB_TTA_FLIP", "1") == "1"
# Colour-measurement model blended with the RGB model (pi5/ai/leaf_features.py);
# written by training/train_farm.py only when it helps. Absent -> CNN alone.
FEATURE_MODEL_PATH = os.getenv("FEATURE_MODEL_PATH", os.path.join(MODEL_DIR, "feature_model.json"))

# NIR model input: one channel, normalised like training/train_nir.py.
NIR_NORM_MEAN = 0.45
NIR_NORM_STD = 0.225

# ---------------------------------------------------------------------------
# Biosensor (DPV) -- must match esp32/src/config.h
# ---------------------------------------------------------------------------
# Analytes the ESP32 can sweep. polarity +1 = oxidation peak (positive
# current), -1 = reduction peak. NO3 settings are provisional (methods 8.4).
ANALYTES = {
    "H2O2": {"command": "CMD:SCAN:H2O2", "polarity": 1, "label": "H2O2"},
    "NO3": {"command": "CMD:SCAN:NO3", "polarity": -1, "label": "Nitrate"},
}
# What a scan measures, cycled with the MODE button: one analyte or both.
ANALYTE_MODES = [("H2O2",), ("NO3",), ("H2O2", "NO3")]
BIOSENSOR_FULL_SCALE_UA = 16.5   # 1.65 V / 100 kOhm, see WIRING.md section 4
# Calibration from plants of confirmed condition; until it exists the
# biosensor is recorded but left out of fusion (methods 9.7).
BIOSENSOR_CALIBRATION_PATH = os.getenv(
    "BIOSENSOR_CALIBRATION_PATH", os.path.join(MODEL_DIR, "biosensor_calibration.json"))

# Predefined management recommendations shown after a result (MENU button).
# Maintained by the research team; deploy/site/advisory.json must be a copy.
ADVISORY_PATH = os.getenv(
    "ADVISORY_PATH", os.path.join(os.path.dirname(os.path.abspath(__file__)), "advisory.json"))

# Database
DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://scanner_user:password@localhost:5432/ricescanner",
)

# Dashboard
DASHBOARD_PORT = int(os.getenv("DASHBOARD_PORT", "5000"))
DASHBOARD_HOST = os.getenv("DASHBOARD_HOST", "0.0.0.0")

# ---------------------------------------------------------------------------
# Battery — 3-cell (3S) Li-ion pack, ~12.6 V full.
# ---------------------------------------------------------------------------
# The ESP32 reads the pack through a divider on ADS1115 AIN2 and reports the
# pack voltage via DATA:BATTERY. The divider ratio is 12 (BATT_DIVIDER_RATIO in
# esp32/src/config.h): the first firmware assumed 2 and showed 2.07 V for a
# ~12.4 V pack. At full charge 12.6 / 12 = 1.05 V at the ADC pin.
BATTERY_CELLS = 3
BATTERY_NOMINAL_V = 3.7 * BATTERY_CELLS     # 11.1 V
BATTERY_MIN_V = 3.0 * BATTERY_CELLS         # 9.0 V: empty; below this the cells are damaged
BATTERY_MAX_V = 4.2 * BATTERY_CELLS         # 12.6 V: full charge
BATTERY_DIVIDER_RATIO = 12.0  # must match BATT_DIVIDER_RATIO in esp32/src/config.h
BATTERY_LOW_V = float(os.getenv("BATTERY_LOW_V", str(3.4 * BATTERY_CELLS)))  # 10.2 V: warn
BATTERY_POLL_S = 15          # how often the Pi asks the ESP32 for the voltage

# ---------------------------------------------------------------------------
# GPIO pin configuration (BCM numbering)
# ---------------------------------------------------------------------------

# Where the 2.4" TFT is wired. "esp32" (the handheld as built): the panel hangs
# off the ESP32's VSPI and the Pi sends each screen over UART as a CMD:SHOW
# line (see pi5/comms/uart_bridge.py and esp32/src/uart_comm.h). "pi": the
# older wiring below, with the panel on the Pi's SPI0.
LCD_TARGET = os.getenv("LCD_TARGET", "esp32").lower()

# LCD_TARGET=pi only:
# 2.4" TFT, ILI9341 controller, 240 x 320, on hardware SPI0 (write-only).
# VCC -> 3.3 V (pin 1), GND -> GND, SDI/MOSI -> GPIO10 (pin 19),
# SCK -> GPIO11 (pin 23), CS -> GPIO8/CE0 (pin 24), DC -> GPIO25 (pin 22),
# RESET -> GPIO24 (pin 18), LED -> backlight switch driven by GPIO18 (pin 12).
# The backlight draws more than a GPIO pin may source: GPIO18 drives an
# N-MOSFET (or NPN) low-side switch, it never powers the LED pin directly.
# SDO/MISO is not used. The module's touch pins (T_*) are left unconnected.
LCD_SPI_PORT = 0
LCD_SPI_DEVICE = 0           # CE0 = GPIO8
LCD_DC = 25                  # data / command select
LCD_RST = 24                 # reset
# Backlight switch gate. Set LCD_BL=-1 when the module's LED pin is wired
# straight to 3.3 V instead of through the switch -- which is how the common
# red "2.4 TFT SPI 240X320 V1.3" boards are usually hooked up, since they
# carry their own series resistor. With a pin number set but nothing attached,
# luma still claims the GPIO, and on a Pi 5 a refused claim raises during
# init: the driver then falls back to mock and the panel stays dark even
# though SPI was fine. -1 skips the claim and leaves the light always on.
LCD_BL = int(os.getenv("LCD_BL", "18"))
LCD_SPI_HZ = int(os.getenv("LCD_SPI_HZ", "32000000"))
# The ILI9341 is natively 320 x 240 (landscape); luma's rotate=1 turns it to
# portrait. Use 3 if the panel is mounted the other way up; 0 or 2 = landscape.
LCD_ROTATE = int(os.getenv("LCD_ROTATE", "1"))
LCD_WIDTH, LCD_HEIGHT = (240, 320) if LCD_ROTATE % 2 else (320, 240)
# Off the Pi the driver draws each screen into this PNG instead.
LCD_PREVIEW_PATH = os.getenv("LCD_PREVIEW_PATH", "pi5/data/lcd_preview.png")

# UART link to the ESP32 companion MCU
UART_TXD = 14                    # Pi TXD -> ESP32 RX (GPIO14)
UART_RXD = 15                    # Pi RXD <- ESP32 TX (GPIO15)
UART_PORT = os.getenv("UART_PORT", "/dev/ttyAMA0")
# 921600 so camera frames can be streamed to the ESP32's TFT (CMD:IMG).
# Must match UART2_BAUD in esp32/src/config.h.
UART_BAUD = int(os.getenv("UART_BAUD", "921600"))

# Live camera preview on the TFT. The frame is 320 x 224: the panel is
# 320 x 240 and the bottom 16 px hold the caption strip. 224 is a whole
# number of 16 px JPEG blocks, so the decoder never spills into the strip.
PREVIEW_SIZE = (320, 224)
PREVIEW_MAX_BYTES = 38000     # under the ESP32's IMG_MAX_BYTES (40000)
PREVIEW_ENABLED = os.getenv("PREVIEW_ENABLED", "1") != "0"

# Safe shutdown from the MENU cycle. Cutting power on a running Pi can corrupt
# the SD card (it happened to the previous card), so the last MENU screen asks
# for SCAN to power the Pi off properly. The service user needs passwordless
# sudo for this; "" disables the option (e.g. on a dev machine).
SHUTDOWN_COMMAND = os.getenv("SHUTDOWN_COMMAND", "sudo -n systemctl poweroff")

# ---------------------------------------------------------------------------
# Camera configuration
# ---------------------------------------------------------------------------

# Which camera is which is decided from the sensor model ("imx708_noir" vs
# "imx708"), because libcamera's numbering does not follow the CSI ports: on
# the handheld the NoIR module is camera 0. See pi5/camera/select.py. Set
# these in the environment only to force a number.
def _cam_env(name):
    v = os.getenv(name)
    return int(v) if v not in (None, "") else None


RGB_CAMERA_NUM = _cam_env("RGB_CAMERA_NUM")   # None = auto (the non-NoIR one)
NIR_CAMERA_NUM = _cam_env("NIR_CAMERA_NUM")   # None = auto (the NoIR one)

# NDVI from the filtered NoIR camera. With a red-blocking (blue/"infragram")
# filter the sensor's red channel sees NIR and blue sees visible light: set
# NIR=0, VIS=2. With a blue-blocking (red) filter it is the other way round,
# NIR in blue (2), visible red in red (0).
# The handheld has a BLUE filter on its NoIR camera, so the default is the
# blue-filter one: NIR in red (0), visible in blue (2).
NDVI_NIR_CHANNEL = int(os.getenv("NDVI_NIR_CHANNEL", "0"))
NDVI_VIS_CHANNEL = int(os.getenv("NDVI_VIS_CHANNEL", "2"))

# Fixed white balance for the NoIR camera (red gain, blue gain). Auto white
# balance pulled its frames to grey and changed the channel ratio from shot to
# shot, which NDVI depends on. 1.6 / 1.6 gives the classic NoIR purple-pink
# look on the handheld's blue-filtered module. "auto" restores AWB.
NIR_COLOUR_GAINS = os.getenv("NIR_COLOUR_GAINS", "1.6,1.6")

INFERENCE_RESOLUTION = (224, 224)    # size fed to the models
CAPTURE_RESOLUTION = (640, 480)      # native capture size

# ---------------------------------------------------------------------------
# Filesystem paths and model artifacts
# ---------------------------------------------------------------------------

IMAGE_DIR = "pi5/data/images"
# Every scan, one JSON line: the scanner's own training record (pi5/main.py).
SCAN_LOG = os.getenv("SCAN_LOG", "pi5/data/scans.jsonl")
# Blank level from the last electrode test (pi5/electrode_check.py, MENU ->
# ELECTRODE TEST?); scans whose peak is not above it are marked "blank".
BIOSENSOR_BLANK_PATH = os.getenv("BIOSENSOR_BLANK_PATH", "pi5/data/biosensor_blank.json")
# Health snapshot the scanner writes for the update page (pi5/updater.py).
HEALTH_PATH = os.getenv("HEALTH_PATH", "pi5/data/health.json")

# Buttons, by position under the screen: ids (DATA:BUTTON:<id>; 1 = GPIO32,
# 2 = GPIO33, 3 = GPIO34) of the LEFT, MIDDLE and RIGHT button. Left = BACK,
# middle (red) = OK / SCAN, right = NEXT. Checked on the assembled device
# (Dec 2026): the middle button sends id 2 (it stepped BACK to SHUT DOWN) and
# the right one id 1 (it started a scan), so the left one is id 3. If two
# come out swapped, set BUTTON_LAYOUT (no rebuild of the firmware needed).
BUTTON_LAYOUT = [int(x) for x in os.getenv("BUTTON_LAYOUT", "3,2,1").split(",")]
BUTTON_ROLES = dict(zip(BUTTON_LAYOUT, ("back", "ok", "next")))

# Field update page (pi5/updater.py, its own service); shown on the STATUS screen.
UPDATER_PORT = int(os.getenv("UPDATER_PORT", "8090"))

# Late-fusion scalar weights (dict form provided above as FUSION_WEIGHTS)
FUSION_WEIGHT_RGB = FUSION_WEIGHTS["rgb"]
FUSION_WEIGHT_NIR = FUSION_WEIGHTS["nir"]
FUSION_WEIGHT_BIOSENSOR = FUSION_WEIGHTS["biosensor"]


if __name__ == "__main__":
    print("CLASSES:", CLASSES)
    print("FUSION_WEIGHTS:", FUSION_WEIGHTS)
    print("DATABASE_URL:", DATABASE_URL)
    print("UART:", UART_PORT, "@", UART_BAUD)
    print("RGB cam:", RGB_CAMERA_NUM, "NIR cam:", NIR_CAMERA_NUM)
    print("Inference res:", INFERENCE_RESOLUTION, "Capture res:", CAPTURE_RESOLUTION)
    print("IMAGE_DIR:", IMAGE_DIR, "MODEL_DIR:", MODEL_DIR)
