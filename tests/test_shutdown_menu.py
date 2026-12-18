"""NEXT -> ... -> "SHUT DOWN?" -> OK (red) powers the Pi off; BACK cancels.

Buttons by role, from config.BUTTON_LAYOUT (left, middle, right ids):
BTN_MODE = BACK, BTN_SCAN = OK, BTN_MENU = NEXT. Without a real ESP32 the ring is status -> mode
(biosensor) -> shutdown.
"""
import pytest

from pi5 import config
from pi5 import main as main_mod
from pi5.main import RiceScanner

BTN_MODE, BTN_SCAN, BTN_MENU = config.BUTTON_LAYOUT   # BACK, OK, NEXT


class FakeLCD:
    mock = False
    target = "esp32"

    def __init__(self):
        self.calls = []

    def show_warning(self, title, message):
        self.calls.append(("warning", title))

    def show_status(self, fields):
        self.calls.append(("status", None))


def make_scanner(monkeypatch, command="true"):
    monkeypatch.setattr(config, "SHUTDOWN_COMMAND", command)
    s = RiceScanner.__new__(RiceScanner)       # no cameras, UART or models
    s.lcd = FakeLCD()
    s.uart = s.rgb_cam = s.nir_cam = None
    s.last_result = None
    s.screen = "status"
    s.mode_index = 0
    s.degraded = []
    s.bio_clf = None
    s.battery_v = None
    s.preview_available = lambda: False
    s.poll_battery = lambda force=False: None
    s.ran_scan = False
    s.run_scan = lambda *a, **k: setattr(s, "ran_scan", True) or {}
    return s


def to_shutdown(s):
    s.handle_button(BTN_MENU)          # -> biosensor mode
    s.handle_button(BTN_MENU)          # -> shut down?


def test_menu_reaches_the_shutdown_screen(monkeypatch):
    s = make_scanner(monkeypatch)
    to_shutdown(s)
    assert s.screen == "shutdown"
    assert ("warning", "SHUT DOWN?") in s.lcd.calls


def test_scan_on_the_shutdown_screen_powers_off_and_does_not_scan(monkeypatch):
    ran = []
    monkeypatch.setattr(main_mod.RiceScanner, "shutdown",
                        lambda self: ran.append(True) or True)
    s = make_scanner(monkeypatch)
    to_shutdown(s)
    with pytest.raises(SystemExit) as exc:
        s.handle_button(BTN_SCAN)
    assert exc.value.code == 0 and ran == [True]
    assert not s.ran_scan


@pytest.mark.parametrize("button", [BTN_MENU, BTN_MODE])
def test_other_buttons_cancel(monkeypatch, button):
    s = make_scanner(monkeypatch)
    to_shutdown(s)
    s.handle_button(button)            # BACK cancels, NEXT wraps round to status
    assert s.screen == "status"


def test_no_command_means_no_shutdown_screen(monkeypatch):
    s = make_scanner(monkeypatch, command="")
    s.handle_button(BTN_MENU)
    assert s.screen == "mode"
    s.handle_button(BTN_MENU)
    assert s.screen == "status"


def test_shutdown_runs_the_command(monkeypatch):
    calls = []
    monkeypatch.setattr("subprocess.run", lambda args, **k: calls.append(args))
    s = make_scanner(monkeypatch, command="sudo -n systemctl poweroff")
    assert s.shutdown() is True
    assert calls == [["sudo", "-n", "systemctl", "poweroff"]]
    assert ("warning", "SHUTTING DOWN") in s.lcd.calls


def test_ok_on_the_mode_screen_changes_the_biosensor_and_back_returns(monkeypatch):
    s = make_scanner(monkeypatch)
    s.handle_button(BTN_MENU)
    assert s.screen == "mode"
    s.handle_button(BTN_SCAN)
    assert s.mode_index == 1 and s.screen == "mode" and not s.ran_scan
    s.handle_button(BTN_MODE)
    assert s.screen == "status"


def test_keys_follow_the_screen(monkeypatch):
    s = make_scanner(monkeypatch)
    keys = []
    s.lcd.set_keys = lambda *k: keys.append(k)
    to_shutdown(s)
    assert keys[-1] == ("< CANCEL", "YES", "NEXT >")
    s.handle_button(BTN_MODE)
    assert keys[-1] == ("< BACK", "SCAN", "NEXT >")
