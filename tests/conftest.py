"""Tests never write the scanner's real scan log, health file or blank level."""
import pytest


@pytest.fixture(autouse=True)
def _scan_log_in_tmp(tmp_path, monkeypatch):
    from pi5 import config

    monkeypatch.setattr(config, "SCAN_LOG", str(tmp_path / "scans.jsonl"))
    monkeypatch.setattr(config, "HEALTH_PATH", str(tmp_path / "health.json"))
    monkeypatch.setattr(config, "BIOSENSOR_BLANK_PATH", str(tmp_path / "blank.json"))
