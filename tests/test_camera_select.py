"""The RGB and NoIR cameras are told apart by sensor model, not by index."""
from pi5.camera.select import pick_camera, resolve

# What the handheld's Pi 5 reports: the NoIR module is camera 0.
HANDHELD = [{"Model": "imx708_noir", "Num": 0}, {"Model": "imx708", "Num": 1}]


def test_handheld_order_is_corrected():
    assert pick_camera(HANDHELD, want_noir=False, fallback=0) == 1
    assert pick_camera(HANDHELD, want_noir=True, fallback=1) == 0


def test_other_order():
    infos = list(reversed(HANDHELD))
    assert pick_camera(infos, want_noir=False, fallback=9) == 0
    assert pick_camera(infos, want_noir=True, fallback=9) == 1


def test_ambiguous_names_fall_back():
    two_rgb = [{"Model": "imx708"}, {"Model": "imx708"}]
    assert pick_camera(two_rgb, want_noir=False, fallback=0) == 0
    assert pick_camera(two_rgb, want_noir=True, fallback=1) == 1
    assert pick_camera([], want_noir=False, fallback=0) == 0


def test_explicit_number_wins():
    class P:
        @staticmethod
        def global_camera_info():
            return HANDHELD
    assert resolve(0, want_noir=False, fallback=0, picamera2=P) == 0
    assert resolve(None, want_noir=False, fallback=0, picamera2=P) == 1


def test_to_rgb_reverses_picamera2_bgr():
    import numpy as np
    from pi5.camera.select import to_rgb
    raw = np.zeros((2, 2, 3), dtype=np.uint8)
    raw[..., 0] = 10      # B in Picamera2's RGB888
    raw[..., 2] = 200     # R
    rgb = to_rgb(raw)
    assert rgb[0, 0].tolist() == [200, 0, 10] and rgb.flags["C_CONTIGUOUS"]
