# Which Queue Breaks First?

A FIFO matching engine with historical LOBSTER replay. The best price fills first. At the same price, the oldest order goes first.

Prices and quantities are integers. The engine supports partial fills, cancellations and replacements.

## Order types

**Limit orders** buy at a specified price or lower, or sell at a specified price or higher.

**Market orders** execute at the best available prices and cancel any unfilled quantity (IOC).

Limit orders support four execution policies:

- **GTC — Good Till Cancelled:** execute available quantity and leave the remainder in the book until filled or cancelled.
- **IOC — Immediate Or Cancel:** execute available quantity immediately and cancel the remainder.
- **FOK — Fill Or Kill:** execute the full quantity immediately or cancel the entire order.
- **Post-only:** join the book without taking liquidity. The order is rejected if it would execute immediately.

## Quickstart

```bash
python -m pip install -e ".[dev]"
python scripts/match_orders.py
python scripts/replay_book.py --source demo --strict
python -m pytest
```

The matching demo buys 210 units, taking 160 at the best ask in FIFO order and 50 at the next price. Both demos save JSON reports in `reports/`.

## Historical data

```bash
python scripts/download_sample.py AAPL
python scripts/replay_book.py --source lobster --ticker AAPL
```

The offline demo uses synthetic data. Historical replay reports missing order IDs and adjustments to the visible book.

## Performance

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

[Engine and replay](docs/engine.md) · [Data](data/README.md)
