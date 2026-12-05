#!/usr/bin/env python3
"""test_hardware.py — hardware self-test for the Rice Disease Handheld Scanner.

Checks each subsystem and prints PASS / FAIL / SKIP. Designed to run on the
Pi 5 but degrade gracefully (SKIP) when hardware or drivers are absent, so it
can also be run on a dev machine.

    python scripts/test_hardware.py
"""
import sys
import time

PASS = "\033[92mPASS\033[0m"
FAIL = "\033[91mFAIL\033[0m"
SKIP = "\033[93mSKIP\033[0m"

UART_PORT = "/dev/ttyAMA0"


def report(name, status, detail=""):
    print(f"[{status}] {name}" + (f" — {detail}" if detail else ""))


def check_cameras():
    """RGB (CSI0) + NoIR (CSI1) via Picamera2."""
    try:
        from picamera2 import Picamera2  # type: ignore
    except ImportError:
        report("Cameras (Picamera2)", SKIP, "picamera2 not installed")
        return
    try:
        infos = Picamera2.global_camera_info()
        if len(infos) >= 2:
            report("Cameras (Picamera2)", PASS, f"{len(infos)} cameras detected")
        elif len(infos) == 1:
            report("Cameras (Picamera2)", FAIL, "only 1 camera (need RGB + NoIR)")
        else:
            report("Cameras (Picamera2)", FAIL, "no cameras detected")
    except Exception as exc:  # noqa: BLE001
        report("Cameras (Picamera2)", FAIL, str(exc))


def check_uart():
    """UART bridge to ESP32 on /dev/ttyAMA0 @ 115200."""
    try:
        import serial  # type: ignore
    except ImportError:
        report("UART", SKIP, "pyserial not installed")
        return
    try:
        ser = serial.Serial(UART_PORT, 115200, timeout=1)
        ser.write(b"CMD:STATUS\n")
        line = ser.readline().decode(errors="replace").strip()
        ser.close()
        if line.startswith("DATA:STATUS"):
            report("UART", PASS, f"reply: {line}")
        else:
            report("UART", FAIL, f"unexpected/no reply: {line!r}")
    except Exception as exc:  # noqa: BLE001
        report("UART", SKIP, f"{UART_PORT} unavailable: {exc}")


def check_i2c_adc():
    """ADS1115 (0x49) and MCP4725 (0x60) presence on the I2C bus."""
    try:
        from smbus2 import SMBus  # type: ignore
    except ImportError:
        report("I2C / ADC", SKIP, "smbus2 not installed")
        return
    try:
        found = []
        with SMBus(1) as bus:
            for addr in (0x49, 0x60):
                try:
                    bus.write_quick(addr)
                    found.append(addr)
                except OSError:
                    pass
        shown = [hex(a) for a in found]
        # Both devices are required. The ADC alone cannot run a sweep -- with
        # no DAC there is no potential to apply -- so reporting PASS on 0x49
        # alone would call a scanner healthy that can only ever return zeros.
        missing = [hex(a) for a in (0x49, 0x60) if a not in found]
        if not missing:
            report("I2C / ADC (ADS1115 0x49, MCP4725 0x60)", PASS,
                   f"found {shown}")
        elif found:
            report("I2C / ADC", FAIL,
                   f"found {shown}, missing {missing} — "
                   + _addr_hint(missing))
        else:
            report("I2C / ADC", FAIL,
                   "neither device answered — check SDA GPIO21, SCL GPIO22, "
                   "3.3 V and the pull-ups")
    except Exception as exc:  # noqa: BLE001
        report("I2C / ADC", SKIP, str(exc))


def _addr_hint(missing):
    """Name the usual reason a specific address is absent."""
    hints = {
        "0x49": "ADS1115 ADDR must go to 3.3 V for 0x49 (at GND it is 0x48)",
        "0x60": "MCP4725 A0 to GND gives 0x60; Adafruit boards are often 0x62",
    }
    return "; ".join(hints.get(a, a) for a in missing)


