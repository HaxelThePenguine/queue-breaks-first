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

Median µs per operation across 9 runs on Windows, Python 3.12.14, Intel Core Ultra 7 155H (2026-11-30). Identical synthetic workloads, with book setup and output checks outside the timer.

| Workload | [Baseline](https://github.com/HaxelThePenguine/queue-breaks-first/commit/623d8d7) | [V2](https://github.com/HaxelThePenguine/queue-breaks-first/commit/91d2b85) | [Pre-V3](https://github.com/HaxelThePenguine/queue-breaks-first/commit/0fec71d) | V3 |
| --- | ---: | ---: | ---: | ---: |
| Long FIFO · 100 market orders, 100,000 orders at one price | 1,478.045 | 3.139 | 3.191 | 2.557 |
| Deep book · 2,000 market orders, 4,096 levels per side | 587.500 | 577.009 | 579.729 | 2.512 |
| Deep book · 2,000 top-5 snapshots, 4,096 levels per side | 681.092 | 677.398 | 678.435 | 2.442 |
| Mixed · 12,000 inserts, sweeps and cancels, 1,024 initial levels per side | 49.076 | 48.923 | 48.638 | 2.111 |

- **V2** reads the oldest order directly from the price queue.
- **V3** keeps prices in order so the engine can find the best bid and ask immediately.
- **V4** reads orders straight from each queue and removes a fully filled price level in one step.

Deep and mixed books start with shuffled price levels. The mixed workload opens and removes levels at the best price and inside the book. Inserting or removing an interior level can shift entries in V3's price index.

To reproduce the table, run `python scripts/benchmark_queue.py --compare` from the V3 commit (`5728df6`) with the listed commits in local Git history. The original 2026-11-17 long-FIFO measurements were 1,354 µs for the baseline and 2.7 µs for V2.

[Engine and replay](docs/engine.md) · [Data](data/README.md)
