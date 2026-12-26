#!/usr/bin/env python3
"""Move aligned_review faces whose stored landmarks disagree with masked 2DFAN.

The blacked-out image used as the FAN input is not saved. A moved JPEG keeps
its pixels, landmarks, and polygons. Files already in the output folder are
left there.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DFL_SRC = Path(os.environ.get("DFL_SRC", ROOT / "_internal" / "DeepFaceLab"))
DFL_WORKSPACE = Path(os.environ.get("DFL_WORKSPACE", ROOT / "workspace"))
if str(DFL_SRC) not in sys.path:
    sys.path.insert(0, str(DFL_SRC))

from DFLIMG import DFLIMG
from core.cv2ex import cv2_imread
from core.leras import nn
from facelib.FaceParser import FACE_PART_CLASSES, MOUTH_CLASS, FaceParser
from facelib.FANExtractor import FANExtractor

# Cuts from a 40-face sample of data_dst/aligned_review (mean max 18.8,
# jaw max 34.6, single-point max 70.5, hits min 49).
HITS_MAX = 30
MEAN_SHIFT_MIN = 22.0
JAW_SHIFT_MIN = 42.0
EYE_SHIFT_MIN = 22.0
MAX_SHIFT_MIN = 80.0
JAW_SLICE = slice(0, 17)
EYE_SLICE = slice(36, 48)


class FanCheckError(Exception):
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


def main_face_mask(parsing, landmarks):
    classes = list(FACE_PART_CLASSES) + [MOUTH_CLASS]
    face = np.isin(parsing, classes).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(face, connectivity=8)
    height, width = labels.shape
    best_label = None
    best_hits = -1
    best_area = -1
    for label in range(1, count):
        hits = 0
        for x, y in landmarks:
            xi = int(round(float(x)))
            yi = int(round(float(y)))
            if 0 <= xi < width and 0 <= yi < height and labels[yi, xi] == label:
                hits += 1
        area = int(stats[label, cv2.CC_STAT_AREA])
        if hits > best_hits or (hits == best_hits and area > best_area):
            best_hits = hits
            best_area = area
            best_label = label
    if best_label is None or best_hits <= 0:
        raise FanCheckError("no-face-component")
    return labels == best_label, best_label, best_hits


def component_rect(mask):
    ys, xs = np.where(mask)
    y0, y1 = int(ys.min()), int(ys.max())
    x0, x1 = int(xs.min()), int(xs.max())
    height, width = mask.shape
    extra_w = 0.20 * (x1 - x0 + 1)
    extra_h = 0.20 * (y1 - y0 + 1)
    left = max(0, int(round(x0 - extra_w / 2.0)))
    top = max(0, int(round(y0 - extra_h / 2.0)))
    right = min(width - 1, int(round(x1 + extra_w / 2.0)))
    bottom = min(height - 1, int(round(y1 + extra_h / 2.0)))
    return (left, top, right, bottom)


def run_masked_fan(parser, fan, image, landmarks):
    return masked_fan(fan, image, parser.predict_parsing(image), landmarks)


def masked_fan(fan, image, parsing, landmarks):
    mask, _label, hits = main_face_mask(parsing, landmarks)
    rect = component_rect(mask)
    masked = image.copy()
    masked[~mask] = 0
    extracted = fan.extract(masked, [rect], second_pass_extractor=None, is_bgr=True)
    if not extracted or extracted[0] is None:
        raise FanCheckError("fan-failed")
    points = np.asarray(extracted[0], np.float32)
    if points.shape != (68, 2):
        raise FanCheckError("fan-failed")
    return points, hits


def stored_landmarks(path):
    dflimg = DFLIMG.load(path)
    if dflimg is None or not dflimg.has_data():
        raise FanCheckError("bad-landmarks")
    raw = dflimg.get_dict().get("landmarks")
    if raw is None:
        raise FanCheckError("bad-landmarks")
    landmarks = np.asarray(raw, np.float32)
    if landmarks.shape != (68, 2):
        raise FanCheckError("bad-landmarks")
    return landmarks


def inconsistent_reason(stored, points, hits):
    dist = np.linalg.norm(np.asarray(points, np.float32) - np.asarray(stored, np.float32), axis=1)
    reasons = []
    if hits <= HITS_MAX:
        reasons.append("no-face-hits")
    if float(dist.mean()) >= MEAN_SHIFT_MIN:
        reasons.append("mean-shift")
    if float(dist[JAW_SLICE].mean()) >= JAW_SHIFT_MIN:
        reasons.append("jaw-shift")
    if float(dist[EYE_SLICE].mean()) >= EYE_SHIFT_MIN:
        reasons.append("eye-shift")
    if float(dist.max()) >= MAX_SHIFT_MIN:
        reasons.append("max-shift")
    if not reasons:
        return None
    return " ".join(reasons)


def shift_stats(stored, points, hits):
    dist = np.linalg.norm(np.asarray(points, np.float32) - np.asarray(stored, np.float32), axis=1)
    return {
        "hits": int(hits),
        "mean": float(dist.mean()),
        "max": float(dist.max()),
        "eye": float(dist[EYE_SLICE].mean()),
        "jaw": float(dist[JAW_SLICE].mean()),
    }


def trainer_running():
    proc = subprocess.run(
        ["pgrep", "-f", "[m]ain.py train"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return proc.returncode == 0


def jpeg_paths(folder):
    paths = []
    for path in folder.iterdir():
        if path.is_file() and path.suffix.lower() == ".jpg":
            paths.append(path)
    return sorted(paths)


def format_number(value, digits=None):
    if value is None:
        return "-"
    if digits is None:
        return str(int(value))
    return f"{value:.{digits}f}"


def format_row(row):
    return (
        f"{row['name']} hits {format_number(row['hits'])} "
        f"mean {format_number(row['mean'], 1)} max {format_number(row['max'], 1)} "
        f"eye {format_number(row['eye'], 1)} jaw {format_number(row['jaw'], 1)} "
        f"{row['reason']}"
    )


def empty_row(name, reason):
    return {
        "name": name,
        "hits": None,
        "mean": None,
        "max": None,
        "eye": None,
        "jaw": None,
        "reason": reason,
    }


def write_source_stems(path, moved_paths):
    stems = []
    seen = set()
    for moved in moved_paths:
        dflimg = DFLIMG.load(moved)
        if dflimg is None or not dflimg.has_data():
            print(f"{moved.name} has no source frame", flush=True)
            continue
        source = dflimg.get_source_filename()
        if not source:
            print(f"{moved.name} has no source frame", flush=True)
            continue
        stem = Path(source).stem
        if stem in seen:
            continue
        seen.add(stem)
        stems.append(stem)
    path.write_text("\n".join(stems) + ("\n" if stems else ""), encoding="utf-8")
    print(f"{len(stems)} source frames", flush=True)


def write_reasons(path, scanned, rows):
    lines = [
        f"# scanned {scanned} flagged {len(rows)}",
        (
            f"# hits<={HITS_MAX} mean>={MEAN_SHIFT_MIN:.0f} "
            f"jaw>={JAW_SHIFT_MIN:.0f} eye>={EYE_SHIFT_MIN:.0f} "
            f"max>={MAX_SHIFT_MIN:.0f}"
        ),
    ]
    lines.extend(format_row(row) for row in rows)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def check_image(parser, fan, path):
    landmarks = stored_landmarks(path)
    image = cv2_imread(str(path))
    if image is None:
        raise FanCheckError("unreadable")
    points, hits = run_masked_fan(parser, fan, image, landmarks)
    reason = inconsistent_reason(landmarks, points, hits)
    if reason is None:
        return None
    stats = shift_stats(landmarks, points, hits)
    stats["name"] = path.name
    stats["reason"] = reason
    return stats


def scan(side):
    input_dir = DFL_WORKSPACE / f"data_{side}" / "aligned_review"
    output_dir = DFL_WORKSPACE / f"data_{side}" / "aligned_fan_inconsistent"
    model_file = DFL_SRC / "model_face_parser" / "resnet34.onnx"

    if not input_dir.is_dir():
        print(f"{input_dir} not found.", flush=True)
        return 2
    images = jpeg_paths(input_dir)
    if not images:
        print(f"{input_dir} has no JPEG files.", flush=True)
        return 2
    if not model_file.is_file():
        print(f"{model_file} not found.", flush=True)
        return 1
    if trainer_running():
        print("A trainer is already running (main.py train). The scan is starting anyway.", flush=True)

    output_dir.mkdir(parents=True, exist_ok=True)
    reasons_path = output_dir / "reasons.txt"

    # FANExtractor.__init__ calls nn.initialize() and looks up DeviceConfig
    # before that name exists unless the main process started the env first.
    try:
        nn.initialize_main_env()
        nn.initialize(nn.DeviceConfig.BestGPU(), data_format="NHWC")
        parser = FaceParser(model_file)
        fan = FANExtractor(landmarks_3D=False)
    except Exception as exc:
        print(f"init failed: {type(exc).__name__}: {exc}", flush=True)
        return 1

    print(f"scanning {input_dir} -> {output_dir} ({len(images)} files)", flush=True)
    flagged = []
    for index, path in enumerate(images, start=1):
        try:
            row = check_image(parser, fan, path)
        except FanCheckError as exc:
            row = empty_row(path.name, exc.reason)
        except Exception as exc:
            print(f"{path.name} {type(exc).__name__}: {exc}", flush=True)
            row = empty_row(path.name, "fan-failed")
        if row is not None:
            dest = output_dir / path.name
            if dest.exists():
                print(f"{path.name} not moved, {dest.name} already exists", flush=True)
            else:
                shutil.move(str(path), str(dest))
                row["moved"] = dest
                flagged.append(row)
                print(format_row(row), flush=True)
            move_aligned_namesake(side, path.name)
        if index % 50 == 0 or index == len(images):
            print(f"scanned {index}/{len(images)} flagged {len(flagged)}", flush=True)

    def worst_first(row):
        if row["mean"] is None:
            return (0, 0.0)
        return (1, -row["mean"])

    flagged.sort(key=worst_first)
    write_reasons(reasons_path, len(images), flagged)
    write_source_stems(output_dir / "frames.txt", [row["moved"] for row in flagged if row.get("moved") is not None])
    print(f"flagged {len(flagged)} of {len(images)}", flush=True)
    print(reasons_path, flush=True)
    if not flagged:
        return 2
    return 0


def apply_segments(folder):
    """Write face-parser polygons and leave every JPEG in place."""
    folder = Path(folder)
    model_file = DFL_SRC / "model_face_parser" / "resnet34.onnx"
    if not folder.is_dir():
        print(f"{folder} not found.", flush=True)
        return 1
    images = jpeg_paths(folder)
    if not images:
        print(f"{folder} has no JPEG files.", flush=True)
        return 2
    if not model_file.is_file():
        print(f"{model_file} not found.", flush=True)
        return 1

    from mainscripts.XSegUtil import parsing_to_ie_polys
    parser = FaceParser(model_file)
    written = 0
    for index, path in enumerate(images, start=1):
        dflimg = DFLIMG.load(path)
        image = cv2_imread(str(path))
        if dflimg is None or not dflimg.has_data() or image is None:
            print(f"{path.name} skipped, unreadable", flush=True)
            continue
        raw = dflimg.get_dict().get("landmarks")
        landmarks = np.asarray(raw, np.float32) if raw is not None else None
        if landmarks is None or landmarks.shape != (68, 2):
            landmarks = None
        ie_polys = parsing_to_ie_polys(parser.predict_parsing(image), True, landmarks)
        dflimg.get_dict().pop("seg_ie_polys_manual", None)
        dflimg.set_seg_ie_polys(ie_polys)
        dflimg.save()
        written += 1
        if index % 50 == 0 or index == len(images):
            print(f"segments {index}/{len(images)}", flush=True)
    print(f"segments written {written}", flush=True)
    if written == 0:
        return 2
    return 0


def move_aligned_namesake(side, name):
    """A face queued for review must not stay in aligned under the same name."""
    aligned_same = DFL_WORKSPACE / f"data_{side}" / "aligned" / name
    if not aligned_same.is_file():
        return
    trash_dir = DFL_WORKSPACE / f"data_{side}" / "aligned_trash"
    trash_dir.mkdir(parents=True, exist_ok=True)
    dest = trash_dir / name
    if dest.exists():
        print(f"{name} still in aligned, {dest.name} already in aligned_trash", flush=True)
        return
    shutil.move(str(aligned_same), str(dest))
    print(f"{name} moved out of aligned into aligned_trash", flush=True)


def requeue(side):
    """Move skipped faces of this run back to aligned_review. Confirmed faces stay put."""
    base = DFL_WORKSPACE / f"data_{side}"
    queue_dir = base / "aligned_fan_inconsistent"
    review_dir = base / "aligned_review"
    frames_path = queue_dir / "frames.txt"
    if not frames_path.is_file():
        print(f"{frames_path} not found", flush=True)
        return 1

    stems = set()
    for line in frames_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        stems.add(line)

    confirmed = set()
    for folder_name in ("aligned_fan_manual", "aligned_reviewed_ok"):
        folder = base / folder_name
        if not folder.is_dir():
            continue
        for path in jpeg_paths(folder):
            dflimg = DFLIMG.load(path)
            if dflimg is None or not dflimg.has_data():
                continue
            source = dflimg.get_source_filename()
            if not source:
                continue
            confirmed.add(Path(source).stem)

    review_dir.mkdir(parents=True, exist_ok=True)
    moved = 0
    if queue_dir.is_dir():
        for path in jpeg_paths(queue_dir):
            dflimg = DFLIMG.load(path)
            if dflimg is None or not dflimg.has_data():
                continue
            source = dflimg.get_source_filename()
            if not source:
                continue
            stem = Path(source).stem
            if stem not in stems or stem in confirmed:
                continue
            dest = review_dir / path.name
            if dest.exists():
                print(f"{path.name} not moved, {dest.name} already exists", flush=True)
                continue
            shutil.move(str(path), str(dest))
            moved += 1
    print(f"requeued {moved} faces to aligned_review", flush=True)
    return 0


def queue_review(side):
    """Every JPEG in aligned_review is a face to fix. Move them and list their source frames."""
    input_dir = DFL_WORKSPACE / f"data_{side}" / "aligned_review"
    output_dir = DFL_WORKSPACE / f"data_{side}" / "aligned_fan_inconsistent"
    if not input_dir.is_dir():
        print(f"{input_dir} not found.", flush=True)
        return 2
    images = jpeg_paths(input_dir)
    if not images:
        print(f"{input_dir} has no JPEG files.", flush=True)
        return 2

    output_dir.mkdir(parents=True, exist_ok=True)
    moved = []
    for path in images:
        dest = output_dir / path.name
        if dest.exists():
            print(f"{path.name} not moved, {dest.name} already exists", flush=True)
        else:
            shutil.move(str(path), str(dest))
            moved.append(dest)
        move_aligned_namesake(side, path.name)
    if not moved:
        print(f"no face moved out of {input_dir}", flush=True)
        return 2

    frames_path = output_dir / "frames.txt"
    write_source_stems(frames_path, moved)
    if not frames_path.read_text(encoding="utf-8").strip():
        print("queued faces have no source frame", flush=True)
        return 1
    print(f"queued {len(moved)} faces from {input_dir.name}", flush=True)
    return 0


def repair_one(parser, fan, path):
    """Replace landmarks when masked FAN returns 68 points, then rewrite segments."""
    from mainscripts.XSegUtil import parsing_to_ie_polys

    dflimg = DFLIMG.load(path)
    image = cv2_imread(str(path))
    if dflimg is None or not dflimg.has_data() or image is None:
        return {"name": path.name, "replaced": "no", "hits": None, "mean": None, "reason": "unreadable"}
    raw = dflimg.get_dict().get("landmarks")
    stored = np.asarray(raw, np.float32) if raw is not None else None
    if stored is None or stored.shape != (68, 2):
        stored = None
    replaced = "no"
    hits = None
    mean = None
    reason = ""
    landmarks = stored
    if stored is None:
        reason = "bad-landmarks"
    else:
        try:
            points, hits = run_masked_fan(parser, fan, image, stored)
            dflimg.set_landmarks(np.asarray(points, np.float32))
            landmarks = np.asarray(points, np.float32)
            replaced = "yes"
            mean = float(np.linalg.norm(landmarks - stored, axis=1).mean())
        except FanCheckError as exc:
            reason = exc.reason
    parsing = parser.predict_parsing(image)
    ie_polys = parsing_to_ie_polys(parsing, True, landmarks)
    dflimg.get_dict().pop("seg_ie_polys_manual", None)
    dflimg.set_seg_ie_polys(ie_polys)
    dflimg.save()
    return {
        "name": path.name,
        "replaced": replaced,
        "hits": hits,
        "mean": mean,
        "reason": reason,
    }


def format_repair_row(row):
    return (
        f"{row['name']} landmarks {row['replaced']} "
        f"hits {format_number(row['hits'])} mean {format_number(row['mean'], 1)} "
        f"{row['reason']}".rstrip()
    )


def repair_failed(side):
    failed_dir = DFL_WORKSPACE / f"data_{side}" / "aligned_failed"
    review_dir = DFL_WORKSPACE / f"data_{side}" / "aligned_review"
    model_file = DFL_SRC / "model_face_parser" / "resnet34.onnx"
    if not failed_dir.is_dir():
        print(f"{failed_dir} not found.", flush=True)
        return 1
    images = jpeg_paths(failed_dir)
    if not images:
        print(f"{failed_dir} has no JPEG files.", flush=True)
        return 2
    if not model_file.is_file():
        print(f"{model_file} not found.", flush=True)
        return 1
    if trainer_running():
        print("A trainer is already running (main.py train). The repair is starting anyway.", flush=True)

    review_dir.mkdir(parents=True, exist_ok=True)
    try:
        nn.initialize_main_env()
        nn.initialize(nn.DeviceConfig.BestGPU(), data_format="NHWC")
        parser = FaceParser(model_file)
        fan = FANExtractor(landmarks_3D=False)
    except Exception as exc:
        print(f"init failed: {type(exc).__name__}: {exc}", flush=True)
        return 1

    print(f"repairing {failed_dir} -> {review_dir} ({len(images)} files)", flush=True)
    rows = []
    written = 0
    for index, path in enumerate(images, start=1):
        dest = review_dir / path.name
        if dest.exists():
            print(f"{path.name} skipped, already in aligned_review", flush=True)
            continue
        shutil.copy2(path, dest)
        try:
            row = repair_one(parser, fan, dest)
        except Exception as exc:
            print(f"{path.name} {type(exc).__name__}: {exc}", flush=True)
            row = {"name": path.name, "replaced": "no", "hits": None, "mean": None, "reason": "fan-failed"}
        rows.append(row)
        written += 1
        print(format_repair_row(row), flush=True)
        if index % 50 == 0 or index == len(images):
            print(f"repaired {index}/{len(images)}", flush=True)

    reasons_path = review_dir / "reasons.txt"
    lines = [f"# copied {written} of {len(images)}"]
    lines.extend(format_repair_row(row) for row in rows)
    reasons_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"copied {written}", flush=True)
    print(reasons_path, flush=True)
    if written == 0:
        return 2
    return 0


def main(argv):
    if len(argv) == 3 and argv[1] == "segments":
        return apply_segments(argv[2])
    if len(argv) == 3 and argv[1] == "repair" and argv[2] in ("src", "dst"):
        return repair_failed(argv[2])
    if len(argv) == 3 and argv[1] == "queue" and argv[2] in ("src", "dst"):
        return queue_review(argv[2])
    if len(argv) == 3 and argv[1] == "requeue" and argv[2] in ("src", "dst"):
        return requeue(argv[2])
    if len(argv) != 2 or argv[1] not in ("src", "dst"):
        print("usage: debug_inconsistent_fan.py {src,dst}", file=sys.stderr)
        print("       debug_inconsistent_fan.py repair {src,dst}", file=sys.stderr)
        print("       debug_inconsistent_fan.py queue {src,dst}", file=sys.stderr)
        print("       debug_inconsistent_fan.py requeue {src,dst}", file=sys.stderr)
        print("       debug_inconsistent_fan.py segments <folder>", file=sys.stderr)
        return 1
    return scan(argv[1])


if __name__ == "__main__":
    sys.exit(main(sys.argv))
