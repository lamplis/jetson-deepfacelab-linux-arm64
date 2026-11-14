#!/usr/bin/env python3
"""Binary-search the SAEHD sample-worker count by median iteration time.

Each probe exits itself after DFL_BENCH_ITERS iterations. This script does not
signal a trainer. If main.py train is already running, it exits before starting
a probe. A probe that stalls is left running and the search stops.
"""
import math
import os
import re
import select
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DFL_PYTHON = os.environ.get("DFL_PYTHON", "python")
DFL_SRC = Path(os.environ.get("DFL_SRC", ROOT / "_internal" / "DeepFaceLab"))
DFL_WORKSPACE = Path(os.environ.get("DFL_WORKSPACE", ROOT / "workspace"))
TRAIN_SCRIPT = ROOT / "6.1.1_train_SAEHD.sh"
BENCH_ITERS = 20
WARMUP = 5
STALL_SEC = 15 * 60
CLOSE_ENOUGH = 0.97

ITER_MS = re.compile(r"\[#\d+\]\[(\d+)ms\]")
ITER_S = re.compile(r"\[#\d+\]\[(\d+(?:\.\d+)?)s\]")


class ProbeStall(Exception):
    def __init__(self, pid):
        self.pid = pid
        super().__init__(f"probe {pid} stalled")


def trainer_running():
    proc = subprocess.run(
        ["pgrep", "-f", "[m]ain.py train"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return proc.returncode == 0


def parse_iter_ms(text):
    found = ITER_MS.search(text)
    if found:
        return float(found.group(1))
    found = ITER_S.search(text)
    if found:
        return float(found.group(1)) * 1000.0
    return None


def prefer_smaller(smaller_score, larger_score):
    """True when the smaller worker count should be kept.

    A larger count wins only when it is more than 3% faster. A failed larger
    count never wins.
    """
    if math.isinf(larger_score):
        return True
    if math.isinf(smaller_score):
        return False
    return larger_score >= smaller_score * CLOSE_ENOUGH


def score_samples(samples):
    if len(samples) <= WARMUP:
        return math.inf
    return float(statistics.median(samples[WARMUP:]))


def measure_once(workers):
    """Run one probe. Return the median ms, or inf if it fails.

    Raises ProbeStall when the probe is still alive after 15 minutes without
    a new iteration. That process is not signalled.
    """
    env = os.environ.copy()
    env["DFL_WORKERS"] = str(workers)
    env["DFL_BENCH_ITERS"] = str(BENCH_ITERS)
    env["PYTHONUNBUFFERED"] = "1"
    cmd = [
        DFL_PYTHON,
        "-u",
        str(DFL_SRC / "main.py"),
        "train",
        "--training-data-src-dir",
        str(DFL_WORKSPACE / "data_src" / "aligned"),
        "--training-data-dst-dir",
        str(DFL_WORKSPACE / "data_dst" / "aligned"),
        "--pretraining-data-dir",
        str(DFL_SRC / "pretrain_CelebA"),
        "--model-dir",
        str(DFL_WORKSPACE / "model"),
        "--model",
        "SAEHD",
        "--silent-start",
        "--no-preview",
    ]
    print(f"measure workers {workers}", flush=True)
    proc = subprocess.Popen(
        cmd,
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    samples = []
    buf = ""
    last = time.monotonic()
    try:
        while True:
            remaining = STALL_SEC - (time.monotonic() - last)
            if remaining <= 0:
                print(
                    f"workers {workers} stalled, pid {proc.pid} left running",
                    flush=True,
                )
                raise ProbeStall(proc.pid)
            ready, _, _ = select.select([proc.stdout], [], [], min(remaining, 5.0))
            if not ready:
                if proc.poll() is not None:
                    break
                continue
            chunk = os.read(proc.stdout.fileno(), 65536)
            if not chunk:
                break
            buf += chunk.decode("utf-8", "replace")
            parts = re.split(r"[\r\n]", buf)
            buf = parts.pop()
            for part in parts:
                sample = parse_iter_ms(part)
                if sample is None:
                    continue
                samples.append(sample)
                last = time.monotonic()
                print(
                    f"workers {workers} iter {len(samples)} {sample:.0f}ms",
                    flush=True,
                )
        if buf:
            sample = parse_iter_ms(buf)
            if sample is not None:
                samples.append(sample)
                print(
                    f"workers {workers} iter {len(samples)} {sample:.0f}ms",
                    flush=True,
                )
    finally:
        if proc.stdout is not None:
            proc.stdout.close()
    code = proc.wait()
    score = score_samples(samples)
    if code != 0 or math.isinf(score):
        print(
            f"workers {workers} fail exit {code} samples {len(samples)}",
            flush=True,
        )
        return math.inf
    print(f"workers {workers} median {score:.0f}ms", flush=True)
    return score


def search(lo, hi, measure):
    """Return the winning worker count and every score that was measured."""
    scores = {}
    skip_from = None

    def cached(count):
        nonlocal skip_from
        if count in scores:
            return scores[count]
        if skip_from is not None and count >= skip_from:
            print(f"workers {count} skipped", flush=True)
            scores[count] = math.inf
            return math.inf
        score = measure(count)
        scores[count] = score
        if math.isinf(score):
            skip_from = count if skip_from is None else min(skip_from, count)
        return score

    while hi - lo > 1:
        mid = (lo + hi) // 2
        left = cached(mid)
        if math.isinf(left):
            hi = mid - 1
            continue
        right = cached(mid + 1)
        if prefer_smaller(left, right):
            hi = mid
        else:
            lo = mid + 1

    if hi < lo:
        return None, scores
    winner = lo
    left = cached(lo)
    if hi != lo:
        right = cached(hi)
        if not prefer_smaller(left, right):
            winner = hi
    if math.isinf(scores.get(winner, math.inf)):
        return None, scores
    return winner, scores


def write_winner(workers):
    text = TRAIN_SCRIPT.read_text(encoding="utf-8")
    updated, count = re.subn(
        r"^export DFL_WORKERS=.*$",
        f"export DFL_WORKERS={workers}",
        text,
        count=1,
        flags=re.M,
    )
    if count != 1:
        raise RuntimeError(f"export DFL_WORKERS= not found in {TRAIN_SCRIPT}")
    TRAIN_SCRIPT.write_text(updated, encoding="utf-8")
    print(f"wrote DFL_WORKERS={workers} to {TRAIN_SCRIPT.name}", flush=True)


def print_scores(scores):
    print("workers median_ms", flush=True)
    for count in sorted(scores):
        score = scores[count]
        shown = "fail" if math.isinf(score) else f"{score:.0f}"
        print(f"{count} {shown}", flush=True)


def main():
    if trainer_running():
        print("A trainer is already running (main.py train). Benchmark not started.", flush=True)
        return 1
    hi = max(1, (os.cpu_count() or 1) // 2)
    print(f"search 1..{hi}", flush=True)
    try:
        winner, scores = search(1, hi, measure_once)
    except ProbeStall as exc:
        print(
            f"Benchmark stopped. Probe pid {exc.pid} is still running and was not signalled.",
            flush=True,
        )
        return 2
    print_scores(scores)
    if winner is None:
        print("no worker count produced a measurement", flush=True)
        return 2
    print(f"winner {winner}", flush=True)
    write_winner(winner)
    return 0


if __name__ == "__main__":
    sys.exit(main())
