"""Extract the public datasets' photos from their Hugging Face parquet files.

    python training/extract_public.py

Writes <PUBLIC>/<source>/images/<scanner class>/<name> for every class that
sample_tests.SOURCES[source]["classes_used"] maps, skipping files already
there. Classes that are not mapped (not found in the Philippines, or not
visible to the scanner's camera) are not extracted.
"""

import glob
import json
import os
import sys

import pyarrow.parquet as pq

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import sample_tests as st  # noqa: E402


def label_names(path):
    md = pq.read_schema(path).metadata or {}
    hf = json.loads(md.get(b"huggingface", b"{}"))
    return hf["info"]["features"]["label"]["names"]


def extract(source):
    files = sorted(glob.glob(os.path.join(st.PUBLIC, source, "*.parquet")))
    if not files:
        return
    names = label_names(files[0])
    mapping = st.SOURCES[source]["classes_used"]
    counts = {}
    for f in files:
        t = pq.read_table(f)
        for k, row in enumerate(t.to_pylist()):
            cls = mapping.get(names[row["label"]])
            if not cls:
                continue
            d = os.path.join(st.PUBLIC, source, "images", cls)
            os.makedirs(d, exist_ok=True)
            img = row["image"]
            base = os.path.basename(img.get("path") or "") or f"{os.path.basename(f)}_{k}.jpg"
            dst = os.path.join(d, base)
            if not os.path.exists(dst):
                with open(dst, "wb") as fh:
                    fh.write(img["bytes"])
            counts[cls] = counts.get(cls, 0) + 1
    print(f"[extract] {source}: {counts}", flush=True)


if __name__ == "__main__":
    for s in st.SOURCES:
        extract(s)
