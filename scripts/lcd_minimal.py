#!/usr/bin/env python3
"""lcd_minimal.py — the least a panel can be asked to do and still show it.

Filling a frame proves too much at once. It needs the reset to land, the init
sequence to be accepted, the column and page windows to be set, and 153,600
bytes of pixel data to arrive intact. Any one of those failing looks like a
white screen, so a white screen says nothing about which.

This asks for far less. After a reset, two command bytes -- SLPOUT then
DISPON -- take the controller out of sleep and switch the panel on. An
ILI9341 that has merely been powered is in sleep with its output off, and the
backlight shining through an undriven LCD is what the eye reads as white.
The moment DISPON lands, the panel starts driving pixels from a RAM nobody
has written yet, and the screen turns dark or speckled.

So: white -> dark is proof that a command byte reached the controller. It
needs CS to be asserted, DC to be low, and one byte to clock out on MOSI. It
does not need the init parameters, the pixel path, or anything else to be
right. Nothing smaller is visible.

If this produces no change on either chip select, no command is arriving at
all, and the fault is in CS, SCK, MOSI or DC -- not in configuration.
"""

import sys
import time

import spidev
import RPi.GPIO as GPIO  # noqa: N814

DC, RST = 25, 24
SWRESET, SLPOUT, DISPOFF, DISPON = 0x01, 0x11, 0x28, 0x29
INVOFF, INVON = 0x20, 0x21


def say(t):
    print(t, flush=True)


def cmd(spi, c):
    GPIO.output(DC, GPIO.LOW)
    spi.writebytes([c])


def test(device, label):
    say("")
    say("=" * 60)
    say(f"{label}  —  WATCH THE SCREEN")
    say("=" * 60)
    try:
        spi = spidev.SpiDev()
        spi.open(0, device)
        spi.mode = 0
        spi.max_speed_hz = 1000000
    except Exception as exc:
        say(f"   cannot open /dev/spidev0.{device}: {exc}")
        return
    try:
        GPIO.output(RST, GPIO.HIGH); time.sleep(0.01)
        GPIO.output(RST, GPIO.LOW);  time.sleep(0.02)
        GPIO.output(RST, GPIO.HIGH); time.sleep(0.15)
        cmd(spi, SWRESET); time.sleep(0.15)
        cmd(spi, SLPOUT);  time.sleep(0.15)

        for i in range(3):
            cmd(spi, DISPON)
            say(f"   display ON   ({i+1}/3)  <- screen should go DARK or speckled")
            time.sleep(2.0)
            cmd(spi, DISPOFF)
            say(f"   display OFF  ({i+1}/3)  <- screen should go back to plain WHITE")
            time.sleep(2.0)

        # Inversion is a second, independent visible effect: it needs the same
        # one byte to arrive but changes the picture a different way, so it
        # catches a panel that ignores DISPON for its own reasons.
        cmd(spi, DISPON); time.sleep(0.3)
        for i in range(2):
            cmd(spi, INVON)
            say(f"   inverted     ({i+1}/2)  <- any change at all counts")
            time.sleep(2.0)
            cmd(spi, INVOFF)
            say(f"   normal       ({i+1}/2)")
            time.sleep(2.0)
    except Exception as exc:
        say(f"   failed: {type(exc).__name__}: {exc}")
    finally:
        spi.close()


def main():
    GPIO.setwarnings(False)
    GPIO.setmode(GPIO.BCM)
    GPIO.setup(DC, GPIO.OUT, initial=GPIO.HIGH)
    GPIO.setup(RST, GPIO.OUT, initial=GPIO.HIGH)
    try:
        test(0, "CE0 — header pin 24, the designed wiring")
        test(1, "CE1 — header pin 26, its neighbour")
        say("")
        say("=" * 60)
        say("Did the screen change at ANY point? Which one?")
        say("=" * 60)
    finally:
        GPIO.cleanup([DC, RST])
    return 0


if __name__ == "__main__":
    sys.exit(main())
