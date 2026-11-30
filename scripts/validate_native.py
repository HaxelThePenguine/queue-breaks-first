"""Differential validation of the native APIs and packed replay path."""

import argparse
from pathlib import Path
from random import Random

from benchmark_native import pack_actions
from benchmark_queue import mixed_workload
from queue_breaks_first.engine import MatchingEngine
from queue_breaks_first.native import NativeMatchingEngine


_PRICE_MAX = (1 << 63) - 1
_POLICIES = ("GTC", "IOC", "FOK", "POST_ONLY")


def outcome(engine, name, args, kwargs):
    try:
        return "value", getattr(engine, name)(*args, **kwargs)
    except (ValueError, KeyError, TypeError) as error:
        return type(error), error.args


def compare(reference, candidate, name, *args, **kwargs):
    expected = outcome(reference, name, args, kwargs)
    actual = outcome(candidate, name, args, kwargs)
    if expected != actual:
        raise AssertionError((name, args, kwargs, expected, actual))


def random_flow(candidate, random_seed, count):
    reference = MatchingEngine()
    rng = Random(random_seed)
    prices = (1, 63, 64, 65, 4095, 4096, 4097, 8191, 8192, 8193,
              90_000, 900_000, _PRICE_MAX - 1, _PRICE_MAX)
    known_ids = []
    for step in range(count):
        order_id = step - count // 2 if step % 5 else (1 << 48) + step
        quantity = rng.randint(1, 100)
        side = rng.choice(("buy", "sell"))
        price = rng.choice(prices) if step % 4 == 0 else rng.randint(1, 20_000)
        choice = rng.randrange(100)
        if known_ids and choice < 37:
            target = rng.choice(known_ids)
            if choice < 13:
                compare(reference, candidate, "cancel", target, None if choice % 2 else quantity)
            elif choice < 25:
                compare(reference, candidate, "replace", target, quantity, price if choice % 2 else None)
            elif choice < 31:
                compare(reference, candidate, "execute_resting", target, quantity)
            else:
                compare(reference, candidate, "submit", target, side, quantity, price)
        elif choice < 49:
            compare(reference, candidate, "add_resting", order_id, side, quantity, price)
            known_ids.append(order_id)
        else:
            policy = rng.choice(_POLICIES)
            limit = None if choice % 5 == 0 and policy in _POLICIES[:2] else price
            compare(reference, candidate, "submit", order_id, side, quantity, limit, time_in_force=policy)
            known_ids.append(order_id)
        if step % 29 == 0:
            compare(reference, candidate, "snapshot", step % 13)
            if known_ids:
                compare(reference, candidate, "order", rng.choice(known_ids))
    compare(reference, candidate, "snapshot")
    for order_id in known_ids:
        compare(reference, candidate, "order", order_id)
    if candidate._reference is not None:
        raise AssertionError("representable inputs unexpectedly used the reference engine")


def edge_cases(candidate):
    reference = MatchingEngine()
    # Dense bitmap word and group boundaries, sparse prices at both ends,
    # aggregate quantity beyond uint64, cancellations and FIFO after repricing.
    for order_id, price in enumerate((8_193, 1, 64, 65, 4_096, 8_192, 16_384, _PRICE_MAX), 1):
        compare(reference, candidate, "add_resting", order_id, "sell", 2, price)
    for order_id in (9, 10, 11):
        compare(reference, candidate, "add_resting", order_id, "sell", _PRICE_MAX, 64)
    compare(reference, candidate, "snapshot", 0)
    compare(reference, candidate, "snapshot", 1 << 90)
    compare(reference, candidate, "submit", 12, "buy", _PRICE_MAX, 64, time_in_force="FOK")
    compare(reference, candidate, "submit", 12, "buy", 1)
    compare(reference, candidate, "submit", 13, "buy", 1, 64, time_in_force="POST_ONLY")
    compare(reference, candidate, "submit", 13, "buy", 1, 63, time_in_force="POST_ONLY")
    compare(reference, candidate, "replace", 5, 1, 65)
    compare(reference, candidate, "replace", 5, 3)
    compare(reference, candidate, "cancel", 5, 4)
    compare(reference, candidate, "submit", 14, "buy", 5, 65)
    compare(reference, candidate, "submit", 15, "sell", 1, _PRICE_MAX, time_in_force="FOK")
    compare(reference, candidate, "submit", 15, "sell", 1, _PRICE_MAX)
    compare(reference, candidate, "snapshot")
    if candidate._reference is not None:
        raise AssertionError("edge scenarios must exercise the native book")

    # Move a populated book to arbitrary-size integers and verify native
    # history, active FIFO and wide totals survive the handoff.
    compare(reference, candidate, "add_resting", 1 << 120, "sell", 1 << 100, 1 << 110)
    compare(reference, candidate, "submit", 12, "buy", 1)
    compare(reference, candidate, "submit", 16, "buy", 1 << 95)
    compare(reference, candidate, "snapshot")
    for invalid in (False, 1.5, None):
        compare(reference, candidate, "submit", 17, "buy", invalid)


def packed_flow(candidate, events):
    seed, actions = mixed_workload(events)
    reference = MatchingEngine()
    for order in seed:
        compare(reference, candidate, "add_resting", *order)
    raw = pack_actions(actions)
    fills = 0
    chunk = 251  # commands frequently cross the batch boundary
    for offset in range(0, len(actions), chunk):
        size = min(chunk, len(actions) - offset)
        results = candidate.run_packed(raw, size, offset)
        for i in range(size):
            name, args = actions[offset + i]
            result = results[i]
            if name == "submit":
                fills += len(result.fills)
            expected = getattr(reference, name)(*args)
            if result != expected:
                raise AssertionError((offset + i, name, args, expected, result))
    compare(reference, candidate, "snapshot")
    return fills


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path)
    parser.add_argument("--events", type=int, default=20_000)
    parser.add_argument("--packed-events", type=int, default=120_000)
    args = parser.parse_args()
    for version in (7, 8):
        with NativeMatchingEngine(version, args.library) as candidate:
            edge_cases(candidate)
        for seed in range(5):
            with NativeMatchingEngine(version, args.library) as candidate:
                random_flow(candidate, seed, args.events)
        with NativeMatchingEngine(version, args.library) as candidate:
            fills = packed_flow(candidate, args.packed_events)
        print(f"V{version}: edge cases, {5 * args.events:,} randomized commands, "
              f"{args.packed_events:,} packed commands and {fills:,} packed fills agree", flush=True)


if __name__ == "__main__":
    main()