def check_tft():
    """2.4" ILI9341 TFT on SPI0: the SPI device exists and a test screen draws."""
    import os
    if not os.path.exists("/dev/spidev0.0"):
        report("TFT (SPI0)", SKIP,
               "/dev/spidev0.0 missing -- enable SPI: sudo raspi-config nonint do_spi 0")
        return
    try:
        from pi5.display import LCDDriver
    except Exception as exc:  # noqa: BLE001
        report("TFT (SPI0)", SKIP, f"driver import failed: {exc}")
        return
    lcd = LCDDriver()
    lcd.init()
    if lcd.mock:
        report("TFT (SPI0)", FAIL, "luma.lcd / lgpio missing or panel init failed")
        return
    lcd.show_status({"self-test": "TFT OK", "SPI": "CE0, 32 MHz"})
    report("TFT (SPI0)", PASS, "test screen drawn -- check the panel shows it")
    # Nothing reads back from this panel, so "drawn" is as far as software can
    # go. If the glass stays dark, scripts/lcd_bringup.py splits the stack
    # into stages that fail differently and names the suspect wire.
    print("    panel still blank? run: python scripts/lcd_bringup.py")


def check_led():
    """LED driven by ESP32 via UART command CMD:LED:ON/OFF.

    The ESP32 answers each LED command with DATA:STATUS:OK. Writing the bytes
    and reporting PASS proved only that the Pi's own serial port opened --
    with the ESP32 unpowered, the cable out, or TX and RX swapped, it passed
    just the same.
    """
    try:
        import serial  # type: ignore
    except ImportError:
        report("LED (via UART)", SKIP, "pyserial not installed")
        return
    try:
        ser = serial.Serial(UART_PORT, 115200, timeout=2)
        ser.reset_input_buffer()
        ser.write(b"CMD:LED:ON\n")
        reply = ser.readline().decode(errors="replace").strip()
        time.sleep(0.4)                       # long enough to see it lit
        ser.write(b"CMD:LED:OFF\n")
        ser.readline()
        ser.close()
        if reply.startswith("DATA:STATUS:OK"):
            report("LED (via UART)", PASS, "ESP32 acknowledged — LED blinked once")
        elif reply:
            report("LED (via UART)", FAIL, f"unexpected reply: {reply!r}")
        else:
            report("LED (via UART)", FAIL,
                   "no reply — ESP32 unpowered, or TX/RX swapped "
                   "(Pi GPIO14 goes to ESP32 GPIO16, GPIO15 to GPIO17)")
    except Exception as exc:  # noqa: BLE001
        report("LED (via UART)", SKIP, f"{UART_PORT} unavailable: {exc}")


def check_buttons(wait_s=6.0):
    """The three front-panel buttons, which hang off the ESP32, not the Pi.

    A press is reported as DATA:BUTTON:<1|2|3> without being asked for. This
    is the only subsystem that cannot be tested without a person, so it is
    skipped rather than failed when nobody is at the bench.
    """
    try:
        import serial  # type: ignore
    except ImportError:
        report("Buttons (via UART)", SKIP, "pyserial not installed")
        return
    if not sys.stdin.isatty():
        report("Buttons (via UART)", SKIP, "needs someone to press a button")
        return
    try:
        ser = serial.Serial(UART_PORT, 115200, timeout=0.5)
    except Exception as exc:  # noqa: BLE001
        report("Buttons (via UART)", SKIP, f"{UART_PORT} unavailable: {exc}")
        return

    print(f"    press any front-panel button within {wait_s:.0f} s...")
    seen = set()
    deadline = time.monotonic() + wait_s
    try:
        ser.reset_input_buffer()
        while time.monotonic() < deadline:
            line = ser.readline().decode(errors="replace").strip()
            if line.startswith("DATA:BUTTON:"):
                seen.add(line[len("DATA:BUTTON:"):])
                print(f"    got {line}")
    finally:
        ser.close()

    names = {"1": "Scan", "2": "Mode", "3": "Menu"}
    if seen:
        got = ", ".join(f"{n} ({names.get(n, '?')})" for n in sorted(seen))
        report("Buttons (via UART)", PASS, f"pressed: {got}")
    else:
        report("Buttons (via UART)", FAIL,
               "no DATA:BUTTON seen — GPIO32/33 need their internal pull-ups, "
               "and GPIO34 is input-only so it needs an EXTERNAL 10k to 3.3 V")


def main():
    print("=== Rice Scanner Hardware Self-Test ===")
    check_cameras()
    check_uart()
    check_i2c_adc()
    check_tft()
    check_led()
    check_buttons()
    print("=== Done ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
