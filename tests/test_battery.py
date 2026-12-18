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
