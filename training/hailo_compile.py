"""Compile the scanner's ONNX model into a Hailo-8 HEF (Dataflow Compiler, Python API).

Runs where the Hailo Dataflow Compiler (DFC) is installed: Ubuntu x86_64,
here the PC's WSL Ubuntu (scripts/hailo_setup_wsl.sh installs it, and
scripts/hailo_compile.sh runs this). Not on the Pi: the Pi only RUNS the HEF.

    python training/hailo_compile.py                       # defaults below
    python training/hailo_compile.py --onnx pi5/models/rgb_model.onnx \
        --calib training/models/hailo_calib.npy --out pi5/models/rgb_model.hef

Steps: parse the ONNX (input fixed to 1x3x224x224), quantise to 8 bit with
the calibration images, check the quantised model against the ONNX on those
images (top-1 agreement), compile, write the HEF and its .classes.json.

Input contract (same as the CPU path): the Pi feeds the HEF the SAME
normalised float image it feeds the ONNX model, only as NHWC
(pi5/ai/model_loader._load_hef); HailoRT quantises it on the host. So the
calibration set is normalised NHWC float32 (training/train_farm.py
--export writes it; --make-calib below makes one from a folder of photos).

The HEF must be compiled with the DFC release that matches the Pi's HailoRT
(`hailortcli --version` on the Pi; same Hailo Software Suite release), or
the Pi refuses to load it.
"""

import argparse
import json
import os
import shutil
import sys
import tempfile

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
HW_ARCH = os.getenv("HAILO_ARCH", "hailo8")     # the handheld has a Hailo-8 (not 8L)
MIN_AGREEMENT = 0.90                            # quantised vs float top-1 agreement


def single_file_onnx(path, workdir):
    """Copy of the model with external weights (.onnx.data) folded in."""
    import onnx

    model = onnx.load(path)                      # loads .onnx.data from the same folder
    # torch's dynamo exporter leaves out Conv "kernel_shape" (optional in ONNX: it
    # follows from the weights). The Hailo parser needs it, so write it in.
    weights = {t.name: t.dims for t in model.graph.initializer}
    for node in model.graph.node:
        if node.op_type == "Conv" and not any(a.name == "kernel_shape" for a in node.attribute):
            dims = weights.get(node.input[1])
            if dims is not None:
                node.attribute.append(onnx.helper.make_attribute("kernel_shape", list(dims[2:])))
    # Fix the batch dimension to 1 (the Pi classifies one photo at a time).
    for v in list(model.graph.input) + list(model.graph.output):
        d0 = v.type.tensor_type.shape.dim[0]
        d0.ClearField("dim_param")
        d0.dim_value = 1
    out = os.path.join(workdir, "model.onnx")
    onnx.save_model(model, out, save_as_external_data=False)
    return out


def make_calib(photo_dir, n, out):
    """Normalised NHWC calibration images from a folder (recursive) of photos."""
    from PIL import Image

    mean = np.array([0.485, 0.456, 0.406], np.float32)
    std = np.array([0.229, 0.224, 0.225], np.float32)
    files = sorted(os.path.join(r, f) for r, _, fs in os.walk(photo_dir) for f in fs
                   if f.lower().endswith((".jpg", ".jpeg", ".png")))
    rng = np.random.default_rng(42)
    files = [files[i] for i in rng.permutation(len(files))[:n]]
    if not files:
        raise SystemExit(f"no photos in {photo_dir}")
    arr = np.stack([(np.asarray(Image.open(f).convert("RGB").resize((224, 224), Image.BILINEAR),
                                np.float32) / 255.0 - mean) / std for f in files])
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    np.save(out, arr.astype(np.float32))
    print(f"[calib] {arr.shape} from {photo_dir} -> {out}")


def float_logits(onnx_path, nhwc):
    import onnxruntime as ort

    sess = ort.InferenceSession(onnx_path, providers=["CPUExecutionProvider"])
    name = sess.get_inputs()[0].name
    return np.concatenate([sess.run(None, {name: x[None].transpose(0, 3, 1, 2)})[0]
                           for x in nhwc])


