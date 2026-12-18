"""2.4" ILI9341 TFT (240 x 320) driver for the handheld scanner.

Where the panel is depends on ``config.LCD_TARGET``:

* ``esp32`` (the handheld as built): the panel is wired to the ESP32. Each
  screen is sent over UART as one ``CMD:SHOW`` line and the ESP32 draws it.
  The Pillow preview below is still drawn, for tests, videos and debugging.
* ``pi``: the panel is on the Pi's SPI0 and the Pillow image is pushed to it
  with luma.lcd.

Every screen is drawn into a Pillow image first; on the ``pi`` target it is
then pushed to the panel with luma.lcd. Without the panel (no luma / spidev / lgpio, e.g. on a laptop)
the driver runs as a mock: it still draws the same image, saves it to
``config.LCD_PREVIEW_PATH`` and prints a text summary, and flags itself via
``self.mock``.

Wiring for the ``pi`` target (Pi 5, BCM numbering):
    VCC  -> 3.3 V (pin 1)         GND   -> common GND
    SDI  -> GPIO10 MOSI (pin 19)  SCK   -> GPIO11 SCLK (pin 23)
    CS   -> GPIO8 CE0  (pin 24)   DC    -> GPIO25 (pin 22)
    RST  -> GPIO24     (pin 18)   LED   -> backlight switch, gate on GPIO18
SDO/MISO and the touch pins are not connected.

If the module's LED pin goes straight to 3.3 V instead of through the switch
-- the usual wiring for the red "2.4 TFT SPI 240X320 V1.3" boards, which carry
their own series resistor -- run with ``LCD_BL=-1`` so the driver does not try
to claim a backlight pin that is not there.

On a Pi 5 luma's GPIO calls go through ``rpi-lgpio`` (RPi.GPIO itself does
not support the Pi 5's RP1 chip).
"""

import os

import numpy as np

from .. import config

LCD_WIDTH = config.LCD_WIDTH
LCD_HEIGHT = config.LCD_HEIGHT

try:
    from PIL import Image, ImageDraw, ImageFont  # type: ignore
    _PIL_AVAILABLE = True
except Exception:  # pragma: no cover - Pillow is in requirements
    Image = ImageDraw = ImageFont = None
    _PIL_AVAILABLE = False

try:
    from luma.core.interface.serial import spi  # type: ignore
    from luma.lcd.device import ili9341  # type: ignore
    _LCD_AVAILABLE = True
    _LCD_IMPORT_ERROR = None
except Exception as _exc:  # luma.lcd, spidev or RPi.GPIO missing
    spi = ili9341 = None
    _LCD_AVAILABLE = False
    # Kept so init() can name the missing package. "mock" alone sent people
    # looking at the ribbon cable when the real cause was a package that had
    # never been installed.
    _LCD_IMPORT_ERROR = _exc

# Colours (RGB).
BG = (12, 18, 16)
INK = (235, 240, 236)
MUTED = (140, 156, 150)
BRAND = (46, 160, 96)
WARN = (240, 180, 40)
BAD = (225, 72, 60)

# Screen label and accent colour per class.
DISPLAY_LABELS = {
    "healthy": ("Healthy", BRAND),
    "rice_blast": ("Rice blast", BAD),
    "bacterial_leaf_blight": ("Bacterial leaf blight", BAD),
    "bacterial_leaf_streak": ("Bacterial leaf streak", BAD),
    "brown_spot": ("Brown spot", BAD),
    "tungro": ("Tungro", BAD),
    "leaf_scald": ("Leaf scald", BAD),
    "bacterial_panicle_blight": ("Panicle blight", BAD),
    "stem_borer": ("Stem borer", BAD),
    "hispa": ("Rice hispa", BAD),
    "leaf_folder": ("Leaf folder", BAD),
    "nitrogen_deficiency": ("Nitrogen deficiency", WARN),
    "water_deficit": ("Water deficit", WARN),
    "heat_stress": ("Heat stress", WARN),
    "unknown": ("Unknown", MUTED),
}

_FONT_FILES = ("DejaVuSans-Bold.ttf", "DejaVuSans.ttf", "arialbd.ttf", "arial.ttf")


def _font(size):
    """A TrueType font at ``size`` px, or Pillow's built-in bitmap font."""
    for name in _FONT_FILES:
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _wrap(draw, text, font, width):
    """Split ``text`` into lines that fit ``width`` pixels."""
    lines, line = [], ""
    for word in str(text).split():
        trial = f"{line} {word}".strip()
        if draw.textlength(trial, font=font) <= width or not line:
            line = trial
        else:
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines


