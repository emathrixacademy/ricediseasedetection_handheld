"""Battery state for the screen: voltage, rough percentage, and whether it is charging.

The pack is 3S Li-ion (pi5/config.py BATTERY_CELLS). The percentage is read from
a typical Li-ion voltage curve per cell; under load the voltage sags, so it is an
estimate, shown as "about". Charging is recognised from the voltage itself (the
ESP32 has no charger signal): a pack can only sit above its full resting voltage,
or climb steadily, while a charger is connected.
"""
import collections
import time

# Typical Li-ion resting voltage per cell -> state of charge (%).
_CURVE = [(3.00, 0), (3.40, 5), (3.50, 10), (3.60, 20), (3.70, 35), (3.80, 50),
          (3.90, 65), (4.00, 80), (4.10, 90), (4.20, 100)]
RISE_V = 0.08          # a rise this large over the window means a charger is connected
WINDOW_S = (45, 240)   # compare now with readings this many seconds ago


def percent(volts, cells):
    v = volts / cells
    if v <= _CURVE[0][0]:
        return 0
    for (v0, p0), (v1, p1) in zip(_CURVE, _CURVE[1:]):
        if v <= v1:
            return round(p0 + (p1 - p0) * (v - v0) / (v1 - v0))
    return 100


class BatteryTrend:
    def __init__(self, cells, clock=time.monotonic):
        self.cells = cells
        self.clock = clock
        self.samples = collections.deque(maxlen=64)   # (time, volts)

    def add(self, volts):
        self.samples.append((self.clock(), float(volts)))

    def charging(self):
        if not self.samples:
            return False
        now, v_now = self.samples[-1]
        if v_now / self.cells > 4.22:                 # above full resting voltage
            return True
        recent = [v for t, v in self.samples if now - t <= 15]
        older = [v for t, v in self.samples if WINDOW_S[0] <= now - t <= WINDOW_S[1]]
        if not recent or not older:
            return False
        return sum(recent) / len(recent) - sum(older) / len(older) >= RISE_V

    def text(self):
        """e.g. "12.40 V  about 88%" or "12.71 V  charging"."""
        if not self.samples:
            return "unknown"
        v = self.samples[-1][1]
        if self.charging():
            return f"{v:.2f} V  charging"
        return f"{v:.2f} V  about {percent(v, self.cells)}%"
