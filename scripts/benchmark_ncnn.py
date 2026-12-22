#!/usr/bin/env python3
"""Benchmark NCNN forward latency on supplied param/bin model files.

Run inside the target's pinned virtual environment. For a concurrent recording
benchmark, start the capture process separately before invoking this script.
The synthetic tensor measures runtime cost only; it does not validate model
preprocessing, accuracy or postprocessing.
"""

from __future__ import annotations

import argparse
import resource
import statistics
import time

import ncnn


def percentile(values: list[float], percentile: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, round((len(ordered) - 1) * percentile))
    return ordered[index]


def benchmark(
    param: str, weights: str, sizes: list[int], threads: list[int], warmup: int, runs: int
) -> None:
    for size in sizes:
        for thread_count in threads:
            net = ncnn.Net()
            net.opt.num_threads = thread_count
            if net.load_param(param) != 0 or net.load_model(weights) != 0:
                raise RuntimeError(f"failed to load NCNN model: {param}, {weights}")

            tensor = ncnn.Mat(size, size, 3)
            tensor.fill(0.5)
            input_name = net.input_names()[0]
            output_names = net.output_names()

            def infer() -> None:
                extractor = net.create_extractor()
                if extractor.input(input_name, tensor) != 0:
                    raise RuntimeError("failed to set NCNN input")
                for output_name in output_names:
                    code, _ = extractor.extract(output_name)
                    if code != 0:
                        raise RuntimeError(f"failed to extract NCNN output {output_name}")

            for _ in range(warmup):
                infer()

            timings: list[float] = []
            for _ in range(runs):
                started = time.perf_counter_ns()
                infer()
                timings.append((time.perf_counter_ns() - started) / 1_000_000)

            mean_ms = statistics.fmean(timings)
            print(
                f"size={size} threads={thread_count} n={runs} "
                f"p50_ms={statistics.median(timings):.2f} "
                f"p95_ms={percentile(timings, 0.95):.2f} "
                f"fps={1000 / mean_ms:.2f} "
                f"rss_kb={resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}",
                flush=True,
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--param", required=True, help="NCNN .param file")
    parser.add_argument("--weights", required=True, help="NCNN .bin file")
    parser.add_argument("--sizes", default="320,416,640")
    parser.add_argument("--threads", default="1,2,4")
    parser.add_argument("--warmup", type=int, default=5)
    parser.add_argument("--runs", type=int, default=50)
    args = parser.parse_args()
    benchmark(
        args.param,
        args.weights,
        [int(value) for value in args.sizes.split(",")],
        [int(value) for value in args.threads.split(",")],
        args.warmup,
        args.runs,
    )


if __name__ == "__main__":
    main()
