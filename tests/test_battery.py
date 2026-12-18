"""Battery percentage and charging detection for the STATUS screen (3S pack)."""
from pi5.battery import BatteryTrend, percent


def test_percent_for_a_3s_pack():
    assert percent(12.6, 3) == 100 and percent(9.0, 3) == 0
    assert 80 <= percent(12.4, 3) <= 95          # the team's 12.4 V reading
    assert percent(11.1, 3) == 35


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


def test_draining_pack_is_not_charging():
    c = Clock()
    b = BatteryTrend(3, clock=c)
    for v in (12.40, 12.38, 12.35, 12.33, 12.30):
        b.add(v)
        c.t += 30
    assert not b.charging() and b.text().startswith("12.30 V  about")


def test_rising_voltage_means_charging():
    c = Clock()
    b = BatteryTrend(3, clock=c)
    for v in (12.10, 12.10, 12.12, 12.25, 12.30):
        b.add(v)
        c.t += 30
    assert b.charging() and b.text() == "12.30 V  charging"


def test_above_full_resting_voltage_means_charging():
    b = BatteryTrend(3)
    b.add(12.75)
    assert b.charging()


def test_scan_without_a_leaf_is_refused(monkeypatch, tmp_path):
    """A frame that is mostly not plant gets NO LEAF IN VIEW, no diagnosis, no sweep."""
    import numpy as np
    from pi5 import config
    from pi5.main import RiceScanner

    class Cam:
        mock = False

        def __init__(self, img):
            self.img = img

        def capture(self):
            return self.img

        def save(self, path, frame=None):
            pass

    class LCD:
        def __init__(self):
            self.calls = []

        def show_status(self, f):
            self.calls.append(("status", f))

        def show_warning(self, t, m):
            self.calls.append(("warning", t))

    desk = np.full((240, 320, 3), 200, np.uint8)          # grey desk
    s = RiceScanner.__new__(RiceScanner)
    s.rgb_cam, s.nir_cam, s.uart, s.lcd = Cam(desk), None, None, LCD()
    s.mode_index, s.battery_v, s.screen, s.last_result = 0, None, "status", None
    s.poll_battery = lambda force=False: None
    s._measure_biosensor = lambda: (_ for _ in ()).throw(AssertionError("no sweep expected"))
    monkeypatch.setattr(config, "IMAGE_DIR", str(tmp_path))
    r = s.run_scan()
    assert r["no_leaf"] and ("warning", "NO LEAF IN VIEW") in s.lcd.calls
    assert s.last_result is None

    leaf = np.zeros((240, 320, 3), np.uint8)
    leaf[...] = (60, 150, 50)                              # green leaf filling the frame
    cover, green = s.leaf_cover(leaf)
    assert cover > config.LEAF_MIN_COVER and green > config.LEAF_MIN_GREEN

    mat = np.zeros((240, 320, 3), np.uint8)
    mat[...] = (20, 120, 90)                               # green cutting mat (hue ~160)
    assert s.leaf_cover(mat)[1] < config.LEAF_MIN_GREEN
    s.rgb_cam = Cam(mat)
    assert s.run_scan()["no_leaf"]