class LCDDriver:
    """High-level screens for the 2.4\" TFT (240 x 320 portrait by default)."""

    def __init__(self, uart=None):
        self.width = LCD_WIDTH
        self.height = LCD_HEIGHT
        self.target = config.LCD_TARGET
        self.uart = uart           # UARTBridge, for the esp32 target
        if self.target == "esp32":
            # Nothing reaches the glass without a real serial link.
            self.mock = uart is None or bool(getattr(uart, "mock", True))
        else:
            self.mock = not _LCD_AVAILABLE
        self._device = None
        self.battery_v = None      # shown in the header when known
        self.last_image = None     # the most recent frame, for tests/preview

    def init(self):
        """Initialise the panel. Safe to call once at startup."""
        if self.target == "esp32":
            if self.mock:
                print("[LCDDriver:mock] screen is on the ESP32 but there is no UART "
                      f"link; preview at {config.LCD_PREVIEW_PATH}")
            else:
                print("[LCDDriver] screen is on the ESP32; screens go over UART")
            return
        if self.mock:
            print("[LCDDriver:mock] init (240x320 TFT, preview at "
                  f"{config.LCD_PREVIEW_PATH})")
            if _LCD_IMPORT_ERROR is not None:
                print(f"[LCDDriver:mock] reason: {type(_LCD_IMPORT_ERROR).__name__}: "
                      f"{_LCD_IMPORT_ERROR}")
                print("[LCDDriver:mock] on the Pi, install the display stack: "
                      "pip install -r requirements.txt")
            return
        try:
            serial = spi(
                port=config.LCD_SPI_PORT,
                device=config.LCD_SPI_DEVICE,
                gpio_DC=config.LCD_DC,
                gpio_RST=config.LCD_RST,
                bus_speed_hz=config.LCD_SPI_HZ,
            )
            kwargs = dict(
                width=320,             # native panel geometry; rotate sets
                height=240,            # the orientation we draw in
                rotate=config.LCD_ROTATE,
            )
            use_bl = config.LCD_BL >= 0
            if use_bl:
                kwargs.update(gpio_LIGHT=config.LCD_BL, active_low=False)
            try:
                self._device = ili9341(serial, **kwargs)
            except Exception as exc:
                # A backlight pin that cannot be claimed is not a reason to
                # give up on the panel: the picture does not go through it.
                # Retry without it, and say so, rather than reporting a dark
                # screen when only the light was unavailable.
                if not use_bl:
                    raise
                print(f"[LCDDriver] backlight pin GPIO{config.LCD_BL} "
                      f"unavailable ({type(exc).__name__}: {exc}); "
                      f"continuing without backlight control")
                kwargs.pop("gpio_LIGHT", None)
                kwargs.pop("active_low", None)
                use_bl = False
                self._device = ili9341(serial, **kwargs)
            # luma registers its own cleanup() with atexit, and that cleanup
            # blanks the panel and drops the backlight. Without persist, every
            # short-lived run -- the self-test, this module's demo, any script
            # that draws and exits -- cleared the screen on the way out, so a
            # panel that was working looked dead. The handheld also wants the
            # last verdict to stay readable after the process stops.
            self._device.persist = True
            if use_bl:
                self._device.backlight(True)
        except Exception as exc:
            print(f"[LCDDriver] hardware init failed, using mock: "
                  f"{type(exc).__name__}: {exc}")
            print("[LCDDriver] check: SPI enabled (/dev/spidev0.0 exists), "
                  "DC=GPIO25, RST=GPIO24, BL=GPIO18, VCC on 3.3 V -- "
                  "then run: python scripts/lcd_bringup.py")
            self.mock = True
            self._device = None

    # -- drawing -------------------------------------------------------------

    def _frame(self, title, accent=BRAND, sim=False):
        """A blank frame with the header bar; returns (image, draw)."""
        img = Image.new("RGB", (self.width, self.height), BG)
        d = ImageDraw.Draw(img)
        d.rectangle((0, 0, self.width, 34), fill=accent)
        d.text((10, 8), title, font=_font(17), fill=(10, 14, 12))
        if self.battery_v is not None:
            low = self.battery_v < config.BATTERY_LOW_V
            d.text((self.width - 10, 9), f"{self.battery_v:.2f} V",
                   font=_font(14), fill=BAD if low else (10, 14, 12),
                   anchor="ra")
        if sim:
            d.rectangle((0, self.height - 30, self.width, self.height), fill=WARN)
            d.text((self.width // 2, self.height - 15), "SIMULATED - not a reading",
                   font=_font(13), fill=(20, 16, 0), anchor="mm")
        return img, d

    def set_keys(self, left, middle, right):
        """Labels drawn under the three buttons (CMD:SHOW:KEYS); sent only on change."""
        keys = (left, middle, right)
        if keys == getattr(self, "_keys", None):
            return
        self._keys = keys
        self._send("KEYS", list(keys))

    def _send(self, screen, fields=()):
        """esp32 target: send one screen over UART. Never raises."""
        if self.target != "esp32" or self.uart is None:
            return
        try:
            self.uart.show(screen, fields)
        except Exception as exc:
            print(f"[LCDDriver] could not send {screen} screen: "
                  f"{type(exc).__name__}: {exc}")

    @staticmethod
    def _tone(accent):
        return {BRAND: "G", WARN: "Y", BAD: "R"}.get(accent, "N")

    def _show(self, img, summary):
        self.last_image = img
        if self.target == "esp32" and not self.mock:
            # The ESP32 drew it; keep the preview for debugging, quietly.
            try:
                os.makedirs(os.path.dirname(config.LCD_PREVIEW_PATH) or ".", exist_ok=True)
                img.save(config.LCD_PREVIEW_PATH)
            except Exception:
                pass
            return
        if self.mock or self._device is None:
            path = config.LCD_PREVIEW_PATH
            try:
                os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
                img.save(path)
            except Exception:
                pass
            print(f"[LCDDriver:mock] {summary}")
            return
        self._device.display(img)

    # -- public API ----------------------------------------------------------

    def clear(self):
        """Blank the screen."""
        img = Image.new("RGB", (self.width, self.height), (0, 0, 0))
        self._send("HOME")
        self._show(img, "clear")

    @staticmethod
    def encode_preview(frame, size=None, max_bytes=None, bgr=False, caption=""):
        """A camera frame as a baseline JPEG the ESP32 can decode.

        ``frame`` is an HxWx3 uint8 R, G, B array (the capture classes
        already reorder Picamera2's B, G, R); ``bgr=True`` for a raw one. The frame is scaled to
        cover ``size`` and centre-cropped, so nothing is squashed. Quality is
        stepped down until the JPEG fits ``max_bytes``. Returns bytes, or
        None if it never fits.
        """
        import io
        size = size or config.PREVIEW_SIZE
        max_bytes = max_bytes or config.PREVIEW_MAX_BYTES
        arr = frame[..., ::-1] if bgr else frame
        img = Image.fromarray(arr[..., :3].copy())
        w, h = size
        scale = max(w / img.width, h / img.height)
        img = img.resize((max(w, round(img.width * scale)),
                          max(h, round(img.height * scale))), Image.BILINEAR)
        left, top = (img.width - w) // 2, (img.height - h) // 2
        img = img.crop((left, top, left + w, top + h))
        if caption:
            # After the crop: written on the full frame, the centre-crop cut
            # off the top of the letters.
            img = Image.fromarray(LCDDriver._overlay_caption(img, caption))
        for quality in (70, 55, 40, 25):
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=quality, progressive=False)
            if buf.tell() <= max_bytes:
                return buf.getvalue()
        return None

    @staticmethod
    def _overlay_caption(frame, caption):
        """Write the caption onto the frame (top-left): the strip under the
        frame now carries the button labels."""
        img = Image.fromarray(np.ascontiguousarray(frame)) if not isinstance(frame, Image.Image)             else frame.copy()
        d = ImageDraw.Draw(img)
        size = max(14, img.height // 18)
        font = _font(size)
        x0, y0, x1, y1 = d.textbbox((0, 0), caption, font=font)
        d.rectangle((0, 0, x1 - x0 + 12, y1 - y0 + 10), fill=(0, 0, 0))
        d.text((6, 4 - y0), caption, font=font, fill=(255, 255, 255))
        return np.asarray(img)

    def show_image(self, frame, caption="", bgr=False):
        """Show a camera frame. esp32 target only; returns True when drawn."""
        if self.target != "esp32" or self.uart is None or self.mock:
            return False
        jpeg = self.encode_preview(frame, bgr=bgr, caption=caption)
        if jpeg is None:
            return False
        try:
            return self.uart.show_image(jpeg, caption)
        except Exception as exc:
            print(f"[LCDDriver] could not send camera frame: "
                  f"{type(exc).__name__}: {exc}")
            return False

    def show_status(self, status):
        """Show a status dict, one ``key: value`` per line."""
        if not isinstance(status, dict):
            status = {"status": status}
        img, d = self._frame("RICE SCANNER")
        y = 50
        for k, v in status.items():
            d.text((12, y), str(k).upper(), font=_font(12), fill=MUTED)
            d.text((12, y + 15), str(v), font=_font(20), fill=INK)
            y += 50
            if y > self.height - 60:
                break
        self._send("STATUS", ["RICE SCANNER"] +
                   [f"{k}={v}" for k, v in status.items()])
        self._show(img, "status " + ", ".join(f"{k}={v}" for k, v in status.items()))

    def show_result(self, diagnosis, confidence, mock=False, details=None):
        """Show a diagnosis, its confidence bar and optional detail lines.

        ``mock=True`` marks the screen as simulated: an operator must never see
        a confident-looking diagnosis from mock subsystems without knowing it.
        """
        label, accent = DISPLAY_LABELS.get(diagnosis, (str(diagnosis), MUTED))
        img, d = self._frame("SCAN RESULT", accent=accent, sim=mock)
        big = _font(28)
        y = 52
        for line in _wrap(d, label, big, self.width - 24)[:3]:
            d.text((12, y), line, font=big, fill=INK)
            y += 34
        y += 8
        conf = max(0.0, min(1.0, float(confidence)))
        d.text((12, y), "CONFIDENCE", font=_font(12), fill=MUTED)
        d.text((self.width - 12, y), f"{conf:.0%}", font=_font(14), fill=INK,
               anchor="ra")
        y += 20
        d.rounded_rectangle((12, y, self.width - 12, y + 14), 7, fill=(40, 52, 48))
        d.rounded_rectangle((12, y, 12 + int((self.width - 24) * conf), y + 14),
                            7, fill=accent)
        y += 30
        for k, v in (details or {}).items():
            if y > self.height - 56:
                break
            d.text((12, y), str(k), font=_font(13), fill=MUTED)
            d.text((self.width - 12, y), str(v), font=_font(13), fill=INK,
                   anchor="ra")
            y += 22
        self._send("RESULT", [label, round(conf * 100), self._tone(accent),
                              int(bool(mock))] +
                   [f"{k}={v}" for k, v in (details or {}).items()])
        self._show(img, f"result {diagnosis} {conf:.1%}" + (" [SIM]" if mock else ""))

    def show_warning(self, title, message):
        """A full-screen warning (low battery, biosensor fault...)."""
        img, d = self._frame(title, accent=WARN)
        y = 56
        for line in _wrap(d, message, _font(18), self.width - 24)[:8]:
            d.text((12, y), line, font=_font(18), fill=INK)
            y += 26
        self._send("WARNING", [title, message])
        self._show(img, f"warning {title}: {message}")

    def show_advice(self, advice, mock=False):
        """The "What to do" page: the predefined actions for the last result.

        ``advice`` comes from ai.advisory.Advisory.lookup(). Unreviewed
        (draft) advice says so in the footer; so does a simulated result.
        """
        if not advice:
            return self.show_warning("WHAT TO DO", "No recommendation is defined for this result.")
        accent = WARN if advice.get("uncertain") else BRAND
        img, d = self._frame("WHAT TO DO", accent=accent, sim=mock)
        y = 44
        for line in _wrap(d, advice["title"], _font(19), self.width - 24)[:2]:
            d.text((12, y), line, font=_font(19), fill=INK)
            y += 24
        y += 4
        body = _font(14)
        bottom = self.height - (58 if mock else 28)
        for i, action in enumerate(advice["actions"], 1):
            lines = _wrap(d, action, body, self.width - 40)
            if y + 18 * len(lines) > bottom:
                break
            d.ellipse((12, y + 1, 28, y + 17), fill=accent)
            d.text((20, y + 9), str(i), font=_font(11), fill=(10, 14, 12), anchor="mm")
            for line in lines:
                d.text((34, y), line, font=body, fill=INK)
                y += 18
            y += 6
        if not advice.get("reviewed"):
            d.text((self.width // 2, bottom + 12), "Draft advice - not yet reviewed",
                   font=_font(11), fill=MUTED, anchor="mm")
        self._send("ADVICE", [advice["title"], self._tone(accent),
                              int(bool(advice.get("reviewed"))), int(bool(mock))] +
                   list(advice["actions"]))
        self._show(img, f"advice {advice['title']}: " + "; ".join(advice["actions"]))


if __name__ == "__main__":
    lcd = LCDDriver()
    print(f"[LCDDriver] mock={lcd.mock}")
    lcd.init()
    lcd.battery_v = 3.86
    lcd.show_status({"state": "ready", "battery": "3.86 V", "uart": "OK"})
    lcd.show_result("bacterial_leaf_blight", 0.873,
                    details={"NDVI": "0.41", "H2O2 peak": "2.31 uA"})
    print("preview:", config.LCD_PREVIEW_PATH)
