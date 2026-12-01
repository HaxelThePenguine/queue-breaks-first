# Which Queue Breaks First?

A price-time priority matching engine with historical LOBSTER replay. It fills the best price first and uses FIFO at each price. Python V6 is the reference engine. V7 and V8 are optional C++20 engines.

## Performance

### Baseline through V8

The same 100,000-command mixed workload ran on one logical CPU. Throughput and latency are medians of three runs. Python returns objects per command. The native path takes prepared binary commands in batches and writes each result and fill to binary buffers.

| Version | Operations/s | p50 | p95 | p99 |
| --- | ---: | ---: | ---: | ---: |
| [Baseline](https://github.com/HaxelThePenguine/queue-breaks-first/commit/623d8d7) | 14,295 | 85.30 µs | 155.50 µs | 160.40 µs |
| [V2](https://github.com/HaxelThePenguine/queue-breaks-first/commit/91d2b85) | 14,250 | 85.20 µs | 155.40 µs | 160.20 µs |
| [Pre-V3](https://github.com/HaxelThePenguine/queue-breaks-first/commit/0fec71d) | 14,284 | 85.20 µs | 155.20 µs | 160.10 µs |
| [V3](https://github.com/HaxelThePenguine/queue-breaks-first/commit/5728df6) | 330,128 | 3.00 µs | 6.80 µs | 6.90 µs |
| [V4](https://github.com/HaxelThePenguine/queue-breaks-first/commit/0a850db) | 344,202 | 3.00 µs | 5.70 µs | 5.90 µs |
| [V5](https://github.com/HaxelThePenguine/queue-breaks-first/commit/0bc2a3e) | 361,664 | 3.00 µs | 5.10 µs | 5.20 µs |
| [V6](https://github.com/HaxelThePenguine/queue-breaks-first/commit/bc76744) | 429,890 | 2.60 µs | 4.40 µs | 4.60 µs |
| **V7** | **9,069,390** | 0.10 µs | 0.20 µs | 0.30 µs |
| **V8** | **60,698,027** | 0.10 µs | 0.10 µs | 0.10 µs |

### Long replay

The long run contains **5 million submitted orders** and **2.5 million cancellations**. Each version emits **3.75 million fills**.

| Version | Ops/s at 1M commands | Ops/s at 7.5M commands | Time for 7.5M commands | p99 at 7.5M commands |
| --- | ---: | ---: | ---: | ---: |
| V5 | 361,295 | 360,748 | 20.790 s | 5.20 µs |
| V6 | 429,389 | 429,231 | 17.473 s | 4.60 µs |
| **V7** | **9,542,722** | **9,174,168** | **0.818 s** | 0.20 µs |
| **V8** | **63,580,066** | **61,843,837** | **0.121 s** | 0.10 µs |

### Python integration

Each row measures a different path. Input packing plus replay uses one million commands. The object-output paths use 120,000 commands.

| Timed path | V7 | V8 |
| --- | ---: | ---: |
| Pack prepared Python commands and replay with binary output | 1.52M ops/s | 1.77M ops/s |
| Replay packed commands and decode every result into Python objects | 291K ops/s | 295K ops/s |
| Call the Python API once per command | 190K ops/s | 203K ops/s |

Hardware, throughput ranges, memory, full latency percentiles and validation are in the [benchmark report](docs/native-performance.md). The native latency timer has 100 ns resolution on the measured host.

<details>
<summary>Historical benchmarks by scenario through V6</summary>

Median µs per operation unless marked ms. The first four rows use 9 runs through V3 and a separate 13-run comparison for V4. The sweep rows through V4 come from one 13-run comparison. V5 and V6 each come from a separate 13-run comparison with their predecessor. All runs used Windows, Python 3.12.14 and an Intel Core Ultra 7 155H, with setup and output checks outside the timer.

| Workload | [Baseline](https://github.com/HaxelThePenguine/queue-breaks-first/commit/623d8d7) | [V2](https://github.com/HaxelThePenguine/queue-breaks-first/commit/91d2b85) | [Pre-V3](https://github.com/HaxelThePenguine/queue-breaks-first/commit/0fec71d) | V3 | V4 | V5 | V6 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Long FIFO · 100 market orders, 100,000 orders at one price | 1,478.045 | 3.139 | 3.191 | 2.557 | 2.186 | 1.939 | 1.869 |
| Deep book · 2,000 market orders, 4,096 levels per side | 587.500 | 577.009 | 579.729 | 2.512 | 2.410 | 2.076 | 1.745 |
| Deep book · 2,000 top-5 snapshots, 4,096 levels per side | 681.092 | 677.398 | 678.435 | 2.442 | 1.633 | 1.515 | 1.583 |
| Mixed · 12,000 inserts, sweeps and cancels, 1,024 initial levels per side | 49.076 | 48.923 | 48.638 | 2.111 | 2.055 | 1.925 | 1.614 |
| Full sweep · one buy fills 50,000 orders at one price | 40.94 ms | 42.72 ms | 42.78 ms | 42.78 ms | 33.31 ms | 27.47 ms | 20.52 ms |
| Partial sweep · one buy fills 40,000 of 50,000 orders at one price | 32.58 ms | 33.65 ms | 34.12 ms | 33.98 ms | 25.25 ms | 18.29 ms | 18.14 ms |

- **V2** reads the oldest order directly from the price queue.
- **V3** keeps prices in order so the engine can find the best bid and ask immediately.
- **V4** reads orders straight from each queue and removes a fully filled price level in one step.
- **V5** stores each fill in a smaller record and writes its fields directly.
- **V6** updates the remaining quantity on the internal order and returns an immutable copy on read.

In the paired V5 runs, V4 took 35.89 ms for the full sweep and 24.63 ms for the partial sweep. Holding 50,000 fills took 5.34 MiB of traced Python memory in V4 and 3.81 MiB in V5.

In the paired V6 runs, V5 took 20.57 ms for the full sweep and 18.32 ms for the partial sweep. Across 30,000 partial fills on one order, V5 and V6 took 2.134 and 1.680 µs per fill with one final read, and 2.296 and 2.293 µs with a read after each fill.

Deep and mixed books start with shuffled price levels. The mixed workload opens and removes levels at the best price and inside the book. Inserting or removing an interior level can shift entries in V3's price index.

To reproduce the first four rows through V3, run `python scripts/benchmark_queue.py --compare` from commit `5728df6` with the listed commits in local Git history. The original 2026-11-17 long-FIFO measurements were 1,354 µs for the baseline and 2.7 µs for V2.

</details>

<details>
<summary>Earlier throughput, latency and memory measurements through V6</summary>

Run `python scripts/benchmark_tail.py --compare --runs 1` from the repository root with the package installed and the historical commits available locally. Each version receives the same deterministic mixed flow, with 1,024 initial levels per side. The mix is approximately 50% limit inserts, 17% market sweeps, 17% partial cancels and 17% full cancels.

| Version | Events | Throughput | p50 | p95 | p99 | Peak traced memory |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline | 100,000 | 15,065 events/s | 85.60 µs | 160.80 µs | 188.20 µs | 3.86 MiB |
| V2 | 100,000 | 13,792 events/s | 86.30 µs | 170.40 µs | 205.00 µs | 3.86 MiB |
| Pre-V3 | 100,000 | 20,867 events/s | 55.30 µs | 116.20 µs | 124.30 µs | 3.86 MiB |
| V3 | 100,000 | 462,263 events/s | 2.00 µs | 4.70 µs | 5.10 µs | 3.94 MiB |
| V4 | 100,000 | 491,241 events/s | 2.00 µs | 3.90 µs | 4.20 µs | 3.89 MiB |
| V5 | 100,000 | 518,942 events/s | 2.00 µs | 3.50 µs | 3.80 µs | 3.89 MiB |
| V6 | 100,000 | 641,316 events/s | 1.70 µs | 2.80 µs | 3.10 µs | 3.83 MiB |
| Baseline | 1,000,000 | 19,818 events/s | 56.20 µs | 120.20 µs | 136.70 µs | 49.36 MiB |
| V2 | 1,000,000 | 20,046 events/s | 56.60 µs | 122.10 µs | 159.70 µs | 49.36 MiB |
| Pre-V3 | 1,000,000 | 19,986 events/s | 56.40 µs | 120.00 µs | 131.10 µs | 49.36 MiB |
| V3 | 1,000,000 | 318,613 events/s | 3.00 µs | 6.80 µs | 7.70 µs | 49.44 MiB |
| V4 | 1,000,000 | 323,362 events/s | 2.20 µs | 4.30 µs | 4.90 µs | 49.39 MiB |
| V5 | 1,000,000 | 503,763 events/s | 2.10 µs | 3.80 µs | 4.60 µs | 49.39 MiB |
| V6 | 1,000,000 | 598,626 events/s | 1.90 µs | 3.30 µs | 4.30 µs | 49.33 MiB |

This comparison uses one throughput pass, one per-command latency pass and one memory pass per version and workload size. The latency timer includes clock overhead. The memory pass uses `tracemalloc` from book setup through the end of replay, with input commands prepared before tracing.

Per-command latency at 1,000,000 events, shown as p95 / p99 in µs.

| Version | Limit insert | Market sweep | Partial cancel | Full cancel |
| --- | ---: | ---: | ---: | ---: |
| Baseline | 71.40 / 84.40 | 137.70 / 154.10 | 1.70 / 2.10 | 1.10 / 1.50 |
| V2 | 91.60 / 115.70 | 163.60 / 209.60 | 2.00 / 2.70 | 1.40 / 2.00 |
| Pre-V3 | 69.50 / 76.20 | 132.50 / 145.40 | 1.50 / 1.80 | 1.00 / 1.30 |
| V3 | 3.70 / 4.40 | 7.70 / 9.40 | 1.60 / 1.80 | 1.70 / 2.00 |
| V4 | 2.80 / 3.50 | 4.90 / 5.90 | 1.20 / 1.50 | 1.20 / 1.40 |
| V5 | 2.90 / 3.90 | 4.50 / 6.00 | 1.20 / 1.70 | 1.20 / 1.60 |
| V6 | 2.50 / 4.20 | 3.80 / 6.50 | 0.60 / 1.00 | 1.20 / 2.20 |

### V6 five-run reference

Run `python scripts/benchmark_tail.py` from the repository root with the package installed. This scales the mixed workload to 100,000 and 1,000,000 operations on one book with 1,024 initial levels per side. The mix is approximately 50% limit inserts, 17% market sweeps, 17% partial cancels and 17% full cancels.

| Events | Throughput | p50 | p95 | p99 | Peak traced memory |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 100,000 | 621,142 events/s | 1.70 µs | 3.00 µs | 3.30 µs | 3.83 MiB |
| 1,000,000 | 619,435 events/s | 1.80 µs | 3.10 µs | 3.50 µs | 49.33 MiB |

| Command at 1,000,000 events | p95 | p99 |
| --- | ---: | ---: |
| Limit insert | 2.30 µs | 2.70 µs |
| Market sweep | 3.50 µs | 4.20 µs |
| Partial cancel | 0.60 µs | 0.60 µs |
| Full cancel | 1.10 µs | 1.30 µs |

Measured on Windows with Python 3.12.14 and the Intel Core Ultra 7 155H. Throughput and per-command percentiles are medians of five runs in separate passes. The latency timer includes clock overhead. A third pass uses `tracemalloc` to capture peak Python allocations from book setup through the end of replay, with input commands prepared before tracing.

</details>

## Quickstart

```bash
python -m pip install -e ".[dev]"
python scripts/match_orders.py
python scripts/replay_book.py --source demo --strict
python -m pytest
```

The matching demo buys 210 units, taking 160 at the best ask in FIFO order and 50 at the next price. Both demos save JSON reports in `reports/`.

### Build V7 and V8

With GCC and an editable installation, build the shared library and check both engines against the Python reference.

```bash
python scripts/build_native.py --lto
python scripts/validate_native.py
```

Select the engine when creating the book.

```python
from queue_breaks_first.native import NativeMatchingEngine

with NativeMatchingEngine(version=8) as book:
    book.submit(1, "sell", 10, price=100)
    result = book.submit(2, "buy", 3)
```

See the [build and benchmark instructions](docs/native-performance.md#build-and-validate) for the profile-guided build and the packed API.

## Order types

Prices and quantities are integers. The engine supports limit and market orders, partial fills, cancellations and replacements.

- **GTC** executes available quantity and leaves the remainder on the book.
- **IOC** executes available quantity and cancels the remainder. Market orders use IOC.
- **FOK** executes the full quantity immediately or cancels the order.
- **Post-only** rests on the book and is rejected if it would execute immediately.

## Historical data

```bash
python scripts/download_sample.py AAPL
python scripts/replay_book.py --source lobster --ticker AAPL
```

The offline demo uses synthetic data. Historical replay reports missing order IDs and adjustments to the visible book.

[Engine and replay](docs/engine.md) · [Data](data/README.md)
