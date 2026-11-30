"""Benchmark identical order-book workloads against the current and historical engines."""

import argparse
from dataclasses import astuple, is_dataclass
from itertools import count, islice
from pathlib import Path
from random import Random
from statistics import median
import subprocess
import sys
from time import perf_counter_ns
from types import ModuleType

from queue_breaks_first.engine import MatchingEngine


RUNS = 9
HISTORY = [
    ("Baseline", "623d8d7"),
    ("V2", "91d2b85"),
    ("Pre-V3", "0fec71d"),
]


def historical_engine(revision):
    root = Path(__file__).resolve().parents[1]
    source = subprocess.check_output(
        ["git", "show", f"{revision}:src/queue_breaks_first/engine.py"],
        cwd=root,
    )
    module = ModuleType(f"_benchmark_engine_{revision}")
    sys.modules[module.__name__] = module
    exec(compile(source, f"{revision}:engine.py", "exec"), module.__dict__)
    return module.MatchingEngine


def seed_levels(levels, best_size=10_000):
    orders = []
    for level in range(1, levels + 1):
        size = best_size if level == 1 else 4
        orders.append((len(orders), "buy", size, 10_000 - 2 * level))
        orders.append((len(orders), "sell", size, 10_000 + 2 * level))
    Random(0).shuffle(orders)
    return orders


def workloads():
    queue_size = 100_000
    long_queue = [(order_id, "sell", 1, 100) for order_id in range(queue_size)]
    yield "Long FIFO", long_queue, [
        ("submit", (order_id, "buy", 1))
        for order_id in range(queue_size, queue_size + 100)
    ]

    deep_book = seed_levels(4_096)
    yield "Deep book, market orders", deep_book, [
        ("submit", (len(deep_book) + index, ("buy", "sell")[index % 2], 1))
        for index in range(2_000)
    ]
    yield "Deep book, top-5 snapshots", deep_book, [("snapshot", (5,))] * 2_000

    mixed_book, mixed = mixed_workload(12_000)
    yield "Mixed with level turnover", mixed_book, mixed


def mixed_workload(events):
    mixed_book = mixed_seed(events)
    return mixed_book, list(mixed_actions(events, len(mixed_book)))


_MIXED_LEVELS = 1_024


def mixed_seed(events):
    cycles = (events + 5) // 6
    # Each cycle consumes one resting unit from one side, alternating sides.
    return seed_levels(_MIXED_LEVELS, best_size=max(10_000, (cycles + 1) // 2 + 1))


def mixed_actions(events, initial_ids):
    return islice(_mixed_cycles(initial_ids), events)


def _mixed_cycles(initial_ids):
    rng = Random(1)
    for cycle in count():
        side, taker_side, step = ("buy", "sell", -1) if cycle % 2 else ("sell", "buy", 1)
        improved_price = 10_000 + step
        inner_price = 10_000 + step * (2 * rng.randrange(1, _MIXED_LEVELS) + 1)
        first_id = initial_ids + 4 * cycle
        # Open two levels, partly cancel an order, sweep the new best, and drop the other level.
        yield "submit", (first_id, side, 2, improved_price)
        yield "submit", (first_id + 1, side, 3, improved_price)
        yield "submit", (first_id + 2, side, 4, inner_price)
        yield "cancel", (first_id + 1, 1)
        yield "submit", (first_id + 3, taker_side, 5)
        yield "cancel", (first_id + 2,)


def prepare(engine, seed, actions):
    book = engine()
    for order in seed:
        book.add_resting(*order)
    return book, [(getattr(book, method), args) for method, args in actions]


def output_trace(engine, seed, actions):
    book, calls = prepare(engine, seed, actions)
    results = []
    for method, args in calls:
        result = method(*args)
        results.append(astuple(result) if is_dataclass(result) else result)
    return results, book.snapshot()


def measure(engine, seed, actions):
    _, calls = prepare(engine, seed, actions)
    start = perf_counter_ns()
    for method, args in calls:
        method(*args)
    return (perf_counter_ns() - start) / len(calls) / 1_000


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compare", action="store_true", help="include historical engines from local Git history")
    args = parser.parse_args()
    engines = [(name, historical_engine(revision)) for name, revision in HISTORY] if args.compare else []
    engines.append(("V3", MatchingEngine))
    print(f"Python {sys.version.split()[0]}, {RUNS} runs. Median [min, max] in µs/operation.")
    for name, seed, actions in workloads():
        # Compare every result and final snapshot outside the timed runs. This also warms up each engine.
        reference = output_trace(engines[0][1], seed, actions)
        for label, engine in engines[1:]:
            if output_trace(engine, seed, actions) != reference:
                raise RuntimeError(f"{name}: results differ for {label} and {engines[0][0]}")

        samples = {label: [] for label, _ in engines}
        for run in range(RUNS):
            offset = run % len(engines)
            for label, engine in engines[offset:] + engines[:offset]:
                samples[label].append(measure(engine, seed, actions))

        print(f"{name} ({len(seed):,} resting orders, {len(actions):,} operations)")
        for label, timings in samples.items():
            print(f"  {label:7} {median(timings):8.3f} [{min(timings):.3f}, {max(timings):.3f}]")


if __name__ == "__main__":
    main()
