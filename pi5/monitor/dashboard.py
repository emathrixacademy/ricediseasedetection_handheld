"""Flask dashboard exposing live system stats for the handheld scanner."""

from flask import Flask, jsonify, render_template

from .system_stats import get_stats

try:
    from config import DASHBOARD_HOST, DASHBOARD_PORT
except ImportError:  # pragma: no cover
    from pi5.config import DASHBOARD_HOST, DASHBOARD_PORT


app = Flask(__name__)

# In-memory runtime state updated by the scanning pipeline. Kept simple here;
# a real deployment would read the latest values from the database.
runtime_state = {
    "scan_count": 0,
    "last_diagnosis": "n/a",
    "last_inference_time_ms": None,
    "battery_voltage_v": None,
    # Provenance of the last scan, mirrored from RiceScanner.run_scan().
    "last_scan_mock": False,
    "degraded": [],
}


def _current_stats():
    stats = get_stats(
        battery_voltage_v=runtime_state["battery_voltage_v"],
        inference_time_ms=runtime_state["last_inference_time_ms"],
    )
    stats["scan_count"] = runtime_state["scan_count"]
    stats["last_diagnosis"] = runtime_state["last_diagnosis"]

    # A simulated scan taints the whole panel, not just the telemetry tiles.
    stats["degraded"] = list(runtime_state["degraded"])
    if runtime_state["last_scan_mock"]:
        stats["sources"]["last_diagnosis"] = "mock"
        stats["mock"] = True
    return stats


def update_from_scan(result):
    """Mirror a RiceScanner result into the dashboard's runtime state."""
    runtime_state["scan_count"] += 1
    fused = result.get("fused") or {}
    runtime_state["last_diagnosis"] = fused.get("final_diagnosis", "unknown")
    runtime_state["last_scan_mock"] = bool(result.get("mock"))
    runtime_state["degraded"] = list(result.get("degraded") or [])


@app.route("/")
def index():
    return render_template("index.html", stats=_current_stats())


@app.route("/api/stats")
def api_stats():
    return jsonify(_current_stats())


if __name__ == "__main__":
    # Never debug=True by default: the dashboard listens on 0.0.0.0, and the
    # Werkzeug debugger lets anyone on the same WiFi run code on the Pi (its
    # PIN is printed to the journal). DASHBOARD_DEBUG=1 for bench work only.
    import os
    app.run(host=DASHBOARD_HOST, port=DASHBOARD_PORT,
            debug=os.getenv("DASHBOARD_DEBUG", "0") == "1")
