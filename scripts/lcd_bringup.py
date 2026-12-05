#!/usr/bin/env python3
"""lcd_bringup.py — stage-by-stage bring-up for the 2.4" ILI9341 panel.

``python -m pi5.display.lcd_driver`` answers one question: does the whole
display stack work? When it does not, it cannot say which of the eight wires
is wrong, because the panel is driven write-only — nothing reads back, so a
wrong DC line and a wrong CS line and a dead backlight all look identical
from software.

This script splits the stack into stages that fail in different ways, so the
first stage that misbehaves names the suspect wire:

    0  environment   SPI enabled, luma importable, the right GPIO shim
    1  backlight     GPIO18 only -- no SPI involved at all
    2  init          reset pulse + ILI9341 init sequence
    3  colour fills  solid screens: proves MOSI, SCK, CS and DC together
    4  geometry      corner markers: proves rotation and offsets
    5  app screen    the real status screen the scanner draws

Run it on the Pi, with the panel wired:

    python scripts/lcd_bringup.py              # staged, asks what you saw
    python scripts/lcd_bringup.py --yes        # no questions, run everything
    python scripts/lcd_bringup.py --stage 3    # jump straight to one stage
    python scripts/lcd_bringup.py --hz 16000000    # slower SPI for long wires
    python scripts/lcd_bringup.py --bgr        # if red and blue are swapped

Wiring it checks (pi5/config.py, BCM numbering):

    VCC -> 3.3 V (pin 1)        GND -> GND (pin 6)
    SDI -> GPIO10 MOSI (19)     SCK -> GPIO11 SCLK (23)
    CS  -> GPIO8  CE0  (24)     DC  -> GPIO25 (22)
    RST -> GPIO24      (18)     LED -> backlight, gate on GPIO18 (12)
"""

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pi5 import config  # noqa: E402

PASS = "\033[92mPASS\033[0m"
FAIL = "\033[91mFAIL\033[0m"
SKIP = "\033[93mSKIP\033[0m"
BOLD = "\033[1m"
OFF = "\033[0m"


def head(n, title):
    print(f"\n{BOLD}--- stage {n}: {title} ---{OFF}")


def report(status, name, detail=""):
    print(f"[{status}] {name}" + (f" — {detail}" if detail else ""))


