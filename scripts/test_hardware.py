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
# Same speed as the scanner (pi5/config.py UART_BAUD, esp32 UART2_BAUD).
try:
    from pi5.config import UART_BAUD
except Exception:  # noqa: BLE001
    UART_BAUD = 921600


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
    """UART bridge to ESP32 on /dev/ttyAMA0 @ UART_BAUD."""
    try:
        import serial  # type: ignore
    except ImportError:
        report("UART", SKIP, "pyserial not installed")
        return
    try:
        ser = serial.Serial(UART_PORT, UART_BAUD, timeout=1)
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
    """ADS1115 (0x49) and MCP4725 (0x60) — asked of the ESP32, not the Pi.

    The analog front end hangs off the ESP32's I2C bus (ESP32 GPIO21/22), not
    the Pi's. This used to scan the Pi's own bus with SMBus(1) -- /dev/i2c-1,
    which is Pi GPIO2/3 -- where by design nothing is connected, so it failed
    on every correctly built unit and named ESP32 pin numbers as though they
    were Pi pins. It sent people to re-check a bus that is meant to be empty.

    The ESP32 latches both init results at boot and reports them in its
    CMD:STATUS reply, so that is the honest source:
        DATA:STATUS:OK                     both came up
        DATA:STATUS:DEGRADED:ADC_INIT      ADS1115 absent or at a wrong address
        DATA:STATUS:DEGRADED:DAC_INIT      MCP4725 absent or at a wrong address
        DATA:STATUS:DEGRADED:ADC_AND_DAC_INIT   the bus itself is down
    """
    try:
        import serial  # type: ignore
    except ImportError:
        report("Analog front end (ADS1115 + MCP4725)", SKIP,
               "pyserial not installed")
        return
    try:
        ser = serial.Serial(UART_PORT, UART_BAUD, timeout=2)
        ser.reset_input_buffer()
        ser.write(b"CMD:STATUS\n")
        line = ser.readline().decode(errors="replace").strip()
        ser.close()
    except Exception as exc:  # noqa: BLE001
        report("Analog front end (ADS1115 + MCP4725)", SKIP,
               f"{UART_PORT} unavailable: {exc}")
        return

    name = "Analog front end (ADS1115 0x49, MCP4725 0x60)"
    if line == "DATA:STATUS:OK":
        report(name, PASS, "ESP32 reports both initialised")
    elif line.startswith("DATA:STATUS:DEGRADED:"):
        reason = line[len("DATA:STATUS:DEGRADED:"):]
        report(name, FAIL, f"ESP32 reports {reason} — " + _afe_hint(reason))
    elif line:
        report(name, FAIL, f"unexpected reply: {line!r}")
    else:
        report(name, SKIP,
               "no reply from the ESP32 — fix the UART check first")


def _afe_hint(reason):
    """Name the usual cause of each degraded-front-end reason."""
    hints = {
        "ADC_INIT":
            "ADS1115 ADDR must go to 3.3 V for 0x49 (at GND it is 0x48)",
        "DAC_INIT":
            "MCP4725 A0 to GND gives 0x60; Adafruit boards are often 0x62",
        "ADC_AND_DAC_INIT":
            "neither answered, so suspect the bus itself: SDA on ESP32 "
            "GPIO21, SCL on GPIO22, 3.3 V, and the pull-ups",
    }
    return hints.get(reason, "see esp32/src/main.cpp afeFaultReason()")


def check_tft():
    """2.4" ILI9341 TFT: a test screen draws (on the ESP32 or on the Pi's SPI0)."""
    import os
    from pi5 import config
    if config.LCD_TARGET == "esp32":
        # The panel is on the ESP32: send a test screen over UART. The ESP32
        # verifies the panel itself at boot and prints the result on its USB
        # console ("[BOOT] TFT verified" or "[WARN] TFT did not verify").
        try:
            from pi5.comms import UARTBridge
            from pi5.display import LCDDriver
        except Exception as exc:  # noqa: BLE001
            report("TFT (ESP32)", SKIP, f"driver import failed: {exc}")
            return
        bridge = UARTBridge()
        lcd = LCDDriver(uart=bridge)
        lcd.init()
        if lcd.mock:
            report("TFT (ESP32)", SKIP, "no UART link to the ESP32")
            return
        lcd.show_status({"self-test": "TFT OK", "link": "Pi -> ESP32 UART"})
        report("TFT (ESP32)", PASS, "test screen sent -- check the panel shows it")
        print("    panel blank? check the ESP32 boot log for the TFT read-back")
        bridge.close()
        return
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
        ser = serial.Serial(UART_PORT, UART_BAUD, timeout=2)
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
        ser = serial.Serial(UART_PORT, UART_BAUD, timeout=0.5)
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
