"""Pick the RGB and the NoIR camera by sensor model, not by index.

libcamera numbers the cameras in the order it finds them, which is not the
order of the CSI ports. On the assembled handheld it lists the NoIR module
(imx708_noir) as camera 0 and the colour one (imx708) as camera 1 -- the
opposite of the old fixed RGB_CAMERA_NUM = 0. The RGB model was then fed
NoIR frames and NDVI was computed from the colour camera, which showed up as
a negative NDVI (-0.38) on a green leaf.

Both modules report their sensor model, and the NoIR one has "noir" in it,
so the choice is made from that. RGB_CAMERA_NUM / NIR_CAMERA_NUM in the
environment still override it for an odd build.
"""


def to_rgb(frame):
    """Picamera2 "RGB888" (B, G, R in memory) -> an R, G, B array."""
    import numpy as np
    return np.ascontiguousarray(frame[..., 2::-1])


def autofocus(cam):
    """Continuous autofocus on a Camera Module 3 (imx708). Best effort.

    Left alone, the imx708 holds its lens at a fixed far position, so a
    leaf 10 to 30 cm away is out of focus -- the blur seen in the preview.
    """
    try:
        cam.set_controls({"AfMode": 2})      # libcamera AfModeContinuous
    except Exception as exc:  # noqa: BLE001  (a fixed-focus module has no AF)
        print(f"[camera] autofocus not available: {exc}")


def _models(infos):
    return [str(i.get("Model", "")).lower() for i in infos]


def pick_camera(infos, want_noir, fallback):
    """Index of the NoIR camera (want_noir) or the colour one, else fallback.

    ``infos`` is Picamera2.global_camera_info(): a list of dicts with a
    "Model" key, in libcamera's camera_num order.
    """
    noir = ["noir" in m for m in _models(infos)]
    # Trust the names only when they tell the two apart: one NoIR, one not.
    if len(noir) == 2 and noir.count(True) == 1:
        return noir.index(want_noir)
    return fallback


def resolve(explicit, want_noir, fallback, picamera2=None):
    """``explicit`` if set, else the camera chosen by model, else fallback."""
    if explicit is not None:
        return explicit
    if picamera2 is None:
        return fallback
    try:
        infos = picamera2.global_camera_info()
    except Exception:  # noqa: BLE001
        return fallback
    return pick_camera(infos, want_noir, fallback)