def ask(question, assume_yes):
    """Ask the operator what the panel did. Returns True/False."""
    if assume_yes:
        print(f"    (--yes) assuming: {question}")
        return True
    if not sys.stdin.isatty():
        print(f"    (not a terminal) assuming: {question}")
        return True
    try:
        answer = input(f"    {question} [y/N] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    return answer.startswith("y")


def suspects(*lines):
    """Print the wires to check, in the order worth checking them."""
    print("    likely cause, in order:")
    for line in lines:
        print(f"      - {line}")


# ---------------------------------------------------------------------------
# stage 0 — environment
# ---------------------------------------------------------------------------

def stage_env():
    """Everything that can be wrong before a single wire is involved."""
    head(0, "environment")
    ok = True

    dev = f"/dev/spidev{config.LCD_SPI_PORT}.{config.LCD_SPI_DEVICE}"
    if os.path.exists(dev):
        report(PASS, f"SPI device {dev}")
    else:
        report(FAIL, f"SPI device {dev} missing")
        suspects("SPI is not enabled: sudo raspi-config nonint do_spi 0",
                 "then reboot -- the device node only appears after a reboot")
        ok = False

    try:
        import luma.lcd  # noqa: F401
        from luma.core.interface.serial import spi  # noqa: F401
        from luma.lcd.device import ili9341  # noqa: F401
        report(PASS, "luma.lcd importable")
    except Exception as exc:
        report(FAIL, "luma.lcd import", str(exc))
        suspects("pip install luma.lcd")
        ok = False

    # On a Pi 5 the GPIO lines hang off the RP1 south-bridge. RPi.GPIO talks to
    # a register map that no longer exists; rpi-lgpio provides the same import
    # on top of lgpio. Importing RPi.GPIO therefore proves little by itself --
    # what matters is which package is behind the name.
    try:
        import RPi.GPIO as GPIO  # noqa: N814
        shim = getattr(GPIO, "RPI_INFO", None)
        is_shim = "lgpio" in sys.modules or hasattr(GPIO, "LGPIO_VERSION")
        detail = "rpi-lgpio shim" if is_shim else "unknown provider"
        report(PASS, "RPi.GPIO importable", detail)
        if not is_shim and shim is not None:
            print("    if this is the original RPi.GPIO it will fail on a Pi 5:")
            print("      pip uninstall RPi.GPIO && pip install rpi-lgpio")
    except Exception as exc:
        report(SKIP, "RPi.GPIO import", str(exc))
        print("    luma needs a GPIO backend: pip install rpi-lgpio")

    return ok


# ---------------------------------------------------------------------------
# stage 1 — backlight only
# ---------------------------------------------------------------------------

class _Pin:
    """Smallest possible digital output, over whichever backend is present."""

    def __init__(self, number):
        self.number = number
        self._kind = None
        self._obj = None
        try:
            from gpiozero import DigitalOutputDevice
            self._obj = DigitalOutputDevice(number, initial_value=False)
            self._kind = "gpiozero"
            return
        except Exception:
            pass
        try:
            import RPi.GPIO as GPIO  # noqa: N814
            GPIO.setmode(GPIO.BCM)
            GPIO.setwarnings(False)
            GPIO.setup(number, GPIO.OUT, initial=GPIO.LOW)
            self._obj = GPIO
            self._kind = "RPi.GPIO"
        except Exception as exc:
            raise RuntimeError(f"no GPIO backend available: {exc}")

    @property
    def backend(self):
        return self._kind

    def set(self, high):
        if self._kind == "gpiozero":
            self._obj.value = 1 if high else 0
        else:
            self._obj.output(self.number, bool(high))

    def close(self):
        try:
            if self._kind == "gpiozero":
                self._obj.close()
            else:
                self._obj.cleanup(self.number)
        except Exception:
            pass


def stage_backlight(assume_yes):
    """Toggle GPIO18 with no SPI in the picture.

    This is the only stage that can run with just two wires connected, and it
    is the fastest way to separate "the panel is dark" from "the panel shows
    nothing" -- two faults that look the same and share no cause.
    """
    if config.LCD_BL < 0:
        head(1, "backlight — no GPIO control (LCD_BL=-1)")
        report(SKIP, "backlight",
               "LED pin is wired straight to 3.3 V, so it is always on "
               "and there is nothing to toggle")
        return None
    head(1, f"backlight — GPIO{config.LCD_BL} only, no SPI")
    try:
        pin = _Pin(config.LCD_BL)
    except RuntimeError as exc:
        report(SKIP, "backlight", str(exc))
        return None

    print(f"    backend: {pin.backend}")
    print("    blinking the backlight 4 times, about 1 s apart...")
    try:
        for _ in range(4):
            pin.set(True)
            time.sleep(0.5)
            pin.set(False)
            time.sleep(0.5)
        pin.set(True)          # leave it lit for the stages that follow
        print("    backlight left ON")
    finally:
        # Deliberately not closed: gpiozero drives the pin low on close, which
        # would switch the backlight off again the moment this stage ends.
        pass

    seen = ask("did the panel's backlight blink?", assume_yes)
    if seen:
        report(PASS, "backlight")
        return True

    report(FAIL, "backlight")
    suspects(
        "LED pin not connected, or connected straight to a GPIO "
        "(it needs 30-60 mA; a GPIO sources about 16 mA)",
        f"the switch on GPIO{config.LCD_BL} is wired for the opposite sense",
        "VCC or GND missing -- check VCC is on pin 1 and GND on pin 6",
        "if the LED pin is tied straight to 3.3 V (option A), the backlight "
        "is always on and never blinks: that is expected, answer y",
    )
    return False


# ---------------------------------------------------------------------------
# stages 2-5 — the panel itself
# ---------------------------------------------------------------------------

def open_panel(hz, bgr):
    """Build the luma device exactly as pi5/display/lcd_driver.py does."""
    from luma.core.interface.serial import spi
    from luma.lcd.device import ili9341

    serial = spi(
        port=config.LCD_SPI_PORT,
        device=config.LCD_SPI_DEVICE,
        gpio_DC=config.LCD_DC,
        gpio_RST=config.LCD_RST,
        bus_speed_hz=hz,
    )
    kwargs = dict(
        width=320, height=240,
        rotate=config.LCD_ROTATE,
    )
    if config.LCD_BL >= 0:
        kwargs.update(gpio_LIGHT=config.LCD_BL, active_low=False)
    if bgr:
        kwargs["bgr"] = True
    try:
        device = ili9341(serial, **kwargs)
    except TypeError as exc:
        if bgr and "bgr" in str(exc):
            print("    this luma build does not accept bgr=True; "
                  "retrying without it")
            kwargs.pop("bgr")
            device = ili9341(serial, **kwargs)
        else:
            raise

    # luma registers cleanup() with atexit, and cleanup() blanks and hides the
    # panel unless persist is set. Without this the screen goes dark the
    # instant the script ends -- which looks exactly like a panel that never
    # worked, and has sent more than one person back to re-check wiring that
    # was already correct.
    device.persist = True
    return device


def stage_init(hz, bgr):
    head(2, "panel init — reset pulse and ILI9341 init sequence")
    try:
        device = open_panel(hz, bgr)
    except Exception as exc:
        report(FAIL, "panel init", f"{type(exc).__name__}: {exc}")
        if isinstance(exc, ImportError):
            # Not a wiring fault at all. Listing wires here -- which it used to
            # do for every failure -- sends someone to the bench over a package
            # that was never installed. Reachable when --stage skips stage 0.
            suspects(
                "the display stack is not installed: "
                "pip install -r requirements.txt",
                "the venv cannot see it -- activate it first: "
                "source venv/bin/activate",
                "run stage 0 for the full environment check: "
                "python scripts/lcd_bringup.py --stage 0",
            )
        else:
            suspects(
                "RESET not on GPIO%d (pin 18)" % config.LCD_RST,
                "DC not on GPIO%d (pin 22)" % config.LCD_DC,
                "SPI busy or claimed by another process",
                "a GPIO backend that cannot drive pins on this board",
            )
        return None
    if config.LCD_BL >= 0:
        # Not called with LCD_BL=-1: luma raises when asked to switch a light
        # it was never given a pin for.
        device.backlight(True)
    report(PASS, "panel init",
           f"{device.width}x{device.height}, rotate={config.LCD_ROTATE}, "
           f"{hz/1e6:.0f} MHz")
    return device


def _fill(device, rgb):
    from PIL import Image
    device.display(Image.new("RGB", (device.width, device.height), rgb))


def stage_colours(device, assume_yes, hz):
    """Solid fills. The first stage where pixel data has to arrive intact."""
    head(3, "colour fills — MOSI, SCK, CS and DC together")
    order = [("red", (255, 0, 0)), ("green", (0, 255, 0)), ("blue", (0, 0, 255)),
             ("white", (255, 255, 255)), ("black", (0, 0, 0))]
    for name, rgb in order:
        print(f"    {name}")
        _fill(device, rgb)
        time.sleep(1.2)
    _fill(device, (20, 20, 20))

    if ask("did you see red, then green, then blue, then white, then black?",
           assume_yes):
        report(PASS, "colour fills")
        return True

    report(FAIL, "colour fills")
    suspects(
        "white screen only: no pixel data arriving -- check SDI(MOSI) on "
        "pin 19 and SCK on pin 23",
        "garbage or tearing: 32 MHz is too fast for these wires -- rerun "
        f"with --hz 16000000 (now {hz/1e6:.0f} MHz), and shorten them",
        "nothing changes at all: CS on pin 24, or DC on pin 22",
        "red and blue swapped: rerun with --bgr",
        "dim but correct: a regulator board fed 3.3 V -- see the wiring page",
    )
    return False


def stage_geometry(device, assume_yes):
    """Corner markers and a baseline, so rotation and offsets are visible."""
    head(4, "geometry — rotation and offsets")
    from PIL import Image, ImageDraw

    w, h = device.width, device.height
    img = Image.new("RGB", (w, h), (10, 14, 12))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w - 1, h - 1], outline=(90, 200, 120))
    d.rectangle([0, 0, 29, 29], fill=(230, 60, 50))          # top-left marker
    d.rectangle([w - 30, h - 30, w - 1, h - 1], fill=(60, 120, 240))
    d.text((38, 8), "TOP LEFT", fill=(235, 240, 236))
    d.text((8, h // 2), f"{w} x {h}  rotate={config.LCD_ROTATE}",
           fill=(235, 240, 236))
    device.display(img)

    print(f"    expect: red square top-left, blue square bottom-right, "
          f"a full border, {w}x{h}")
    if ask("is the red square at the TOP-LEFT and the whole border visible?",
           assume_yes):
        report(PASS, "geometry")
        return True

    report(FAIL, "geometry")
    suspects(
        "red square in another corner: set LCD_ROTATE (0 and 2 are landscape, "
        "1 and 3 portrait) -- try LCD_ROTATE=3",
        "border cut off on one edge: the panel needs an offset; some 2.4\" "
        "modules are 240x320 with no offset, others need h_offset/v_offset",
        "image mirrored: the panel is mounted the other way up, LCD_ROTATE "
        "again",
    )
    return False


def stage_app(assume_yes):
    """The real driver, drawing the screens the scanner actually uses."""
    head(5, "app screen — the scanner's own status screen")
    try:
        from pi5.display import LCDDriver
    except Exception as exc:
        report(FAIL, "driver import", str(exc))
        return False

    lcd = LCDDriver()
    lcd.init()
    if lcd.mock:
        report(FAIL, "LCDDriver", "fell back to mock mode")
        print("    the line above starting [LCDDriver] names the real fault")
        return False

    lcd.battery_v = 3.86
    lcd.show_status({"state": "bring-up", "battery": "3.86 V", "uart": "n/a"})
    time.sleep(2.0)
    lcd.show_result("bacterial_leaf_blight", 0.873,
                    details={"NDVI": "0.41", "H2O2 peak": "2.31 uA"})

    if ask("did the status screen and then a diagnosis screen appear?",
           assume_yes):
        report(PASS, "app screen")
        return True
    report(FAIL, "app screen", "panel works but the driver's screens do not")
    suspects("a drawing bug rather than wiring -- compare "
             f"{config.LCD_PREVIEW_PATH} with what the panel showed")
    return False


# ---------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--yes", action="store_true",
                    help="do not ask what you saw; assume every stage passed")
    ap.add_argument("--stage", type=int, default=0, metavar="N",
                    help="start at stage N (0-5)")
    ap.add_argument("--hz", type=int, default=config.LCD_SPI_HZ,
                    help=f"SPI clock (default {config.LCD_SPI_HZ})")
    ap.add_argument("--bgr", action="store_true",
                    help="panel wants BGR order (red and blue swapped)")
    args = ap.parse_args()

    led = "hardwired to 3.3 V" if config.LCD_BL < 0 else f"GPIO{config.LCD_BL}"
    print(f"{BOLD}=== ILI9341 bring-up ==={OFF}")
    print(f"    SPI{config.LCD_SPI_PORT}.{config.LCD_SPI_DEVICE} @ "
          f"{args.hz/1e6:.0f} MHz · DC GPIO{config.LCD_DC} · "
          f"RST GPIO{config.LCD_RST} · LED {led} · "
          f"rotate={config.LCD_ROTATE}")

    results = {}

    if args.stage <= 0:
        results["environment"] = stage_env()
        if results["environment"] is False:
            print("\nStop here. Fix the environment before touching a wire: "
                  "nothing below can pass while SPI or luma is missing.")
            return 1

    if args.stage <= 1:
        results["backlight"] = stage_backlight(args.yes)

    device = None
    if args.stage <= 4:
        device = stage_init(args.hz, args.bgr)
        results["init"] = device is not None
        if device is None:
            print("\nStop here. Stages 3 and 4 need an initialised panel.")
            _summary(results)
            return 1

    if device is not None and args.stage <= 3:
        results["colours"] = stage_colours(device, args.yes, args.hz)
    if device is not None and args.stage <= 4:
        results["geometry"] = stage_geometry(device, args.yes)

    # Hand the panel over to the real driver, which opens its own device.
    if device is not None:
        try:
            device.cleanup()
        except Exception:
            pass
    results["app screen"] = stage_app(args.yes)

    return _summary(results)


def _summary(results):
    print(f"\n{BOLD}=== summary ==={OFF}")
    failed = []
    for name, value in results.items():
        if value is None:
            report(SKIP, name)
        elif value:
            report(PASS, name)
        else:
            report(FAIL, name)
            failed.append(name)
    if not failed:
        print("\nThe display is wired correctly and the driver can use it.")
        return 0
    print(f"\nFirst failure: {BOLD}{failed[0]}{OFF}. Fix that one and rerun — "
          "later stages depend on it, so their results may be noise.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
