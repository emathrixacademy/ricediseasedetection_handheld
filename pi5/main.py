"""Main orchestrator for the Raspberry Pi 5 handheld rice disease scanner.

One scan:

    capture RGB + NIR  ->  DPV sweep(s) on the ESP32 (UART)  ->  inference
        ->  biosensor features  ->  late fusion  ->  TFT  ->  database

Buttons, by position under the screen (ids from DATA:BUTTON:<n>, placed by
config.BUTTON_LAYOUT); their labels are drawn along the bottom of every screen:
    left   < BACK    previous screen; CANCEL on a question
    middle   OK      (red) SCAN on normal screens; YES / START / CHANGE on the
                     shut-down, electrode-test and biosensor-mode screens
    right  NEXT >    next screen
Screens: preview -> NoIR preview -> status -> result -> "What to do" ->
biosensor mode -> electrode test -> shut down (result and "What to do" only
once there is a scan).

Shutting down: NEXT until "SHUT DOWN?", then YES (red). The Pi powers off
cleanly; switch off once the screen says SAFE TO
SWITCH OFF (deploy/pi/ricescanner-safe-off, a systemd shutdown hook).

Every subsystem is imported defensively: if a package or its hardware is
missing the scanner keeps running in a degraded (mock) mode, and says so on
the console, the screen and in every stored row.

    python -m pi5.main            # the device: wait for buttons, log to the DB
    python -m pi5.main --once     # one scan and exit (no DB unless --db)
"""

import argparse
import json
import os
import sys
import time
import uuid

# --- defensive subsystem imports ------------------------------------------

try:
    from pi5 import config
except ImportError:  # running from inside pi5/
    import config  # type: ignore

try:
    from pi5.camera import RGBCapture, NIRCapture
except Exception as exc:  # pragma: no cover
    print(f"[main] camera package unavailable: {exc}")
    RGBCapture = NIRCapture = None

try:
    from pi5.ai import RGBClassifier, NIRClassifier, DecisionFusion
    from pi5.ai.biosensor_model import BiosensorClassifier
    from pi5.ai.dpv_features import extract_features
    from pi5.ai.advisory import Advisory
except Exception as exc:  # pragma: no cover
    print(f"[main] ai package unavailable: {exc}")
    RGBClassifier = NIRClassifier = DecisionFusion = BiosensorClassifier = None
    extract_features = Advisory = None

try:
    from pi5.comms import UARTBridge
except Exception as exc:  # pragma: no cover
    print(f"[main] comms package unavailable: {exc}")
    UARTBridge = None

try:
    from pi5.display import LCDDriver
except Exception as exc:  # pragma: no cover
    print(f"[main] display package unavailable: {exc}")
    LCDDriver = None

try:
    from pi5 import db as db_pkg
except Exception as exc:  # pragma: no cover
    print(f"[main] db package unavailable: {exc}")
    db_pkg = None

BTN_SCAN, BTN_MODE, BTN_MENU = 1, 2, 3


def update_address():
    """``<ip>:<port>`` of the field update page, or "no network".

    The address on the phone's hotspot comes from the hotspot's DHCP, so it is
    read when the STATUS screen is shown, not fixed.
    """
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("10.255.255.255", 1))      # no packet is sent
            ip = sock.getsockname()[0]
    except OSError:
        return "no network"
    if ip.startswith("127.") or ip == "0.0.0.0":
        return "no network"
    return f"{ip}:{config.UPDATER_PORT}"


