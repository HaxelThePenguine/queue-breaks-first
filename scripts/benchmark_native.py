"""Benchmark historical and native engines on a common mixed flow."""

import argparse
import ctypes as C
import gc
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
from time import perf_counter_ns

from benchmark_queue import historical_engine, mixed_actions, mixed_seed, mixed_workload, output_trace
from queue_breaks_first.engine import MatchingEngine
from queue_breaks_first.native import NativeMatchingEngine, _COMMAND, _SIDES, _SUBMIT, _CANCEL


_REVISIONS = {
    1: "623d8d7", 2: "91d2b85", 0: "0fec71d", 3: "5728df6",
    4: "0a850db", 5: "0bc2a3e", 6: "bc76744",
}
_CHUNK = 4096


def version_label(version):
    return {0: "Pre-V3", 1: "Baseline"}.get(version, f"V{version}")


def parse_version(value):
    value = value.lower()
    if value in ("baseline", "pre-v3"):
        return 1 if value == "baseline" else 0
    return int(value.removeprefix("v"))


def pack_actions(actions, count=None):
    count = len(actions) if count is None else count
    buffer = bytearray(count * _COMMAND.size)
    packed = 0
    for packed, (name, args) in enumerate(actions, 1):
        if packed > count:
            raise ValueError("too many actions for the packed buffer")
        if name == "submit":
            order_id, side, quantity, *limit = args
            command = (order_id, limit[0] if limit else 0, quantity, _SUBMIT, _SIDES.index(side))
        elif name == "cancel":
            order_id, *quantity = args
            command = (order_id, 0, quantity[0] if quantity else 0, _CANCEL, 0)
        else:
            raise ValueError(f"unsupported mixed-flow action {name}")
        _COMMAND.pack_into(buffer, (packed - 1) * _COMMAND.size, *command)
    if packed != count:
        raise ValueError("too few actions for the packed buffer")
    return (C.c_char * len(buffer)).from_buffer(buffer)


if os.name == "nt":
    _kernel = C.WinDLL("kernel32", use_last_error=True)
    _process = _kernel.GetCurrentProcess
    _thread = _kernel.GetCurrentThread
    _process.restype = _thread.restype = C.c_void_p
    _cycle_time = _kernel.QueryThreadCycleTime
    _cycle_time.argtypes = [C.c_void_p, C.POINTER(C.c_uint64)]
    _affinity = _kernel.SetThreadAffinityMask
    _affinity.argtypes = [C.c_void_p, C.c_size_t]
    _affinity.restype = C.c_size_t

    class _MemoryCounters(C.Structure):
        _fields_ = [
            ("size", C.c_uint32), ("faults", C.c_uint32),
            *((name, C.c_size_t) for name in (
                "peak_rss", "rss", "peak_paged", "paged", "peak_nonpaged", "nonpaged",
                "commit", "peak_commit", "private",
            )),
        ]

    _memory = C.WinDLL("psapi", use_last_error=True).GetProcessMemoryInfo
    _memory.argtypes = [C.c_void_p, C.POINTER(_MemoryCounters), C.c_uint32]


def pin(cpu):
    if cpu is None:
        return
    if os.name == "nt":
        if not _affinity(_thread(), 1 << cpu):
            raise C.WinError(C.get_last_error())
    else:
        os.sched_setaffinity(0, {cpu})


def cycles():
    if os.name != "nt":
        return None
    value = C.c_uint64()
    if not _cycle_time(_thread(), C.byref(value)):
        raise C.WinError(C.get_last_error())
    return value.value


def memory():
    if os.name != "nt":
        return None
    state = _MemoryCounters(size=C.sizeof(_MemoryCounters))
    if not _memory(_process(), C.byref(state), state.size):
        raise C.WinError(C.get_last_error())
    return state.private, state.peak_commit, state.peak_rss


def make_engine(version, library):
    if version in _REVISIONS:
        return historical_engine(_REVISIONS[version])
    return lambda: NativeMatchingEngine(version, library)


def new_book(factory, seed):
    book = factory()
    for order in seed:
        book.add_resting(*order)
    return book


def replay_native(book, raw, count, samples=None):
    read_fills = book._lib.qb_fill_count
    fills = 0
    times = (C.c_uint64 * _CHUNK)() if samples is not None else None
    for offset in range(0, count, _CHUNK):
        size = min(_CHUNK, count - offset)
        if times is not None:
            book._run(raw, size, offset, times)
            fills += read_fills(book._book)
            samples.extend(times[:size])
        else:
            fills += book.run_packed(raw, size, offset).fill_count
    return fills


def replay_python(calls, samples=None):
    if samples is None:
        for method, args in calls:
            method(*args)
        return
    add_sample = samples.append
    for method, args in calls:
        start = perf_counter_ns()
        method(*args)
        elapsed = perf_counter_ns() - start
        add_sample(elapsed)


def replay_once(version, factory, seed, actions, raw, latency=False):
    book = new_book(factory, seed)
    calls = None
    if version < 7 or raw is None:
        methods = {"submit": book.submit, "cancel": book.cancel}
        calls = [(methods[name], args) for name, args in actions]
    fill_count = (len(actions) + 1) // 6 * 3  # market command is the fifth event in a cycle
    samples = [] if latency else None
    start_cycles = cycles()
    start = perf_counter_ns()
    if calls is None:
        fills = replay_native(book, raw, len(actions), samples)
    else:
        replay_python(calls, samples)
        fills = fill_count  # the Python path's fills are checked in validate_native.py
    elapsed = perf_counter_ns() - start
    end_cycles = cycles()
    if fills != fill_count:
        raise RuntimeError(f"V{version} generated {fills} fills, expected {fill_count}")
    if version >= 7:
        book.close()
    return elapsed, None if start_cycles is None else end_cycles - start_cycles, samples


