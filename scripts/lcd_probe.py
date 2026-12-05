#!/usr/bin/env python3
"""lcd_probe.py — talk to the ILI9341 with nothing but spidev and two GPIO pins.

This is the test that settles a white screen. luma, pi5/config.py, rotation,
persist, the backlight pin and every other setting are out of the picture:
what is left is a hardware reset, a dozen command bytes, and a stream of
pixels. If the panel does not turn red here, no amount of driver
configuration will help, and the fault is in power or in one of five wires.

    python scripts/lcd_probe.py              # reset, read ID, fill R/G/B
    python scripts/lcd_probe.py --hz 1000000 # slower clock for long wires
    python scripts/lcd_probe.py --no-fill    # read the ID and stop

Reading the ID needs SDO/MISO on GPIO9 (pin 21), which the build leaves
unconnected. That is fine: the read is a bonus, the fill is the real test.
A successful read proves the panel is alive and talking. A failed read
proves very little -- plenty of these modules never drive SDO at all.
"""

import argparse
import sys
import time

try:
    import spidev
except ImportError:
    sys.exit("spidev is not installed:  pip install spidev")

try:
    import RPi.GPIO as GPIO  # noqa: N814  (rpi-lgpio provides this on a Pi 5)
except ImportError:
    sys.exit("RPi.GPIO is not installed:  pip install rpi-lgpio")

# Read the pins from the project config when it is importable, so this script
# cannot drift away from the driver it is meant to be compared against.
try:
    import os
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from pi5 import config
    DC, RST = config.LCD_DC, config.LCD_RST
    PORT, DEVICE = config.LCD_SPI_PORT, config.LCD_SPI_DEVICE
except Exception:
    DC, RST = 25, 24
    PORT, DEVICE = 0, 0

WIDTH, HEIGHT = 240, 320
CHUNK = 4096                      # spidev's default per-transfer ceiling

# ILI9341 commands used here.
SWRESET, SLPOUT, DISPOFF, DISPON = 0x01, 0x11, 0x28, 0x29
COLMOD, MADCTL = 0x3A, 0x36
CASET, PASET, RAMWR = 0x2A, 0x2B, 0x2C
RDDID, RDID4 = 0x04, 0xD3


