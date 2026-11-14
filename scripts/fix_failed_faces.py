#!/usr/bin/env python3
"""Move failed faces that pass a staged check, and keep the rest in place.

A face whose landmarks agree with masked 2DFAN is confirmed: its pixels and
landmarks stay, and only the polygons and the mask are written. A face whose
landmarks do not agree is re-cropped from the source frame when 2DFAN fits the
face parser better, or kept as-is when the stored nose and mouth already sit
on the parser. Confirmed faces go to the output folder. The other two stages
go to the review folder. A face that fails a check stays in the input folder.
"""
import argparse
import os
import shutil
import sys
from collections import Counter
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DFL_SRC = Path(os.environ.get("DFL_SRC", ROOT / "_internal" / "DeepFaceLab"))
SCRIPTS = Path(__file__).resolve().parent
if str(DFL_SRC) not in sys.path:
    sys.path.insert(0, str(DFL_SRC))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from core import imagelib
from core.cv2ex import cv2_imread, cv2_imwrite
from core.imagelib.SegIEPolys import SegIEPolys
from core.leras import nn
from DFLIMG import DFLIMG, DFLJPG
from facelib.FaceParser import FACE_PART_CLASSES, MOUTH_CLASS, FaceParser
from facelib.FaceType import FaceType
from facelib.FANExtractor import FANExtractor
import facelib.LandmarksProcessor as LandmarksProcessor
from mainscripts.XSegUtil import (
    FACE_PARSER_POLY_STEP_PX,
    invalid_parser_polys,
    invalid_parsing,
    manual_polys,
)

from debug_inconsistent_fan import (
    FanCheckError,
    inconsistent_reason,
    main_face_mask,
    masked_fan,
    trainer_running,
)

MODEL_FILE = DFL_SRC / "model_face_parser" / "resnet34.onnx"
SHARP_SIDE = 384        # model resolution
SHARP_MIN = 5.0         # softest 5 % of data_dst/aligned
PART_MIN_AREA = 200     # parser pixels needed for nose or mouth to count
FACE_MIN_AREA = 2000    # parser face pixels needed for the jaw score
PART_MAX = 15.0         # px, median distance of nose or mouth points to their parser class
COST_MARGIN = 5.0       # px, FAN must beat the stored landmarks by this much
OUTSIDE_DIST = 300.0    # px, distance used for a landmark outside the image
RECROP_TRIES = 2
JPEG_QUALITY = 90
STAGES_REVIEW = ("kept-parser", "relandmark")
PART_SLICES = {
    "nose": (slice(27, 36), (10,)),
    "mouth": (slice(48, 68), (11, 12, 13)),
}
JAW_SLICE = slice(0, 17)


def jpeg_paths(folder):
    paths = []
    if not folder.is_dir():
        return paths
    for path in folder.iterdir():
        if path.is_file() and path.suffix.lower() == ".jpg":
            paths.append(path)
    return sorted(paths)


def frame_number(path):
    """03267_0.jpg -> 3267. None when the name does not start with a number."""
    head = path.stem.split("_", 1)[0]
    if not head.isdigit():
        return None
    return int(head)


def frame_range(text):
    first, _, last = text.partition("-")
    try:
        first = int(first)
        last = int(last)
    except ValueError:
        raise argparse.ArgumentTypeError("expected FIRST-LAST, for example 3267-3571")
    if first > last:
        raise argparse.ArgumentTypeError("FIRST must not be above LAST")
    return first, last


def find_frame(source_dirs, name):
    """First source_dirs entry that holds name, or None."""
    if not name:
        return None
    for folder in source_dirs:
        path = Path(folder) / name
        if path.is_file():
            return path
    return None


def sharpness(image_bgr):
    """Laplacian variance of the image resized to the model resolution."""
    small = cv2.resize(image_bgr, (SHARP_SIDE, SHARP_SIDE), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def part_maps(parsing):
    """Distance maps of the parser nose, mouth and face edge. A missing part is absent."""
    maps = {}
    for name, (_part_slice, classes) in PART_SLICES.items():
        part = np.isin(parsing, classes)
        if int(part.sum()) < PART_MIN_AREA:
            continue
        maps[name] = cv2.distanceTransform((~part).astype(np.uint8), cv2.DIST_L2, 3)
    face = np.isin(parsing, list(FACE_PART_CLASSES) + [MOUTH_CLASS]).astype(np.uint8)
    if int(face.sum()) >= FACE_MIN_AREA:
        edge = cv2.morphologyEx(face, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8))
        maps["jaw"] = cv2.distanceTransform((1 - edge).astype(np.uint8), cv2.DIST_L2, 3)
    return maps