class RiceScanner:
    """Top-level device controller."""

    def __init__(self, use_db=False, session_factory=None):
        self.use_db = use_db
        self._session_factory = session_factory or (db_pkg.get_session if db_pkg else None)
        self._start_time = time.time()
        self.mode_index = 0
        self.battery_v = None
        self._last_battery_poll = 0.0
        self._battery_warned = False
        from pi5.battery import BatteryTrend
        self.battery = BatteryTrend(config.BATTERY_CELLS)

        # Cameras
        self.rgb_cam = RGBCapture() if RGBCapture else None
        self.nir_cam = NIRCapture() if NIRCapture else None

        # AI
        self.rgb_clf = RGBClassifier() if RGBClassifier else None
        self.nir_clf = NIRClassifier() if NIRClassifier else None
        self.bio_clf = BiosensorClassifier() if BiosensorClassifier else None
        self.fusion = DecisionFusion() if DecisionFusion else None
        self.advisory = Advisory() if Advisory else None
        self.last_result = None
        self.screen = "status"      # preview | noir | status | result | advice | shutdown
        self._preview_fail_until = 0.0

        # Comms + display
        self.uart = UARTBridge() if UARTBridge else None
        self.lcd = LCDDriver(uart=self.uart) if LCDDriver else None
        if self.lcd:
            self.lcd.init()

        os.makedirs(config.IMAGE_DIR, exist_ok=True)

        # -- degradation accounting -----------------------------------------
        # A fallback that nobody can see is indistinguishable from success.
        # Record every subsystem that is absent or running on mock data.
        self.degraded = self._collect_degraded()
        self.mock = bool(self.degraded)
        self._report_degradation()

    @property
    def analytes(self):
        return config.ANALYTE_MODES[self.mode_index % len(config.ANALYTE_MODES)]

    def _collect_degraded(self):
        """Return the sorted names of subsystems that are absent or mocked."""
        degraded = set()

        for name, obj, cls in (
            ("rgb_camera", self.rgb_cam, RGBCapture),
            ("nir_camera", self.nir_cam, NIRCapture),
            ("rgb_classifier", self.rgb_clf, RGBClassifier),
            ("nir_classifier", self.nir_clf, NIRClassifier),
            ("uart", self.uart, UARTBridge),
            ("lcd", self.lcd, LCDDriver),
        ):
            if cls is None or obj is None:
                degraded.add(f"{name}:unavailable")
            elif getattr(obj, "mock", False):
                # A classifier without a trained model is left out of the diagnosis
                # (see run_scan), so it is "no model", not simulated data.
                kind = "no_model" if name.endswith("_classifier") else "mock"
                degraded.add(f"{name}:{kind}")

        if DecisionFusion is None or self.fusion is None:
            degraded.add("fusion:unavailable")
        if db_pkg is None:
            degraded.add("database:unavailable")

        return sorted(degraded)

    def _report_degradation(self):
        """Print degradation state; abort if nothing at all came up.

        Exiting 0 after silently disabling every subsystem is the defect being
        removed here -- a scan that produced nothing must not look like a pass.
        """
        core = ("rgb_camera", "nir_camera", "rgb_classifier",
                "nir_classifier", "uart", "lcd")
        dead = [n for n in core
                if f"{n}:unavailable" in self.degraded]

        if not self.degraded:
            print("[main] all subsystems nominal")
            return

        print(f"[main] DEGRADED -- {len(self.degraded)} subsystem(s) "
              f"not fully operational:")
        for entry in self.degraded:
            name, _, why = entry.partition(":")
            note = {"unavailable": "package/hardware missing",
                    "no_model": "no trained model yet; left out of the diagnosis"}.get(
                        why, "running on SIMULATED data")
            print(f"[main]   - {name}: {note}")

        if len(dead) == len(core):
            print("[main] FATAL: every subsystem failed to initialise. "
                  "Nothing can be measured.", file=sys.stderr)
            print("[main] If launched as 'python pi5/main.py', use "
                  "'python -m pi5.main' from the project root instead.",
                  file=sys.stderr)
            raise SystemExit(2)

    # -- helpers -------------------------------------------------------------

    def _measure_biosensor(self):
        """Run one sweep per selected analyte; return a list of readings.

        Each reading is the parsed UART reply plus ``features`` (None when the
        reading is invalid: saturated, no signal, error or timeout).
        """
        readings = []
        for analyte in self.analytes:
            if self.lcd:
                label = config.ANALYTES[analyte]["label"]
                self.lcd.show_status({"state": "measuring", "biosensor": label,
                                      "time": "about 20 s"})
            r = self.uart.trigger_scan(analyte) if self.uart else None
            if not isinstance(r, dict):
                continue
            r.setdefault("analyte", analyte)
            kind = r.get("type")
            if kind == "error":
                r["status"] = "ERROR"
            elif kind == "timeout":
                r["status"] = "TIMEOUT"
            r["features"] = None
            if kind == "biosensor" and r.get("valid") and r.get("raw_json") \
                    and extract_features:
                polarity = config.ANALYTES.get(analyte, {}).get("polarity", 1)
                r["features"] = extract_features(r["raw_json"], polarity)
            readings.append(r)
        return readings

    def write_health(self):
        """Snapshot for the update page's Device health (pi5/updater.py)."""
        from pi5.electrode_check import load_blank
        r = getattr(self, "last_result", None) or {}
        fused = r.get("fused") or {}
        rgb = getattr(self, "rgb_clf", None)
        blank = load_blank(config.BIOSENSOR_BLANK_PATH) or {}
        health = {
            "time": time.time(),
            "battery_v": self.battery_v,
            "battery": self.battery.text() if self.battery_v else "unknown",
            "charging": bool(self.battery_v and self.battery.charging()),
            "degraded": list(getattr(self, "degraded", [])),
            "rgb_model": (f"{os.path.basename(getattr(rgb.model, 'path', '') or '')} on "
                          f"{rgb.backend}") if rgb and not rgb.mock else "none",
            "biosensor_calibrated": bool(getattr(self, "bio_clf", None)
                                         and self.bio_clf.calibrated),
            "electrode_test": {k: blank.get(k) for k in ("verdict", "time", "blank_peak_ua",
                                                         "limit_ua")} if blank else None,
            "esp32_link": "simulated" if not self.uart or getattr(self.uart, "mock", True)
                          else "connected",
            "last_scan": {"id": r.get("scan_id"), "diagnosis": fused.get("final_diagnosis"),
                          "confidence": fused.get("final_confidence")} if r else None,
        }
        try:
            os.makedirs(os.path.dirname(config.HEALTH_PATH) or ".", exist_ok=True)
            tmp = config.HEALTH_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(health, f, default=str)
            os.replace(tmp, config.HEALTH_PATH)
        except OSError as exc:
            print(f"[main] health write failed: {exc}")

    def poll_battery(self, force=False):
        """Ask the ESP32 for the battery voltage every BATTERY_POLL_S."""
        if not self.uart:
            return self.battery_v
        now = time.monotonic()
        if not force and now - self._last_battery_poll < config.BATTERY_POLL_S:
            return self.battery_v
        self._last_battery_poll = now
        v = self.uart.get_battery()
        if v is not None:
            self.battery_v = v
            self.battery.add(v)
            if self.lcd:
                self.lcd.battery_v = v
            low = v < config.BATTERY_LOW_V and not self.battery.charging()
            if low and not self._battery_warned and self.lcd:
                self.lcd.show_warning("LOW BATTERY",
                                      f"Battery {v:.2f} V. Charge the scanner "
                                      f"(solar or USB) before the next scans.")
            self._battery_warned = low
        if hasattr(self, "battery"):
            self.write_health()
        return self.battery_v

    # -- pipeline ------------------------------------------------------------

    def run_scan(self, session_notes=None):
        """Execute one full scan cycle and return a result dict."""
        scan_id = uuid.uuid4().hex[:8]
        ts = int(time.time())
        result = {"scan_id": scan_id, "analytes": list(self.analytes)}

        self.poll_battery(force=True)
        if self.lcd:
            self.lcd.show_status({"state": "scanning", "id": scan_id})
        if self.uart:
            try:
                self.uart.set_led("BLINK")
            except Exception:
                pass

        # 1. Capture imaging modalities; the saved files are these frames.
        rgb_img = self.rgb_cam.capture() if self.rgb_cam else None
        nir_img = self.nir_cam.capture() if self.nir_cam else None

        rgb_path = os.path.join(config.IMAGE_DIR, f"{ts}_{scan_id}_rgb.png")
        nir_path = os.path.join(config.IMAGE_DIR, f"{ts}_{scan_id}_nir.png")
        try:
            if self.rgb_cam and rgb_img is not None:
                self.rgb_cam.save(rgb_path, frame=rgb_img)
            if self.nir_cam and nir_img is not None:
                self.nir_cam.save(nir_path, frame=nir_img)
        except Exception as exc:
            print(f"[main] image save failed: {exc}")

        # 1b. Leaf check: no diagnosis (and no 20 s sweep) without a leaf in view.
        cover, green = self.leaf_cover(rgb_img)
        if cover is not None and (cover < config.LEAF_MIN_COVER
                                  or green < config.LEAF_MIN_GREEN):
            print(f"[main] no leaf in view (plant {cover:.0%}, leaf-green {green:.0%} of the "
                  f"frame; need {config.LEAF_MIN_COVER:.0%} / {config.LEAF_MIN_GREEN:.0%}); "
                  f"scan not diagnosed")
            if self.lcd:
                self.lcd.show_warning(
                    "NO LEAF IN VIEW",
                    f"Leaf {cover:.0%} (need {config.LEAF_MIN_COVER:.0%}), green "
                    f"{green:.0%} (need {config.LEAF_MIN_GREEN:.0%}). Hold the leaf "
                    f"10-15 cm away, in good light, then press SCAN.")
            if self.uart:
                try:
                    self.uart.set_led("ON")
                except Exception:
                    pass
            result.update({"no_leaf": True, "plant_cover": round(cover, 3),
                           "leaf_green": round(green, 3),
                           "rgb_path": rgb_path if self.rgb_cam else None,
                           "nir_path": nir_path if self.nir_cam else None,
                           "battery_v": self.battery_v,
                           "fused": {"final_diagnosis": "no_leaf", "final_confidence": 0.0}})
            self._log_to_file(result, ts)
            self.screen = "status"
            return result

        # 2. Biosensor sweeps on the ESP32 (one per selected analyte).
        readings = self._measure_biosensor()

        # 3. Per-modality inference
        # A classifier without a trained model would only produce random
        # numbers: it is left out entirely, never mixed into the diagnosis.
        def usable(clf, img):
            return clf is not None and img is not None and not getattr(clf, "mock", False)

        rgb_res = None
        if usable(self.rgb_clf, rgb_img):
            # Extra frames of the same leaf, averaged with the saved one.
            frames = [rgb_img]
            for _ in range(max(0, config.RGB_TTA_FRAMES - 1)):
                try:
                    frames.append(self.rgb_cam.capture())
                except Exception as exc:  # noqa: BLE001 - fewer frames, same scan
                    print(f"[main] extra frame failed: {exc}")
                    break
            rgb_res = self.rgb_clf.predict_many(frames, flip=config.RGB_TTA_FLIP)
        nir_res = self.nir_clf.predict(nir_img) if usable(self.nir_clf, nir_img) else None
        # NDVI is measured from the NoIR frame itself; it needs no trained model.
        ndvi = None
        if nir_res:
            ndvi = nir_res.get("ndvi_value")
        elif self.nir_clf is not None and nir_img is not None:
            ndvi = round(self.nir_clf.compute_ndvi(nir_img), 4)

        # Standard curve (training/calibrate_standards.py): peak current -> uM.
        for r in readings:
            conc = (self.bio_clf.concentration(r["analyte"], r["features"].get("peak_height_ua"))
                    if self.bio_clf and r.get("features") else None)
            if conc:
                r["concentration_um"], r["concentration_text"] = round(conc[0], 3), conc[1]
        if cover is not None:
            result["plant_cover"], result["leaf_green"] = round(cover, 3), round(green, 3)
        valid = {r["analyte"]: r["features"] for r in readings if r.get("features")}
        bio_res = self.bio_clf.predict(valid) if self.bio_clf else None

        # 4. Late fusion
        if self.fusion:
            fused = self.fusion.fuse(rgb_res, nir_res, biosensor_result=bio_res)
        else:
            fallback = rgb_res or nir_res or {}
            fused = {
                "final_diagnosis": fallback.get("prediction", "unknown"),
                "final_confidence": fallback.get("confidence", 0.0),
            }

        # Per-scan provenance: a reading is mock if any contributing subsystem
        # was mocked, including a biosensor reply synthesised by the bridge.
        scan_degraded = set(self.degraded)
        for r in readings:
            if r.get("mock"):
                scan_degraded.add("uart:mock")
            if r.get("status") not in (None, "OK"):
                scan_degraded.add(f"biosensor_{r['analyte']}:{r['status'].lower()}")
                print(f"[main] WARNING: biosensor {r['analyte']} "
                      f"{r['status']} {r.get('message', '')}".rstrip())
        if self.bio_clf and not self.bio_clf.calibrated:
            scan_degraded.add("biosensor:uncalibrated")
        # Simulated = a contributing input was synthetic (camera, link, display).
        # Not simulated: an untrained or uncalibrated part that was left out.
        scan_mock = any(not e.endswith((":uncalibrated", ":no_model")) and
                        not e.startswith("biosensor_") for e in scan_degraded)

        # Predefined recommendations for the result (not generated).
        advice = None
        if self.advisory:
            advice = self.advisory.lookup(fused.get("final_diagnosis"),
                                          fused.get("final_confidence", 0.0))

        result.update({
            "rgb": rgb_res,
            "nir": nir_res,
            "ndvi": ndvi,
            "biosensor": readings,
            "biosensor_result": bio_res,
            "fused": fused,
            "rgb_path": rgb_path if self.rgb_cam else None,
            "nir_path": nir_path if self.nir_cam else None,
            "battery_v": self.battery_v,
            "advice": advice,
            "mock": scan_mock,
            "degraded": sorted(scan_degraded),
        })

        # 5. Display
        if self.lcd:
            details = {}
            if ndvi is not None:
                details["NDVI"] = f"{ndvi:.2f}"
            for r in readings:
                label = config.ANALYTES.get(r["analyte"], {}).get("label", r["analyte"])
                f = r.get("features")
                details[label] = (r.get("concentration_text")
                                  or (f"{f['peak_height_ua']:.2f} uA" if f
                                      else r.get("status", "-").replace("_", " ").lower()))
                if f and not r.get("concentration_text") and self._at_blank(f):
                    details[label] += " (blank)"   # not above the electrode-test blank
            details["Fused"] = "+".join(fused.get("modalities", [])) or "-"
            self.lcd.show_result(
                fused.get("final_diagnosis", "unknown"),
                float(fused.get("final_confidence", 0.0)),
                mock=scan_mock,
                details=details,
            )
        self.last_result = result
        self.screen = "result"
        self.write_health()
        if self.uart:
            try:
                self.uart.set_led("ON")
            except Exception:
                pass

        # 6. Persist: always to the scan log (training data), and to the db if set up
        self._log_to_file(result, ts)
        if self.use_db:
            self._log_to_db(result, session_notes)

        return result

    def run_electrode_test(self):
        """Three blank sweeps; PASS / WARN / FAIL on the screen; keeps the blank level."""
        from pi5 import electrode_check as ec

        readings = []
        for n in range(ec.SWEEPS):
            if self.lcd:
                self.lcd.show_status({"electrode test": f"sweep {n + 1} of {ec.SWEEPS}",
                                      "time": f"about {20 * (ec.SWEEPS - n)} s",
                                      "probe": "dry or in clean water"})
            r = self.uart.trigger_scan("H2O2") if self.uart else None
            if isinstance(r, dict):
                r["features"] = None
                if r.get("type") == "biosensor" and r.get("valid") and r.get("raw_json")                         and extract_features:
                    r["features"] = extract_features(r["raw_json"], 1)
                readings.append(r)
        res = ec.evaluate(readings, config.BIOSENSOR_FULL_SCALE_UA)
        ec.save_blank(res, config.BIOSENSOR_BLANK_PATH)
        print(f"[main] electrode test: {res['verdict']} - {res['reason']} {res}")
        self._log_to_file({"scan_id": "electrode-test", "electrode_test": res,
                           "biosensor": readings}, int(time.time()))
        if self.lcd:
            rows = {"electrode test": res["verdict"]}
            if "blank_peak_ua" in res:
                rows["blank / noise"] = f"{res['blank_peak_ua']:.2f} / {res['noise_ua']:.3f} uA"
                rows["real reading >"] = f"{res['limit_ua']:.2f} uA"
            rows["why"] = res["reason"][:60]
            self.lcd.show_status(rows)
        self.screen = "status"
        return res

    def _at_blank(self, features):
        """True when a peak is not above the last electrode test's blank limit."""
        from pi5.electrode_check import load_blank
        blank = load_blank(config.BIOSENSOR_BLANK_PATH)
        return bool(blank and features.get("peak_height_ua", 0) <= blank.get("limit_ua", 0))

    def leaf_cover(self, rgb_img):
        """(plant share, leaf-green share) of the frame, or (None, None) when it
        cannot be judged (no frame, or a simulated camera)."""
        if rgb_img is None or not self.rgb_cam or getattr(self.rgb_cam, "mock", True):
            return None, None
        from pi5.ai.leaf_features import leaf_features
        f = leaf_features(rgb_img)
        return float(f[0]), float(f[0] * f[1])          # plant_cover, green_share x cover

    def _log_to_file(self, result, ts):
        """Append the scan to config.SCAN_LOG (one JSON object per line).

        This is the training record of the scanner's own captures: the image
        files, every model output and the biosensor readings with their
        curves. scripts/pull_scans.sh copies it to the PC; once a scan's
        plant is confirmed (labelled), training/train_nir_device.py and
        training/calibrate_biosensor.py --device learn from it.
        """
        rec = {"scan_id": result["scan_id"], "time": ts,
               "rgb_path": result.get("rgb_path"), "nir_path": result.get("nir_path"),
               "ndvi": result.get("ndvi"), "rgb": result.get("rgb"), "nir": result.get("nir"),
               "biosensor": result.get("biosensor"),
               "fused": result.get("fused"), "mock": result.get("mock"),
               "degraded": result.get("degraded"), "battery_v": result.get("battery_v"),
               "plant_cover": result.get("plant_cover"), "leaf_green": result.get("leaf_green"),
               "no_leaf": result.get("no_leaf", False),
               "electrode_test": result.get("electrode_test")}
        try:
            os.makedirs(os.path.dirname(config.SCAN_LOG) or ".", exist_ok=True)
            with open(config.SCAN_LOG, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, default=str) + "\n")
        except Exception as exc:  # noqa: BLE001 - a full disk must not stop the scan
            print(f"[main] scan log write failed: {exc}")

    def _log_to_db(self, result, session_notes):
        """Write a scan to every table: session, images, biosensor, fusion."""
        if not self._session_factory:
            print("[main] db unavailable, skipping persistence")
            return
        try:
            with self._session_factory() as sess:
                session = db_pkg.ScanSession(location_notes=session_notes)
                sess.add(session)
                sess.flush()  # assign session.id

                rgb = result.get("rgb") or {}
                nir = result.get("nir") or {}
                if result.get("rgb_path") or rgb:
                    sess.add(db_pkg.RGBScan(
                        session_id=session.id, image_path=result.get("rgb_path"),
                        prediction=rgb.get("prediction"),
                        confidence=rgb.get("confidence"),
                        processing_time_ms=rgb.get("processing_time_ms")))
                if result.get("nir_path") or nir:
                    sess.add(db_pkg.NIRScan(
                        session_id=session.id, image_path=result.get("nir_path"),
                        ndvi_value=result.get("ndvi"),
                        prediction=nir.get("prediction"),
                        confidence=nir.get("confidence"),
                        processing_time_ms=nir.get("processing_time_ms")))
                for r in result.get("biosensor") or []:
                    sess.add(db_pkg.BiosensorReading(
                        session_id=session.id,
                        analyte=r.get("analyte"),
                        status=r.get("status"),
                        features=r.get("features"),
                        dpv_peak_current_ua=r.get("peak_current_ua"),
                        dpv_peak_voltage_v=r.get("peak_voltage_v"),
                        re_voltage_v=r.get("re_voltage_v"),
                        raw_adc_values={"curve": r.get("raw_json"),
                                        "mock": bool(r.get("mock"))}))

                fused = result.get("fused", {})
                bio = result.get("biosensor_result") or {}
                sess.add(db_pkg.FusedDiagnosis(
                    session_id=session.id,
                    rgb_prediction=rgb.get("prediction"),
                    rgb_confidence=rgb.get("confidence"),
                    nir_prediction=nir.get("prediction"),
                    nir_confidence=nir.get("confidence"),
                    biosensor_signal=bio.get("confidence"),
                    final_diagnosis=fused.get("final_diagnosis"),
                    final_confidence=fused.get("final_confidence"),
                    mock=bool(result.get("mock")),
                    degraded=",".join(result.get("degraded") or []) or None,
                    recommendation=result.get("advice"),
                ))
                if result.get("battery_v") is not None:
                    sess.add(db_pkg.SystemLog(
                        battery_voltage_v=result["battery_v"],
                        uptime_seconds=time.time() - self._start_time))
            print(f"[main] logged scan {result['scan_id']} to db")
        except Exception as exc:
            print(f"[main] db logging failed: {exc}")

    # -- event loop ----------------------------------------------------------

    def show_menu(self, poll=True):
        """MENU button: battery, biosensor mode and subsystem state."""
        if not self.lcd:
            return
        if poll:
            self.poll_battery(force=True)
        mode = " + ".join(config.ANALYTES[a]["label"] for a in self.analytes)
        calibrated = bool(self.bio_clf and self.bio_clf.calibrated)
        self.lcd.show_status({
            "battery": self.battery.text() if self.battery_v else "unknown",
            "biosensor": mode + ("" if calibrated else " (not calibrated)"),
            "subsystems": "all OK" if not self.degraded else f"{len(self.degraded)} degraded",
            # Where the phone opens the field update page (pi5/updater.py).
            "update page": update_address(),
        })

    # -- live camera preview -------------------------------------------------

    def preview_available(self):
        """A real RGB camera and a real screen to show it on."""
        return bool(config.PREVIEW_ENABLED and self.lcd and self.rgb_cam
                    and not getattr(self.rgb_cam, "mock", True)
                    and not getattr(self.lcd, "mock", True)
                    and getattr(self.lcd, "target", "") == "esp32")

    def noir_preview_available(self):
        """The NoIR camera live on the TFT, for showing what it sees."""
        return bool(self.preview_available() and self.nir_cam
                    and not getattr(self.nir_cam, "mock", True))

    def preview_frame(self, noir=False):
        """Push one camera frame to the TFT. Backs off for 2 s after a failure."""
        now = time.monotonic()
        if now < self._preview_fail_until:
            return False
        try:
            mode = " + ".join(config.ANALYTES[a]["label"] for a in self.analytes)
            if noir:
                frame, caption = self.nir_cam.capture(), "NoIR  (NEAR-INFRARED)"
            else:
                frame, caption = self.rgb_cam.capture(), f"LIVE  SCAN={mode}"
            ok = self.lcd.show_image(frame, caption)
        except Exception as exc:
            print(f"[main] preview frame failed: {type(exc).__name__}: {exc}")
            ok = False
        if not ok:
            self._preview_fail_until = now + 2.0
        return ok

    def menu_order(self):
        """The screens NEXT / BACK step through, in order.

        Result and advice only once there is a scan, the previews only with a
        real camera, the electrode test only with a real ESP32, shut down only
        when a shutdown command is configured.
        """
        order = (["preview"] if self.preview_available() else []) + \
                (["noir"] if self.noir_preview_available() else []) + ["status"]
        if self.last_result:
            order += ["result", "advice"]
        order += ["mode"]
        if self.uart and not getattr(self.uart, "mock", True):
            order += ["electrode"]
        if config.SHUTDOWN_COMMAND:
            order += ["shutdown"]
        return order

    def menu_next(self, step=1):
        """NEXT (step 1) or BACK (step -1) through menu_order(), wrapping round."""
        order = self.menu_order()
        i = order.index(self.screen) if self.screen in order else 0
        self.screen = order[(i + step) % len(order)]
        self.show_screen()

    def show_screen(self):
        r = self.last_result or {}
        if self.screen == "mode":
            if self.lcd:
                mode = " + ".join(config.ANALYTES[a]["label"] for a in self.analytes)
                self.lcd.show_status({"biosensor measures": mode,
                                      "press OK": "to change it"})
        elif self.screen == "electrode":
            if self.lcd:
                self.lcd.show_warning(
                    "ELECTRODE TEST?",
                    "Probe dry or in clean water. START = 3 test sweeps (about 1 min). "
                    "CANCEL = go back.")
        elif self.screen == "shutdown":
            if self.lcd:
                self.lcd.show_warning(
                    "SHUT DOWN?",
                    "YES = shut down the scanner. CANCEL = go back.")
        elif self.screen == "advice":
            if self.lcd:
                self.lcd.show_advice(r.get("advice"), mock=bool(r.get("mock")))
        elif self.screen == "result":
            fused = r.get("fused", {})
            if self.lcd:
                self.lcd.show_result(fused.get("final_diagnosis", "unknown"),
                                     float(fused.get("final_confidence", 0.0)),
                                     mock=bool(r.get("mock")))
        elif self.screen == "status":
            self.show_menu()
        # preview / noir: run_forever() pushes the frames
        self.update_keys()

    # What the three buttons say on each screen (left, middle, right). The
    # middle (red) button is the action; the yellow ones move.
    KEY_LABELS = {"electrode": ("< CANCEL", "START", "NEXT >"),
                  "shutdown": ("< CANCEL", "YES", "NEXT >"),
                  "mode": ("< BACK", "CHANGE", "NEXT >")}

    def update_keys(self):
        if self.lcd and hasattr(self.lcd, "set_keys"):
            self.lcd.set_keys(*self.KEY_LABELS.get(self.screen, ("< BACK", "SCAN", "NEXT >")))

    def shutdown(self):
        """Power the Pi off cleanly. Returns False if the command failed.

        The ESP32 stays powered and keeps the last screen, so the message
        below is what the operator reads while the Pi halts.
        """
        import shlex
        import subprocess
        print("[main] shutdown requested from the MENU")
        if self.lcd:
            self.lcd.show_warning(
                "SHUTTING DOWN",
                "Do not switch off yet. Wait for SAFE TO SWITCH OFF "
                "(about 15 s).")
        self.close()                       # cameras and UART released first
        try:
            subprocess.run(shlex.split(config.SHUTDOWN_COMMAND),
                           check=True, timeout=20)
            return True
        except Exception as exc:  # noqa: BLE001
            print(f"[main] shutdown failed: {exc}")
            return False

    def handle_button(self, button):
        """Three buttons by position: left = BACK, middle (red) = OK, right = NEXT.

        Which button id sits where is config.BUTTON_LAYOUT. OK means SCAN on the
        normal screens, YES / START / CHANGE on the question and setting screens.
        """
        role = config.BUTTON_ROLES.get(button)
        if role == "next":
            self.menu_next(1)
            return
        if role == "back":
            if self.screen in ("shutdown", "electrode"):      # cancel the question
                self.screen = "status"
                self.show_screen()
            else:
                self.menu_next(-1)
            return
        if role != "ok":
            return
        if self.screen == "shutdown":
            # Only OK on this screen powers off; a scan never starts here.
            if self.shutdown():
                raise SystemExit(0)
            # The command failed; the UART is closed, so restart the
            # service rather than carry on half shut down.
            raise SystemExit(1)
        if self.screen == "electrode":
            self.run_electrode_test()
            self.update_keys()
            return
        if self.screen == "mode":
            self.mode_index = (self.mode_index + 1) % len(config.ANALYTE_MODES)
            print("[main] biosensor mode: "
                  + " + ".join(config.ANALYTES[a]["label"] for a in self.analytes))
            self.show_screen()
            return
        res = self.run_scan()
        fused = res.get("fused", {})
        print(f"[main] result: {fused.get('final_diagnosis')} "
              f"({fused.get('final_confidence', 0.0):.1%})")
        self.update_keys()

    def run_forever(self, poll_interval=0.2):
        """Block waiting for button events over UART."""
        if not self.uart:
            print("[main] no UART -> cannot listen for buttons")
            return
        print("[main] entering event loop (Ctrl-C to exit)")
        self.poll_battery(force=True)
        if self.preview_available():
            # Home screen is what the RGB camera sees, so the operator can aim.
            self.screen = "preview"
            print("[main] live camera preview on the TFT (NEXT for status)")
        elif self.lcd:
            self.show_menu()
        self.update_keys()
        try:
            while True:
                previewing = self.screen in ("preview", "noir")
                # While previewing, look for buttons briefly between frames
                # instead of blocking for the whole poll interval.
                event = self.uart.read_event(timeout=0.01 if previewing else poll_interval)
                if event.get("type") == "button":
                    print(f"[main] button {event.get('button')} pressed")
                    self.handle_button(event.get("button"))
                elif previewing:
                    self.preview_frame(noir=self.screen == "noir")
                before = self.battery.text()
                self.poll_battery()
                # The STATUS screen follows the battery while it is open
                # (draining in use, rising on the charger).
                if self.screen == "status" and self.battery.text() != before:
                    self.show_menu(poll=False)
        except KeyboardInterrupt:
            print("\n[main] shutting down")
        finally:
            self.close()

    def close(self):
        for obj in (self.rgb_cam, self.nir_cam, self.uart):
            if obj and hasattr(obj, "close"):
                try:
                    obj.close()
                except Exception:
                    pass


