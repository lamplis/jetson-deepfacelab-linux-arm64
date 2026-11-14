#!/usr/bin/env python3
"""Copy hand-segmented faces into workspace/data_xseg.

Jessica Alba goes to src. Charity Crawford goes to dst. Source folders are
never modified. A second run copies nothing that is already there.
"""
import hashlib
import os
import shutil
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DFL_SRC = Path(os.environ.get("DFL_SRC", ROOT / "_internal" / "DeepFaceLab"))
WORKSPACE = Path(os.environ.get("DFL_WORKSPACE", ROOT / "workspace"))
if str(DFL_SRC) not in sys.path:
    sys.path.insert(0, str(DFL_SRC))

from DFLIMG import DFLIMG
from mainscripts.XSegUtil import manual_polys

FACE_SETS = Path.home() / "Workspace/DeepFake/FACE_SETS"
WHOLE_FOLDERS = (
    (FACE_SETS / "JESSICA ALBA" / "aligned_xseg", "src", "jessica-xseg"),
    (FACE_SETS / "CHARITY CRAWFORD" / "aligned_iknowtg_xseg", "dst", "charity-iknowtg"),
    (FACE_SETS / "CHARITY CRAWFORD" / "aligned_vixen_xseg", "dst", "charity-vixen"),
)
WORKSPACE_FOLDERS = (
    (WORKSPACE / "data_src" / "aligned", "src", "workspace-src"),
    (WORKSPACE / "data_dst" / "aligned", "dst", "workspace-dst-aligned"),
    (WORKSPACE / "data_dst" / "aligned_failed", "dst", "workspace-dst-failed"),
    (WORKSPACE / "data_dst" / "aligned_failed_manual", "dst", "workspace-dst-manual"),
)
OUTPUT = WORKSPACE / "data_xseg"


def jpeg_paths(folder):
    paths = []
    for path in folder.iterdir():
        if path.is_file() and path.suffix.lower() == ".jpg":
            paths.append(path)
    return sorted(paths)


def file_md5(path):
    digest = hashlib.md5()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def has_polygons(path):
    dflimg = DFLIMG.load(path)
    if dflimg is None or not dflimg.has_data() or not dflimg.has_seg_ie_polys():
        return False
    return dflimg.get_seg_ie_polys().get_pts_count() != 0


def is_hand(path):
    dflimg = DFLIMG.load(path)
    return bool(manual_polys(dflimg))


def selected_faces(skipped):
    """Yield (source, side, origin). Record whole-folder faces with no polygons."""
    for folder, side, origin in WHOLE_FOLDERS:
        for path in jpeg_paths(folder):
            if not has_polygons(path):
                skipped.append((path, side, origin, "no-polygons"))
                continue
            yield path, side, origin
    for folder, side, origin in WORKSPACE_FOLDERS:
        for path in jpeg_paths(folder):
            if is_hand(path):
                yield path, side, origin


def copy_one(source, side, origin, seen_md5):
    """Copy one face. Return (dest_name, md5, status)."""
    dest_name = f"{origin}__{source.name}"
    dest = OUTPUT / side / dest_name
    digest = file_md5(source)
    if digest in seen_md5:
        return dest_name, digest, "duplicate"
    if dest.exists():
        if file_md5(dest) == digest:
            seen_md5.add(digest)
            return dest_name, digest, "already-there"
        return dest_name, digest, "name-clash"
    shutil.copy2(source, dest)
    seen_md5.add(digest)
    return dest_name, digest, "copied"


def main(argv):
    del argv
    missing = [FACE_SETS] if not FACE_SETS.is_dir() else []
    missing.extend(folder for folder, _side, _origin in WHOLE_FOLDERS + WORKSPACE_FOLDERS if not folder.is_dir())
    if missing:
        for folder in missing:
            print(f"{folder} not found.", file=sys.stderr, flush=True)
        return 1

    (OUTPUT / "src").mkdir(parents=True, exist_ok=True)
    (OUTPUT / "dst").mkdir(parents=True, exist_ok=True)

    rows = []
    skipped = []
    seen_md5 = set()
    origin_counts = Counter()
    status_counts = Counter()
    for source, side, origin in selected_faces(skipped):
        dest_name, digest, status = copy_one(source, side, origin, seen_md5)
        rows.append((str(source), side, dest_name, digest, status))
        origin_counts[origin] += 1
        status_counts[status] += 1
        print(f"{status} {side} {dest_name}", flush=True)
    for source, side, origin, status in skipped:
        rows.append((str(source), side, "", "", status))
        origin_counts[origin] += 1
        status_counts[status] += 1
        print(f"{status} {side} {source.name}", flush=True)

    manifest = OUTPUT / "manifest.tsv"
    lines = ["source\tside\tdest_name\tmd5\tstatus"]
    lines.extend("\t".join(row) for row in rows)
    manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")

    for origin in sorted(origin_counts):
        print(f"{origin} {origin_counts[origin]}", flush=True)
    for status in sorted(status_counts):
        print(f"{status} {status_counts[status]}", flush=True)
    print(manifest, flush=True)
    if not jpeg_paths(OUTPUT / "src") or not jpeg_paths(OUTPUT / "dst"):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
