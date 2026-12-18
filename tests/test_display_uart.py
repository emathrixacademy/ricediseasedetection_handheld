"""The Pi sends each screen to the ESP32's TFT as one CMD:SHOW line."""
import pytest

from pi5.comms.uart_bridge import SHOW_MAX_LEN, format_show, show_text
from pi5.display import lcd_driver
from pi5.display.lcd_driver import LCDDriver


class FakeUART:
    mock = False

    def __init__(self):
        self.sent = []

    def show(self, screen, fields=()):
        self.sent.append(format_show(screen, fields))


@pytest.fixture
def lcd(monkeypatch, tmp_path):
    monkeypatch.setattr(lcd_driver.config, "LCD_TARGET", "esp32")
    monkeypatch.setattr(lcd_driver.config, "LCD_PREVIEW_PATH", str(tmp_path / "p.png"))
    d = LCDDriver(uart=FakeUART())
    d.init()
    return d


def test_show_text_is_plain_ascii_without_separators():
    assert show_text("Café | rice\nblast") == "Cafe / rice blast"


def test_format_show_rejects_unknown_screen():
    with pytest.raises(ValueError):
        format_show("NOPE", [])
    assert format_show("home") == "CMD:SHOW:HOME"


def test_long_screens_fit_the_esp32_line_buffer():
    line = format_show("ADVICE", ["t", "G", 1, 0] + ["x" * 110] * 8)
    assert len(line) <= SHOW_MAX_LEN < 512
    assert line.startswith("CMD:SHOW:ADVICE:t|G|1|0|")


def test_result_is_sent_to_the_esp32(lcd):
    assert not lcd.mock
    lcd.show_result("rice_blast", 0.574, mock=False, details={"NDVI": "0.41"})
    assert lcd.uart.sent[-1] == "CMD:SHOW:RESULT:Rice blast|57|R|0|NDVI=0.41"
    assert lcd.last_image is not None          # preview still drawn


def test_simulated_result_is_flagged(lcd):
    lcd.show_result("healthy", 0.9, mock=True)
    assert lcd.uart.sent[-1] == "CMD:SHOW:RESULT:Healthy|90|G|1"


def test_advice_status_and_warning(lcd):
    lcd.show_advice({"title": "Rice blast", "actions": ["Drain", "Spray"],
                     "reviewed": False, "uncertain": False})
    lcd.show_status({"state": "measuring", "time": "about 20 s"})
    lcd.show_warning("LOW BATTERY", "Charge soon")
    lcd.clear()
    assert lcd.uart.sent == [
        "CMD:SHOW:ADVICE:Rice blast|G|0|0|Drain|Spray",
        "CMD:SHOW:STATUS:RICE SCANNER|state=measuring|time=about 20 s",
        "CMD:SHOW:WARNING:LOW BATTERY|Charge soon",
        "CMD:SHOW:HOME",
    ]


def test_no_uart_means_mock(monkeypatch):
    monkeypatch.setattr(lcd_driver.config, "LCD_TARGET", "esp32")
    assert LCDDriver().mock


# -- camera frames (CMD:IMG) --------------------------------------------------

def test_encode_preview_is_a_baseline_jpeg_of_the_preview_size():
    import io

    import numpy as np
    from PIL import Image

    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    frame[..., 2] = 200                      # R, G, B: blue
    jpeg = LCDDriver.encode_preview(frame)
    assert len(jpeg) <= lcd_driver.config.PREVIEW_MAX_BYTES
    img = Image.open(io.BytesIO(jpeg))
    assert img.size == tuple(lcd_driver.config.PREVIEW_SIZE)
    assert not img.info.get("progressive")   # the ESP32 decoder needs baseline
    r, g, b = img.getpixel((10, 10))
    assert b > 150 and r < 50                # blue stays blue


def test_noisy_frame_still_fits_the_esp32_buffer():
    import numpy as np

    rng = np.random.default_rng(0)
    frame = rng.integers(0, 256, (480, 640, 3), dtype=np.uint8)
    jpeg = LCDDriver.encode_preview(frame)
    assert jpeg is not None and len(jpeg) <= lcd_driver.config.PREVIEW_MAX_BYTES


class FakeSerial:
    def __init__(self, reply=b"ACK:IMG\n"):
        self.written = b""
        self.reply = reply
        self.timeout = 2.0

    def write(self, data):
        self.written += data

    def flush(self):
        pass

    def readline(self):
        out, self.reply = self.reply, b""
        return out


def _bridge(reply):
    from pi5.comms.uart_bridge import UARTBridge

    b = UARTBridge.__new__(UARTBridge)
    import collections
    b.mock, b.timeout, b._pending, b._last_cmd = False, 2.0, collections.deque(), ""
    b._ser = FakeSerial(reply)
    return b


def test_show_image_sends_header_then_payload_and_waits_for_ack():
    b = _bridge(b"ACK:IMG\n")
    assert b.show_image(b"\xff\xd8JPEG\xff\xd9", "LIVE: test") is True
    header, _, payload = b._ser.written.partition(b"\n")
    assert header == b"CMD:IMG:8:LIVE  test"          # ':' cannot end the length
    assert payload == b"\xff\xd8JPEG\xff\xd9"


def test_show_image_reports_an_esp32_error():
    b = _bridge(b"ERR:IMG_DECODE\n")
    assert b.show_image(b"\xff\xd8\xff\xd9") is False


def test_button_labels_reach_the_esp32():
    """CMD:SHOW:KEYS is a known screen all the way from LCDDriver to the UART line."""
    from pi5.comms.uart_bridge import format_show

    assert format_show("KEYS", ["< BACK", "SCAN", "NEXT >"]) == "CMD:SHOW:KEYS:< BACK|SCAN|NEXT >"

    sent = []

    class Uart:
        def show(self, screen, fields=()):
            sent.append(format_show(screen, fields))

    from pi5.display.lcd_driver import LCDDriver
    lcd = LCDDriver.__new__(LCDDriver)
    lcd.target, lcd.uart, lcd.mock = "esp32", Uart(), False
    lcd.set_keys("< BACK", "SCAN", "NEXT >")
    lcd.set_keys("< BACK", "SCAN", "NEXT >")          # unchanged: not sent again
    assert sent == ["CMD:SHOW:KEYS:< BACK|SCAN|NEXT >"]