def part_dists(maps, landmarks):
    """Median distance of each landmark group to the matching parser part."""
    landmarks = np.asarray(landmarks, np.float32)
    distances = {}
    slices = {"nose": PART_SLICES["nose"][0], "mouth": PART_SLICES["mouth"][0], "jaw": JAW_SLICE}
    for name, dist_map in maps.items():
        height, width = dist_map.shape
        values = []
        for x, y in landmarks[slices[name]]:
            xi = int(round(float(x)))
            yi = int(round(float(y)))
            if 0 <= xi < width and 0 <= yi < height:
                values.append(float(dist_map[yi, xi]))
            else:
                values.append(OUTSIDE_DIST)
        distances[name] = float(np.median(values))
    return distances


def parser_agrees(dists):
    """Nose and mouth landmarks sit on the parser nose and mouth."""
    parts = [dists[key] for key in ("nose", "mouth") if key in dists]
    return bool(parts) and max(parts) <= PART_MAX


def decide(stored_dists, fan_dists, fan_reason):
    """confirmed, relandmark, kept-parser, or unresolved."""
    if fan_reason is None:
        return "confirmed"
    if parser_agrees(fan_dists) and sum(fan_dists.values()) + COST_MARGIN <= sum(stored_dists.values()):
        return "relandmark"
    if parser_agrees(stored_dists):
        return "kept-parser"
    return "unresolved"


def main_polys(parsing, landmarks):
    """Polygons of the face component that holds the landmarks, and a reason when they fail."""
    mask, _label, _hits = main_face_mask(parsing, landmarks)
    ie_polys = SegIEPolys.mask_to_ie_polys(
        mask.astype(np.float32), step_px=FACE_PARSER_POLY_STEP_PX, landmarks=landmarks
    )
    if ie_polys.get_pts_count() == 0:
        return ie_polys, "no-polygons"
    masked = np.where(mask, parsing, 0).astype(np.asarray(parsing).dtype)
    reason = invalid_parsing(masked, landmarks)
    if reason is None:
        reason = invalid_parser_polys(ie_polys, landmarks)
    return ie_polys, reason


def recrop(parser, fan, frame, mat, points, size, face_type):
    """Re-warp the source frame onto the FAN points. A string result is the reason it failed."""
    mat = np.asarray(mat, np.float32)
    points = np.asarray(points, np.float32)
    for _ in range(RECROP_TRIES):
        frame_points = np.asarray(
            LandmarksProcessor.transform_points(points, mat, True), np.float32
        ).reshape(68, 2)
        new_mat = LandmarksProcessor.get_transform_mat(frame_points, size, face_type)
        face = cv2.warpAffine(frame, new_mat, (size, size), flags=cv2.INTER_LANCZOS4)
        landmarks = np.asarray(
            LandmarksProcessor.transform_points(frame_points, new_mat), np.float32
        ).reshape(68, 2)
        parsing = parser.predict_parsing(face)
        try:
            again, hits = masked_fan(fan, face, parsing, landmarks)
        except FanCheckError as exc:
            return exc.reason
        if (
            inconsistent_reason(landmarks, again, hits) is None
            and parser_agrees(part_dists(part_maps(parsing), landmarks))
        ):
            return face, landmarks, frame_points, new_mat, parsing
        mat = np.asarray(new_mat, np.float32)
        points = np.asarray(again, np.float32).reshape(68, 2)
    return "relandmark-not-converged"


def source_rect(points):
    return (
        int(points[:, 0].min()),
        int(points[:, 1].min()),
        int(points[:, 0].max()),
        int(points[:, 1].max()),
    )


def landmark_cost(dists):
    return int(round(sum(dists.values())))


def bake_mask(out, ie_polys, image):
    height, width = image.shape[:2]
    mask = np.zeros((height, width, 1), np.float32)
    ie_polys.overlay_mask(mask)
    out.set_xseg_mask(mask)


