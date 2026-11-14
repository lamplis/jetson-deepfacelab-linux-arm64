#!/usr/bin/env python3
"""Copy reviewed XSeg polygons from data_xseg back onto the original files.

Each remaining JPEG is written only to the path recorded in manifest.tsv, and
only when the JPEG image bytes (everything except the APP15 metadata) still
match. A same-named file from another origin is never selected. Files in
dst_trash are left alone, and so are their originals.
"""
import os
import shutil
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DFL_SRC = Path(os.environ.get("DFL_SRC", ROOT / "_internal" / "DeepFaceLab"))
WORKSPACE = Path(os.environ.get("DFL_WORKSPACE", ROOT / "workspace"))
if str(DFL_SRC) not in sys.path:
    sys.path.insert(0, str(DFL_SRC))

from DFLIMG.DFLJPG import DFLJPG

DATASET = WORKSPACE / "data_xseg"
MANIFEST = DATASET / "manifest.tsv"
REPORT = DATASET / "restore-report.txt"
BAD_STATUSES = ("different-photo", "unreadable", "unknown", "missing-source")


def editor_running():
    proc = subprocess.run(
        ["pgrep", "-f", "[m]ain.py xseg editor"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return proc.returncode == 0


def jpeg_paths(folder):
    paths = []
    if not folder.is_dir():
        return paths
    for path in folder.iterdir():
        if path.is_file() and path.suffix.lower() == ".jpg":
            paths.append(path)
    return sorted(paths)


def image_payload(path):
    """JPEG image bytes without the APP15 polygon metadata. None when the file does not load."""
    loaded = DFLJPG.load(str(path))
    if loaded is None:
        return None
    parts = []
    for chunk in loaded.chunks:
        if chunk["name"] == "APP15":
            continue
        data = chunk["data"]
        extra = chunk["ex_data"]
        if data is not None:
            parts.append(data)
        if extra is not None:
            parts.append(extra)
    return b"".join(parts)


def load_manifest(path):
    """Return dest_name -> source. Raise ValueError when a dest_name is repeated."""
    sources = defaultdict(list)
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("source\t"):
            continue
        source, _side, dest_name, _md5, _status = line.split("\t")
        if not dest_name:
            continue
        sources[dest_name].append(source)
    repeated = [name for name, paths in sources.items() if len(paths) > 1]
    if repeated:
        raise ValueError("manifest dest_name repeated: " + ", ".join(sorted(repeated)))
    return {name: paths[0] for name, paths in sources.items()}


def restore_one(dataset_path, source_path):
    """Copy dataset_path onto source_path when the image bytes match. Return the status."""
    dataset_payload = image_payload(dataset_path)
    source_payload = image_payload(source_path)
    if dataset_payload is None or source_payload is None:
        return "unreadable"
    if dataset_payload != source_payload:
        return "different-photo"
    shutil.copy2(dataset_path, source_path)
    return "updated"


def main(argv):
    del argv
    if editor_running():
        print("An XSeg editor is open. Close it before copying. Nothing written.", file=sys.stderr, flush=True)
        return 1
    if not MANIFEST.is_file():
        print(f"{MANIFEST} not found.", file=sys.stderr, flush=True)
        return 1
    try:
        sources = load_manifest(MANIFEST)
    except ValueError as exc:
        print(str(exc), file=sys.stderr, flush=True)
        return 1

    remaining = jpeg_paths(DATASET / "src") + jpeg_paths(DATASET / "dst")
    counts = Counter()
    lines = []
    for dataset_path in remaining:
        source = sources.get(dataset_path.name)
        if source is None:
            status = "unknown"
            source_path = ""
        else:
            source_path = Path(source)
            if not source_path.is_file():
                status = "missing-source"
            else:
                status = restore_one(dataset_path, source_path)
        counts[status] += 1
        lines.append(f"{dataset_path.name} {status} {source_path if source is not None else ''}".rstrip())
        print(f"{dataset_path.name} {status}", flush=True)

    REPORT.write_text(("\n".join(lines) + "\n") if lines else "", encoding="utf-8")
    for status in sorted(counts):
        print(f"{status} {counts[status]}", flush=True)
    print(REPORT, flush=True)
    if not remaining or any(counts[status] for status in BAD_STATUSES):
        return 1
    if counts["updated"] != len(remaining):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