def compile_hef(onnx_path, calib_path, out, opt_level, check_count):
    try:
        from hailo_sdk_client import ClientRunner, InferenceContext
    except ImportError:
        raise SystemExit("Hailo Dataflow Compiler not installed in this Python. "
                         "Run scripts/hailo_setup_wsl.sh <dfc .whl> first.")

    calib = np.load(calib_path).astype(np.float32)
    if calib.ndim != 4 or calib.shape[1:] != (224, 224, 3):
        raise SystemExit(f"calibration set must be N x 224 x 224 x 3, got {calib.shape}")
    print(f"[hailo] arch {HW_ARCH}, calibration {calib.shape}, optimisation level {opt_level}")

    work = tempfile.mkdtemp(prefix="hailo_")
    try:
        flat = single_file_onnx(onnx_path, work)
        runner = ClientRunner(hw_arch=HW_ARCH)
        runner.translate_onnx_model(flat, "rgb_model", start_node_names=["input"],
                                    end_node_names=["logits"],
                                    net_input_shapes={"input": [1, 3, 224, 224]})
        # Low optimisation/compression by default: the PC has no GPU and WSL little
        # memory. Raise --opt-level (1-4) on a bigger machine if agreement is low.
        runner.load_model_script(
            f"model_optimization_flavor(optimization_level={opt_level}, compression_level=0)\n")
        runner.optimize(calib)

        sample = calib[:check_count]
        ref = float_logits(onnx_path, sample).argmax(1)
        with runner.infer_context(InferenceContext.SDK_QUANTIZED) as ctx:
            q = np.asarray(runner.infer(ctx, sample)).reshape(len(sample), -1).argmax(1)
        agree = float((q == ref).mean())
        print(f"[hailo] quantised vs float top-1 agreement: {agree:.3f} on {len(sample)} images")
        if agree < MIN_AGREEMENT:
            raise SystemExit(f"agreement {agree:.3f} < {MIN_AGREEMENT}: HEF NOT written. Try "
                             f"--opt-level 2 or a larger, more varied calibration set.")

        hef = runner.compile()
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        with open(out, "wb") as f:
            f.write(hef)
        runner.save_har(os.path.splitext(out)[0] + ".har")
    finally:
        shutil.rmtree(work, ignore_errors=True)

    side = os.path.splitext(onnx_path)[0] + ".classes.json"
    if os.path.isfile(side):
        shutil.copyfile(side, os.path.splitext(out)[0] + ".classes.json")
    with open(os.path.splitext(out)[0] + ".hailo.json", "w", encoding="utf-8") as f:
        json.dump({"source_onnx": os.path.basename(onnx_path), "hw_arch": HW_ARCH,
                   "optimization_level": opt_level, "calibration_images": int(len(calib)),
                   "quantized_top1_agreement": round(agree, 4)}, f, indent=2)
    print(f"[hailo] HEF written: {out} ({os.path.getsize(out):,} bytes)")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--onnx", default=os.path.join(ROOT, "pi5", "models", "rgb_model.onnx"))
    ap.add_argument("--calib", default=os.path.join(HERE, "models", "hailo_calib.npy"))
    ap.add_argument("--out", default=os.path.join(ROOT, "pi5", "models", "rgb_model.hef"))
    ap.add_argument("--opt-level", type=int, default=0)
    ap.add_argument("--check-count", type=int, default=64)
    ap.add_argument("--make-calib", metavar="PHOTO_DIR",
                    help="first build --calib from this folder of photos")
    ap.add_argument("--calib-count", type=int, default=256)
    a = ap.parse_args()

    if a.make_calib:
        make_calib(a.make_calib, a.calib_count, a.calib)
    if not os.path.isfile(a.calib):
        raise SystemExit(f"no calibration set at {a.calib}: run training/train_farm.py "
                         f"--export, or pass --make-calib <photo folder>")
    if not os.path.isfile(a.onnx):
        raise SystemExit(f"no ONNX model at {a.onnx}")
    compile_hef(a.onnx, a.calib, a.out, a.opt_level, a.check_count)


if __name__ == "__main__":
    sys.exit(main())