def polygons_for(dflimg, parsing, landmarks):
    """Stored polygons when they were drawn by hand, otherwise the parser polygons."""
    if manual_polys(dflimg):
        return dflimg.get_seg_ie_polys(), None, True
    try:
        ie_polys, reason = main_polys(parsing, landmarks)
    except FanCheckError as exc:
        return None, exc.reason, False
    return ie_polys, reason, False


def copy_with_mask(path, dest, ie_polys, image, keep_polys):
    """Copy the JPEG, write the mask, then delete the source. A string result is the reason."""
    shutil.copy2(str(path), str(dest))
    try:
        out = DFLIMG.load(dest)
        if out is None:
            dest.unlink(missing_ok=True)
            return "unwritable"
        if not keep_polys:
            out.set_seg_ie_polys(ie_polys)
        bake_mask(out, ie_polys, image)
        out.save()
    except Exception as exc:
        dest.unlink(missing_ok=True)
        return f"error {type(exc).__name__}: {exc}"
    path.unlink()
    return None


def write_recropped(path, dest, dflimg, face, landmarks, frame_points, new_mat, ie_polys, source_name):
    """Write a re-cropped face, then delete the source. A string result is the reason."""
    cv2_imwrite(str(dest), face, [int(cv2.IMWRITE_JPEG_QUALITY), JPEG_QUALITY])
    try:
        out = DFLJPG.load(str(dest))
        if out is None:
            dest.unlink(missing_ok=True)
            return "unwritable"
        face_type = FaceType.fromString(dflimg.get_face_type())
        out.set_face_type(FaceType.toString(face_type))
        out.set_landmarks(np.asarray(landmarks, np.float32).tolist())
        out.set_source_filename(source_name)
        out.set_source_rect(source_rect(frame_points))
        out.set_source_landmarks(np.asarray(frame_points, np.float32).tolist())
        out.set_image_to_face_mat(new_mat)
        out.set_seg_ie_polys(ie_polys)
        bake_mask(out, ie_polys, face)
        out.save()
    except Exception as exc:
        dest.unlink(missing_ok=True)
        return f"error {type(exc).__name__}: {exc}"
    path.unlink()
    return None


def repair_face(parser, fan, path, output_dir, review_dir, source_dirs, review_lines):
    """Move one face. Return (stage, None) when moved, otherwise (None, reason)."""
    if (output_dir / path.name).exists() or (review_dir / path.name).exists():
        return None, "already-there"

    dflimg = DFLIMG.load(path)
    if dflimg is None or not dflimg.has_data():
        return None, "no-dfl"
    image = cv2_imread(str(path))
    if image is None:
        return None, "unreadable"
    raw = dflimg.get_dict().get("landmarks")
    landmarks = np.asarray(raw, np.float32) if raw is not None else None
    if landmarks is None or landmarks.shape != (68, 2):
        return None, "bad-landmarks"

    sharp = sharpness(image)
    if sharp < SHARP_MIN:
        return None, f"soft-image {sharp:.1f}"

    parsing = parser.predict_parsing(image)
    try:
        fan_points, hits = masked_fan(fan, image, parsing, landmarks)
    except FanCheckError as exc:
        return None, exc.reason
    fan_reason = inconsistent_reason(landmarks, fan_points, hits)
    maps = part_maps(parsing)
    stored_dists = part_dists(maps, landmarks)
    fan_dists = part_dists(maps, fan_points)
    stage = decide(stored_dists, fan_dists, fan_reason)
    if stage == "unresolved":
        return None, "landmarks-unresolved"

    dest = (review_dir if stage in STAGES_REVIEW else output_dir) / path.name
    if stage == "relandmark":
        if manual_polys(dflimg):
            return None, "manual-polys"
        source_name = dflimg.get_source_filename()
        frame_path = find_frame(source_dirs, source_name)
        if frame_path is None:
            return None, "no-source-frame"
        mat = dflimg.get_image_to_face_mat()
        if mat is None:
            return None, "no-face-mat"
        frame = cv2_imread(str(frame_path))
        if frame is None:
            return None, "no-source-frame"
        frame = imagelib.normalize_channels(frame, 3)
        recropped = recrop(
            parser, fan, frame, mat, fan_points, int(image.shape[1]), FaceType.fromString(dflimg.get_face_type())
        )
        if isinstance(recropped, str):
            return None, recropped
        face, new_landmarks, frame_points, new_mat, new_parsing = recropped
        sharp = sharpness(face)
        if sharp < SHARP_MIN:
            return None, f"soft-image {sharp:.1f}"
        try:
            ie_polys, poly_reason = main_polys(new_parsing, new_landmarks)
        except FanCheckError as exc:
            return None, exc.reason
        if poly_reason is not None:
            return None, poly_reason
        reason = write_recropped(
            path, dest, dflimg, face, new_landmarks, frame_points, new_mat, ie_polys, source_name
        )
    else:
        ie_polys, poly_reason, keep_polys = polygons_for(dflimg, parsing, landmarks)
        if poly_reason is not None:
            return None, poly_reason
        if keep_polys:
            print(f"WARNING: {path.name} manual polygons kept", file=sys.stderr, flush=True)
        reason = copy_with_mask(path, dest, ie_polys, image, keep_polys)

    if reason is not None:
        return None, reason
    if stage in STAGES_REVIEW:
        review_lines.append(
            f"{path.name} {stage} stored {landmark_cost(stored_dists)} fan {landmark_cost(fan_dists)}"
        )
    return stage, None


