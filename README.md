# Which Queue Breaks First?

A price-time priority order book with historical LOBSTER replay. [V6 uses Python](src/queue_breaks_first/engine.py). [V7 and V8 use C++20](native/engine.cpp) behind the [same Python API](src/queue_breaks_first/native.py).

## Benchmarks

Same 100,000 commands, same book and median of three runs. The benchmark checked every result, all 49,998 fills and the final book against V6 before timing.

| Version | Python API ops/s | Python p95 | Python p99 | Packed core ops/s |
| --- | ---: | ---: | ---: | ---: |
| Baseline | 13,614 | 168.9 µs | 193.8 µs | — |
| V2 | 14,049 | 157.3 µs | 175.9 µs | — |
| Pre-V3 | 14,181 | 156.3 µs | 176.6 µs | — |
| V3 | 326,931 | 6.8 µs | 7.4 µs | — |
| V4 | 346,375 | 6.2 µs | 6.5 µs | — |
| V5 | 358,557 | 5.1 µs | 5.7 µs | — |
| V6 | 427,886 | 4.5 µs | 4.8 µs | — |
| V7 | 185,304 | 8.3 µs | 9.0 µs | 8,736,906 |
| V8 | 193,173 | 8.6 µs | 9.0 µs | 56,246,133 |

The **Python API** returns Python objects on every call. The **packed core** uses batches and binary results, with input encoding and Python object conversion outside the timer. **V6 leads through the Python API. V8 leads on the packed path.**

On 7.5 million commands, including 5 million submitted orders, V7 reached **9.17M ops/s** and V8 **61.84M ops/s** through the packed core. [Full results and reproduction](docs/native-performance.md) · [Earlier benchmark tables](docs/benchmark-history.md)

## Quickstart

```bash
python -m pip install -e ".[dev]"
python scripts/match_orders.py
python scripts/replay_book.py --source demo --strict
python -m pytest
```

V6 is the default. To use V7 or V8, build the C++20 shared library with GCC and choose the version with `--engine`.

```bash
python scripts/build_native.py --lto
python scripts/match_orders.py --engine 7
python scripts/replay_book.py --source demo --strict --engine 8
python -m pytest --require-native
```

The same suite runs on V6, V7 and V8. It covers matching, historical replay and the command-line tools. The native tests also compare packed output with the Python reference. CI builds the library and requires all three engines.

## Engine differences

- **V6** uses Python with in-place updates to resting orders.
- **V7** uses C++ with indexed FIFO queues and ordered price trees.
- **V8** adds price bitmaps and direct indexing for dense order IDs.

All three support partial fills, cancellation and replacement, and GTC, IOC, FOK and post-only policies. Prices and quantities are integers. The native Python API falls back to V6 for integers outside its signed 64-bit range.

## Historical data

```bash
python scripts/download_sample.py AAPL
python scripts/replay_book.py --source lobster --ticker AAPL
```

The bundled demo uses synthetic data. Historical replay reports missing order IDs and adjustments to the visible book. [Engine and replay](docs/engine.md) · [Data](data/README.md)