class Panel:
    def __init__(self, hz):
        self.spi = spidev.SpiDev()
        self.spi.open(PORT, DEVICE)
        self.spi.mode = 0
        self.spi.max_speed_hz = hz
        GPIO.setwarnings(False)
        GPIO.setmode(GPIO.BCM)
        GPIO.setup(DC, GPIO.OUT, initial=GPIO.HIGH)
        GPIO.setup(RST, GPIO.OUT, initial=GPIO.HIGH)

    def reset(self):
        """The datasheet's hardware reset: high, low >=10 us, high, wait 120 ms."""
        GPIO.output(RST, GPIO.HIGH); time.sleep(0.010)
        GPIO.output(RST, GPIO.LOW);  time.sleep(0.020)
        GPIO.output(RST, GPIO.HIGH); time.sleep(0.150)

    def cmd(self, c, *data):
        GPIO.output(DC, GPIO.LOW)
        self.spi.writebytes([c])
        if data:
            GPIO.output(DC, GPIO.HIGH)
            self.spi.writebytes(list(data))

    def read(self, c, count):
        """Send a command, then clock out ``count`` bytes after one dummy."""
        GPIO.output(DC, GPIO.LOW)
        self.spi.writebytes([c])
        GPIO.output(DC, GPIO.HIGH)
        return self.spi.readbytes(count + 1)[1:]

    def window(self, x0, y0, x1, y1):
        self.cmd(CASET, x0 >> 8, x0 & 0xFF, x1 >> 8, x1 & 0xFF)
        self.cmd(PASET, y0 >> 8, y0 & 0xFF, y1 >> 8, y1 & 0xFF)

    def fill(self, r, g, b):
        """Paint the whole panel one RGB565 colour."""
        hi = ((r & 0xF8) | (g >> 5))
        lo = (((g << 3) & 0xE0) | (b >> 3))
        self.window(0, 0, WIDTH - 1, HEIGHT - 1)
        GPIO.output(DC, GPIO.LOW)
        self.spi.writebytes([RAMWR])
        GPIO.output(DC, GPIO.HIGH)
        # spidev's per-transfer buffer is 4096 bytes by default, so the frame
        # goes out in chunks of eight rows.
        chunk = [hi, lo] * WIDTH * 8          # 3840 bytes
        total, sent = WIDTH * HEIGHT * 2, 0
        while sent < total:
            n = min(len(chunk), total - sent)
            self.spi.writebytes(chunk if n == len(chunk) else chunk[:n])
            sent += n

    def init(self):
        self.cmd(SWRESET);                 time.sleep(0.150)
        self.cmd(DISPOFF)
        self.cmd(COLMOD, 0x55)             # 16 bit / pixel
        self.cmd(MADCTL, 0x48)             # portrait, BGR order
        self.cmd(SLPOUT);                  time.sleep(0.150)
        self.cmd(DISPON);                  time.sleep(0.050)

    def close(self):
        try:
            self.spi.close()
        finally:
            GPIO.cleanup([DC, RST])


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hz", type=int, default=8000000,
                    help="SPI clock (default 8000000; try 1000000 for long wires)")
    ap.add_argument("--no-fill", action="store_true", help="read the ID and stop")
    args = ap.parse_args()

    print(f"SPI{PORT}.{DEVICE} @ {args.hz/1e6:g} MHz · DC GPIO{DC} · RST GPIO{RST}")
    print("luma is NOT involved. Only spidev and two pins.\n")

    panel = Panel(args.hz)
    try:
        print("  hardware reset...")
        panel.reset()

        # Reads are specified at a much lower clock than writes.
        was, panel.spi.max_speed_hz = panel.spi.max_speed_hz, 1000000
        ident = panel.read(RDID4, 3)
        disp = panel.read(RDDID, 3)
        panel.spi.max_speed_hz = was
        print(f"  RDID4 (0xD3): {[hex(b) for b in ident]}")
        print(f"  RDDID (0x04): {[hex(b) for b in disp]}")
        if ident[1:] == [0x93, 0x41]:
            print("  -> ILI9341 answered with its own ID. The panel is alive "
                  "and the bus works.")
        elif all(b == 0x00 for b in ident) or all(b == 0xFF for b in ident):
            print("  -> no answer. Either SDO/MISO is not wired (expected on "
                  "this build, so ignore it) or nothing is listening.")
        else:
            print("  -> unexpected ID. Could be a clone controller, or noise.")

        if args.no_fill:
            return 0

        print("\n  init sequence...")
        panel.init()
        for name, rgb in (("RED", (255, 0, 0)), ("GREEN", (0, 255, 0)),
                          ("BLUE", (0, 0, 255))):
            print(f"  filling {name} -- watch the panel")
            panel.fill(*rgb)
            time.sleep(1.5)
        print("\nDid the panel show three solid colours?")
        print("  (If red and blue came out swapped, the panel wants the other")
        print("   colour order -- rerun lcd_bringup.py with --bgr. That is a")
        print("   setting, not a fault: the hardware is working.)")
        print("  yes -> the hardware is fine; the fault is in the driver layer.")
        print("  no  -> the fault is below the software. In order of odds:")
        print("         1. VCC. If the module has a 3-pin regulator on the back")
        print("            it needs 5 V, and browns out on 3.3 V -- white screen.")
        print("         2. RESET stuck low (measure GPIO24: must be 3.3 V here).")
        print("         3. CS not on CE0 pin 24, or DC not on pin 22.")
        print("         4. SCK/MOSI swapped (pin 23 is SCK, pin 19 is MOSI).")
    finally:
        panel.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