def _print_result(result):
    fused = result.get("fused", {})
    print("-" * 50)
    print(f"Scan ID     : {result['scan_id']}")
    print(f"Diagnosis   : {fused.get('final_diagnosis')}")
    print(f"Confidence  : {float(fused.get('final_confidence', 0.0)):.1%}")
    print(f"Fused from  : {', '.join(fused.get('modalities', [])) or '-'}")
    print(f"NDVI (mean) : {result.get('ndvi')}")
    for r in result.get("biosensor") or []:
        f = r.get("features") or {}
        print(f"Biosensor   : {r.get('analyte')} {r.get('status')} "
              f"peak {f.get('peak_height_ua', '-')} uA")
    advice = result.get("advice")
    if advice:
        draft = "" if advice.get("reviewed") else "  (draft, not yet reviewed)"
        print(f"What to do  : {advice['title']}{draft}")
        for i, a in enumerate(advice["actions"], 1):
            print(f"   {i}. {a}")
    if result.get("mock"):
        print("-" * 50)
        print("*** SIMULATED RESULT -- NOT A REAL MEASUREMENT ***")
    if result.get("degraded"):
        print(f"Degraded    : {', '.join(result['degraded'])}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Rice disease handheld scanner")
    parser.add_argument("--once", action="store_true",
                        help="run one scan and exit instead of waiting for buttons")
    parser.add_argument("--db", action="store_true",
                        help="with --once: also log the scan to the database")
    args = parser.parse_args(argv)

    if args.once:
        scanner = RiceScanner(use_db=args.db)
        _print_result(scanner.run_scan(session_notes="--once run"))
        scanner.close()
        return
    RiceScanner(use_db=True).run_forever()


if __name__ == "__main__":
    main()
