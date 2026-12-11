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