def distribution(values):
    total = sum(values)
    values.sort()
    count = len(values)
    return [total / count] + [
        values[(count * percentile + 999) // 1000 - 1]
        for percentile in (500, 950, 990, 999)
    ]


def memory_replay(version, seed, actions, raw, count, library):
    factory = make_engine(version, library)
    before = memory()
    book = new_book(factory, seed)
    if version < 7 or raw is None:
        methods = {"submit": book.submit, "cancel": book.cancel}
        fills = 0
        for name, args in actions:
            result = methods[name](*args)
            if name == "submit":
                fills += len(result.fills)
    else:
        fills = replay_native(book, raw, count)
    if fills != (count + 1) // 6 * 3:
        raise RuntimeError(f"V{version} generated an unexpected number of fills")
    after = memory()
    if after is None:
        return None
    return {
        "observed_fills": fills,
        "prepared_private_mib": before[0] / 2**20,
        "peak_private_mib": after[1] / 2**20,
        "peak_rss_mib": after[2] / 2**20,
        "replay_peak_extra_mib": (after[1] - before[0]) / 2**20 if after[1] > before[1] else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", nargs="+", type=int, default=[1_000_000, 7_500_000])
    parser.add_argument("--versions", nargs="+", type=parse_version, choices=range(9), default=[5, 6, 7, 8],
                        metavar="VERSION")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--latency-runs", type=int, default=3)
    parser.add_argument("--cpu", type=int)
    parser.add_argument("--library", type=Path)
    parser.add_argument("--python-api", action="store_true", help="use Python commands and results for every version")
    parser.add_argument("--verify", action="store_true", help="compare every Python result and final book before timing")
    parser.add_argument("--memory", action="store_true", help="measure process peaks in independent child runs")
    parser.add_argument("--memory-child", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if min(args.events) < 1 or args.runs < 1 or args.latency_runs < 0:
        parser.error("event counts and throughput runs must be positive, latency runs nonnegative")
    if args.verify and not args.python_api:
        parser.error("--verify requires --python-api")
    pin(args.cpu)
    for count in args.events:
        if args.memory_child:
            seed = mixed_seed(count)
            commands = mixed_actions(count, len(seed))
            version = args.versions[0]
            packed = version >= 7 and not args.python_api
            raw = pack_actions(commands, count) if packed else None
            actions = None if packed else list(commands)
            print(json.dumps(memory_replay(version, seed, actions, raw, count, args.library)))
            return
        seed, actions = mixed_workload(count)
        raw = pack_actions(actions) if not args.python_api and any(v >= 7 for v in args.versions) else None
        factories = {version: make_engine(version, args.library) for version in args.versions}
        if args.verify:
            expected = output_trace(MatchingEngine, seed, actions)
            for version, factory in factories.items():
                if output_trace(factory, seed, actions) != expected:
                    raise RuntimeError(f"{version_label(version)} differs from the Python reference")
                print(f"{count:,} {version_label(version)} results and final book match", flush=True)
            del expected
        samples = {version: [] for version in args.versions}
        tails = {version: [] for version in args.versions}
        for run in range(args.runs + args.latency_runs):
            offset = run % len(args.versions)
            for version in args.versions[offset:] + args.versions[:offset]:
                gc.collect()
                elapsed, ticks, times = replay_once(
                    version, factories[version], seed, actions, raw, latency=run >= args.runs,
                )
                if times is None:
                    samples[version].append([elapsed / 1e9, None if ticks is None else ticks / count])
                    print(f"{count:,} {version_label(version)} throughput run {run + 1}: "
                          f"{count * 1e9 / elapsed:,.0f}", flush=True)
                else:
                    tails[version].append(distribution(times))
                    print(f"{count:,} {version_label(version)} latency run {run - args.runs + 1}", flush=True)
                    del times
        submits = count // 6 * 4 + sum(i < count % 6 for i in (0, 1, 2, 4))
        del raw, actions
        for version in args.versions:
            times = [entry[0] for entry in samples[version]]
            ticks = [entry[1] for entry in samples[version] if entry[1] is not None]
            row = {
                "version": version, "label": version_label(version),
                "mode": "packed" if not args.python_api and version >= 7 else "python-api",
                "events": count, "submits": submits, "fills": (count + 1) // 6 * 3,
                "seconds": median(times), "ops_per_second": count / median(times),
                "throughput_range": [count / max(times), count / min(times)],
                "cycles_per_operation": median(ticks) if ticks else None,
                "cycles_range": [min(ticks), max(ticks)] if ticks else None,
            }
            if tails[version]:
                values = list(zip(*tails[version]))
                row["latency_ns_mean_p50_p95_p99_p999"] = list(map(median, values))
                row["p99_range_ns"] = [min(values[3]), max(values[3])]
            if args.memory:
                options = ["--memory-child", "--events", str(count), "--versions", str(version)]
                if args.library:
                    options += ["--library", str(args.library)]
                if args.cpu is not None:
                    options += ["--cpu", str(args.cpu)]
                if args.python_api:
                    options.append("--python-api")
                row["process_memory"] = json.loads(subprocess.check_output(
                    [sys.executable, "-B", __file__, *options], text=True,
                ))
            print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