def main(argv):
    parser = argparse.ArgumentParser(description="Move failed aligned faces that pass the staged checks.")
    parser.add_argument("input_dir", type=Path)
    parser.add_argument("output_dir", type=Path)
    parser.add_argument("--review-dir", type=Path, default=None)
    parser.add_argument("--source-dir", type=Path, action="append", default=None)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--frames", type=frame_range, default=None, metavar="FIRST-LAST")
    args = parser.parse_args(argv[1:])

    input_dir = args.input_dir
    output_dir = args.output_dir
    review_dir = args.review_dir
    if review_dir is None:
        review_dir = output_dir.parent / (output_dir.name + "_review")
    source_dirs = args.source_dir if args.source_dir else [input_dir.parent]
    if not input_dir.is_dir():
        print(f"{input_dir} not found.", file=sys.stderr, flush=True)
        return 1
    if not MODEL_FILE.is_file():
        print(f"{MODEL_FILE} not found.", file=sys.stderr, flush=True)
        return 1
    if trainer_running():
        print("A trainer is running (main.py train). The landmark check needs the GPU. Nothing done.", file=sys.stderr, flush=True)
        return 1

    images = jpeg_paths(input_dir)
    if args.frames is not None:
        first, last = args.frames
        images = [path for path in images if frame_number(path) is not None and first <= frame_number(path) <= last]
    if args.limit is not None:
        images = images[:max(0, args.limit)]
    output_dir.mkdir(parents=True, exist_ok=True)
    review_dir.mkdir(parents=True, exist_ok=True)

    # FANExtractor.__init__ needs the main env started first.
    nn.initialize_main_env()
    nn.initialize(nn.DeviceConfig.BestGPU(), data_format="NHWC")
    face_parser = FaceParser(MODEL_FILE)
    fan = FANExtractor(landmarks_3D=False)

    counts = Counter()
    left_behind = []
    review_lines = []
    for index, path in enumerate(images, start=1):
        try:
            stage, reason = repair_face(
                face_parser, fan, path, output_dir, review_dir, source_dirs, review_lines
            )
        except Exception as exc:
            stage, reason = None, f"error {type(exc).__name__}: {exc}"
        if stage is not None:
            counts[stage] += 1
            print(f"{path.name} fixed ({stage})", flush=True)
        else:
            counts[reason.split(" ", 1)[0]] += 1
            left_behind.append(f"{path.name} {reason}")
            print(f"{path.name} not fixed: {reason}", flush=True)
        if index % 50 == 0 or index == len(images):
            print(f"scanned {index}/{len(images)}", flush=True)

    report_path = output_dir / "report.txt"
    review_report = review_dir / "report.txt"
    report_path.write_text(("\n".join(left_behind) + "\n") if left_behind else "", encoding="utf-8")
    review_report.write_text(("\n".join(review_lines) + "\n") if review_lines else "", encoding="utf-8")
    for key in sorted(counts):
        print(f"{key} {counts[key]}", flush=True)
    print(report_path, flush=True)
    print(review_report, flush=True)
    if not jpeg_paths(output_dir) and not jpeg_paths(review_dir):
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
