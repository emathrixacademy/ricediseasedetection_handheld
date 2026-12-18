"""Predefined recommendations: content, lookup, the MENU page cycle, storage."""

import json
import os
import random

import pytest

from pi5 import config
from pi5.ai.advisory import Advisory

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE_COPY = os.path.join(ROOT, "deploy", "site", "advisory.json")
SCREEN_MAX_CHARS = 32   # about two lines on the 240 px wide TFT at 14 px


@pytest.fixture(scope="module")
def data():
    with open(config.ADVISORY_PATH, encoding="utf-8") as f:
        return json.load(f)


def test_every_class_has_recommendations(data):
    assert set(data["classes"]) == set(config.CLASSES)
    for cls, entry in data["classes"].items():
        assert entry["title"] and 1 <= len(entry["actions"]) <= 4, cls
        assert entry["sources"], f"{cls}: recommendations need a source"
        for a in entry["actions"]:
            assert a["screen"] and a["detail"], cls


def test_screen_lines_fit_the_tft(data):
    entries = list(data["classes"].values()) + [data["uncertain"]]
    for entry in entries:
        for a in entry["actions"]:
            assert len(a["screen"]) <= SCREEN_MAX_CHARS, a["screen"]


def test_website_copy_is_identical():
    with open(config.ADVISORY_PATH, encoding="utf-8") as a, open(SITE_COPY, encoding="utf-8") as b:
        assert json.load(a) == json.load(b), "copy pi5/advisory.json to deploy/site/advisory.json"


def test_lookup_confident_result(data):
    adv = Advisory().lookup("rice_blast", 0.85)
    assert adv["title"] == data["classes"]["rice_blast"]["title"]
    assert not adv["uncertain"]
    assert adv["reviewed"] is bool(data["reviewed"])
    assert len(adv["actions"]) == len(adv["details"])


def test_low_confidence_gives_uncertain_advice(data):
    adv = Advisory().lookup("rice_blast", data["min_confidence"] - 0.01)
    assert adv["uncertain"] and adv["title"] == data["uncertain"]["title"]


def test_missing_file_means_no_advice(tmp_path):
    adv = Advisory(path=str(tmp_path / "none.json"))
    assert not adv.available and adv.lookup("healthy", 0.9) is None


def test_menu_cycles_result_advice_status(tmp_path, monkeypatch):
    from pi5 import main as main_mod

    monkeypatch.setattr(config, "IMAGE_DIR", str(tmp_path / "img"))
    monkeypatch.setattr(config, "LCD_PREVIEW_PATH", str(tmp_path / "lcd.png"))
    # The live preview joins the cycle only with a real camera; keep this
    # test the same on a laptop and on the Pi.
    monkeypatch.setattr(config, "PREVIEW_ENABLED", False)
    # The shut-down screen has its own tests (test_shutdown_menu.py).
    monkeypatch.setattr(config, "SHUTDOWN_COMMAND", "")
    random.seed(1)
    scanner = main_mod.RiceScanner(use_db=False)
    shown = []
    scanner.lcd.show_advice = lambda advice, mock=False: shown.append(("advice", advice))
    scanner.lcd.show_status = lambda status: shown.append(("status", status))
    scanner.lcd.show_result = lambda *a, **k: shown.append(("result", a))

    scanner.handle_button(config.BUTTON_LAYOUT[2])          # no scan yet: NEXT -> mode screen
    assert shown[-1][0] == "status"
    result = scanner.run_scan()
    assert result["advice"] and result["advice"]["actions"]
    # NEXT: advice -> biosensor mode (a status screen) -> status -> result -> advice
    for expected in ("advice", "status", "status", "result", "advice"):
        scanner.handle_button(config.BUTTON_LAYOUT[2])
        assert shown[-1][0] == expected
    assert shown[-1][1] == result["advice"]
    scanner.close()
