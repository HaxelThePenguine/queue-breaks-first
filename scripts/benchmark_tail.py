"""Measure mixed-flow throughput, per-command latency and traced memory."""

import argparse
from statistics import median
from time import perf_counter_ns
import tracemalloc

from benchmark_queue import HISTORY, historical_engine, measure, mixed_workload, prepare
from queue_breaks_first.engine import MatchingEngine


def command_kind(method, args):
    if method == "submit":
        return "limit" if len(args) == 4 else "market sweep"
    return "partial cancel" if len(args) == 2 else "full cancel"


def latency_samples(engine, seed, actions):
    _, calls = prepare(engine, seed, actions)
    samples = {"all": []}
    for (name, args), (method, _) in zip(actions, calls):
        start = perf_counter_ns()
        method(*args)
        elapsed = perf_counter_ns() - start
        samples["all"].append(elapsed)
        samples.setdefault(command_kind(name, args), []).append(elapsed)
    return samples


def percentiles(samples):
    samples.sort()
    return [
        samples[(len(samples) * percentile + 99) // 100 - 1] / 1_000
        for percentile in (50, 95, 99)
    ]


def peak_memory(engine, seed, actions):
    tracemalloc.start()
    try:
        book = engine()
        for order in seed:
            book.add_resting(*order)
        methods = {"submit": book.submit, "cancel": book.cancel}
        for name, args in actions:
            methods[name](*args)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return peak / 2**20


def benchmark(label, engine, seed, actions, runs):
    measure(engine, seed, actions[:12_000])
    throughput = median(1_000_000 / measure(engine, seed, actions) for _ in range(runs))
    latency = {}
    for _ in range(runs):
        for kind, samples in latency_samples(engine, seed, actions).items():
            latency.setdefault(kind, []).append(percentiles(samples))

    peak = peak_memory(engine, seed, actions)
    print(f"{label} | {len(actions):,} events | {throughput:,.0f} events/s | {peak:.2f} MiB peak", flush=True)
    for kind, samples in latency.items():
        p50, p95, p99 = map(median, zip(*samples))
        print(f"  {kind:14} p50 {p50:.3f} µs | p95 {p95:.3f} µs | p99 {p99:.3f} µs", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", nargs="+", type=int, default=[100_000, 1_000_000])
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--compare", action="store_true", help="compare Baseline through V6 from local Git history")
    args = parser.parse_args()
    if args.runs < 1 or any(events < 1 for events in args.events):
        parser.error("--events and --runs must be positive")
    if args.compare:
        revisions = HISTORY + [("V3", "5728df6"), ("V4", "0a850db"), ("V5", "0bc2a3e"), ("V6", "bc76744")]
        engines = [(label, historical_engine(revision)) for label, revision in revisions]
    else:
        engines = [("Current", MatchingEngine)]
    for events in args.events:
        seed, actions = mixed_workload(events)
        for label, engine in engines:
            print(f"Measuring {label}, {events:,} events", flush=True)
            benchmark(label, engine, seed, actions, args.runs)


if __name__ == "__main__":
    main()
