# Native engines

The reference Python API is still `queue_breaks_first.engine.MatchingEngine`. The optional native engines implement the same order entry, FIFO matching, time-in-force, cancellation, replacement, resting execution and snapshot operations. Each book has a single writer. Inputs requiring Python's arbitrary-size integers are handed off to the reference engine with the live queues and the complete used-ID history. Native level totals use 128-bit arithmetic.

## Architecture

- **V7** moves command execution into C++20. An indexed arena keeps each live order in a reusable slot with its FIFO links. A lifetime ID hash maps to active slots or a used marker. Ordered price maps handle the full price range. Packed input and output buffers amortize the call from Python across a batch. All commands are applied in order and each fill is emitted in order.
- **V8** adds a specialized partial-head path to the side-specialized matcher. Paged ID slots replace hashing within a bounded dense ID range. Each side caches its best dense price and uses a three-level bitmap to find an active predecessor. The leaf words are 64-byte aligned. A sparse ordered map participates in price selection outside the dense window. This keeps matching exact when prices jump or IDs are negative or sparse.
- Native batches reuse command result and fill buffers. Results can be consumed as packed records or decoded into the Python API's immutable result objects. Throughput measures production of those native records. Python object construction and input packing are separate workloads.

Both backends share the matcher and differ in how they index IDs and prices, plus V8's specialized partial-head path. An inactive slot is unlinked before reuse. Replacement that changes price or increases quantity loses FIFO priority. A failed FOK consumes the ID and a rejected post-only command leaves it available.

## Build and validate

From the repository root with an editable package installation and GCC available:

```text
python scripts/build_native.py --lto
python scripts/validate_native.py --packed-events 1000000
```

The benchmarked profile-guided library is built with:

```text
python scripts/build_native.py --name pgo --lto --profile generate
python scripts/benchmark_native.py --events 900000 --versions 7 8 --runs 2 --latency-runs 1 --cpu 2 --library build/native/pgo.dll
python scripts/validate_native.py --events 3000 --packed-events 12000 --library build/native/pgo.dll
python scripts/build_native.py --name pgo --lto --profile use
python scripts/validate_native.py --packed-events 1000000 --library build/native/pgo.dll
```

The default build targets the local machine with `-march=native`. On this Windows host, the compiled library is `build/native/matching.dll`. The `NativeMatchingEngine(version=7)` and `NativeMatchingEngine(version=8)` classes select the corresponding backend. Pass `library="build/native/pgo.dll"` to use the trained build.

The packed API accepts a ctypes byte array with little-endian `<qqqII` records in the order ID, price, quantity, operation, flags. Operation codes 0–3 are submit, add resting, cancel and replace. The side is bit 0 (buy is zero). The policy in the remaining bits is 0 for GTC, 1 for IOC, 2 for FOK and 3 for post-only. A zero price means market for a submit or keep the current price for a replace. A zero cancel quantity removes the full order. Keep the input buffer unchanged while reading the borrowed results. Consume those results before applying another command to the same book. The object-based API remains available after migration to the Python reference.

## Measurement boundary

The mixed command generator is shared with the historical benchmark. The long replay has **7,500,000 inbound operations**, including **5,000,000 submitted orders**, **2,500,000 cancellations** and **3,750,000 emitted fills**. Each run starts with a fresh book and 1,024 seeded levels per side. Input preparation and seeding occur before timed processing. The book stays live through the full replay. Native batches are 4,096 commands and include the Python call per batch, native execution and result production. The Python versions invoke their normal methods with prebound arguments.

Throughput runs have no per-command timer. Latency runs time each command separately and include the timer overhead. Memory runs use fresh process peaks for private committed memory on Windows and report the growth above the prepared input where observable. Thread cycle counts are reported from Windows `QueryThreadCycleTime` in the throughput runs.

The architecture uses ideas from pooled FIFO queues, dense and sparse price ladders, and cache-sized batches. Matching retains a sequential dependency on the current book, so the batch boundary moves and buffers records without reordering commands. [Exchange-core direct book](https://github.com/exchange-core/exchange-core/blob/master/src/main/java/exchange/core2/core/orderbook/OrderBookDirectImpl.java) · [Mansoor Mamnoon's order book](https://github.com/mansoor-mamnoon/limit-order-book#design--performance-choices) · [MonetDB/X100](https://ir.cwi.nl/pub/16497/) · [Adaptive Radix Tree](https://portal.fis.tum.de/en/publications/the-adaptive-radix-tree-artful-indexing-for-main-memory-databases/)

## Common Python API comparison

The README uses a repeat on one 100,000-command flow. All nine versions invoke the same Python methods once per command and return Python results. Every result and final snapshot matched the V6 reference before timing. The workload contains 66,667 submitted orders and 49,998 fills. Windows, CPython 3.12.14, GCC 13.2.0 with PGO, Intel Core Ultra 7 155H and logical CPU 2. Throughput and latency are medians of three independent runs.

```text
python scripts/benchmark_native.py --events 100000 --versions Baseline V2 Pre-V3 V3 V4 V5 V6 V7 V8 --python-api --verify --runs 3 --latency-runs 3 --cpu 2 --library build/native/pgo.dll
python scripts/benchmark_native.py --events 100000 --versions V7 V8 --runs 3 --latency-runs 0 --cpu 2 --library build/native/pgo.dll
```

| Version | Python API ops/s | Throughput range | Mean µs | p50 µs | p95 µs | p99 µs | p99.9 µs |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline | 13,614 | 11,994–14,040 | 74.551 | 86.800 | 168.900 | 193.800 | 244.300 |
| V2 | 14,049 | 13,235–14,326 | 71.440 | 85.000 | 157.300 | 175.900 | 211.600 |
| Pre-V3 | 14,181 | 13,050–14,378 | 71.412 | 85.100 | 156.300 | 176.600 | 220.100 |
| V3 | 326,931 | 313,388–327,345 | 3.148 | 3.000 | 6.800 | 7.400 | 11.500 |
| V4 | 346,375 | 321,838–349,280 | 3.051 | 3.000 | 6.200 | 6.500 | 10.600 |
| V5 | 358,557 | 329,729–362,831 | 2.877 | 3.000 | 5.100 | 5.700 | 9.500 |
| V6 | 427,886 | 412,963–428,792 | 2.427 | 2.600 | 4.500 | 4.800 | 8.800 |
| V7 | 185,304 | 177,337–187,345 | 5.551 | 5.100 | 8.300 | 9.000 | 14.000 |
| V8 | 193,173 | 191,867–196,769 | 5.557 | 5.100 | 8.600 | 9.000 | 13.500 |

The second command uses the same workload with prepared binary input and binary output. It includes a native call per batch.

| Version | Packed ops/s | Throughput range |
| --- | ---: | ---: |
| V7 | 8,736,906 | 8,660,033–9,183,917 |
| V8 | 56,246,133 | 55,629,729–61,587,732 |

## Paired measurements

Intel Core Ultra 7 155H, Windows, CPython 3.12.14 and GCC 13.2.0. All runs used logical CPU 2. Throughput and latency are medians of three independent runs with rotating version order. Memory is one independent pass per version and workload size. The absolute peak includes prepared Python tuples for V5/V6 or a packed buffer for V7/V8. The replay column is growth above the prepared private commit. These measurements use a different CPU affinity and output boundary from the historic published tables.

```text
python scripts/benchmark_native.py --events 1000000 7500000 --runs 3 --latency-runs 3 --memory --cpu 2 --library build/native/pgo.dll
```

### Baseline through V8 on 100,000 commands

The flow contains 66,667 submitted orders and 49,998 fills. The change column compares each version to the previous row.

```text
python scripts/benchmark_native.py --events 100000 --versions Baseline V2 Pre-V3 V3 V4 V5 V6 V7 V8 --runs 3 --latency-runs 3 --memory --cpu 2 --library build/native/pgo.dll
```

| Version | Ops/s | Throughput range | Seconds | Thread cycles/op | Peak private MiB | Replay growth MiB | Change |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline | 14,295 | 14,280–14,298 | 6.9956 | 208,922.4 | 35.87 | 4.88 | — |
| V2 | 14,250 | 14,243–14,274 | 7.0174 | 209,555.7 | 35.42 | 4.70 | -0.3% |
| Pre-V3 | 14,284 | 14,245–14,317 | 7.0007 | 209,069.6 | 35.70 | 4.66 | 0.2% |
| V3 | 330,128 | 328,554–331,028 | 0.3029 | 9,044.4 | 34.81 | 4.20 | 2,211.1% |
| V4 | 344,202 | 343,858–346,134 | 0.2905 | 8,673.7 | 35.07 | 2.68 | 4.3% |
| V5 | 361,664 | 359,503–361,987 | 0.2765 | 8,256.9 | 35.45 | 3.38 | 5.1% |
| V6 | 429,890 | 421,525–431,793 | 0.2326 | 6,948.3 | 35.05 | 3.77 | 18.9% |
| V7 | 9,069,390 | 8,672,275–9,268,871 | 0.0110 | 328.8 | 20.71 | 3.72 | 2,009.7% |
| V8 | 60,698,027 | 55,404,732–62,601,728 | 0.0016 | 48.2 | 19.63 | 1.88 | 569.3% |

| Version | Mean µs | p50 µs | p95 µs | p99 µs | p99.9 µs | p99 range µs |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline | 70.452 | 85.300 | 155.500 | 160.400 | 199.300 | 159.900–160.700 |
| V2 | 70.353 | 85.200 | 155.400 | 160.200 | 195.500 | 159.700–160.300 |
| Pre-V3 | 70.311 | 85.200 | 155.200 | 160.100 | 189.900 | 160.100–165.700 |
| V3 | 3.122 | 3.000 | 6.800 | 6.900 | 11.300 | 6.900–7.000 |
| V4 | 2.957 | 3.000 | 5.700 | 5.900 | 10.400 | 5.900–5.900 |
| V5 | 2.839 | 3.000 | 5.100 | 5.200 | 9.400 | 5.200–5.200 |
| V6 | 2.422 | 2.600 | 4.400 | 4.600 | 8.600 | 4.500–4.600 |
| V7 | 0.142 | 0.100 | 0.200 | 0.300 | 0.500 | 0.300–0.300 |
| V8 | 0.054 | 0.100 | 0.100 | 0.100 | 0.200 | 0.100–0.100 |

### One million inbound commands

The flow contains 666,667 submitted orders and 499,998 fills.

| Version | Ops/s | Throughput range | Seconds | Thread cycles/op | Peak private MiB | Replay growth MiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| V5 | 361,295 | 351,608–364,137 | 2.768 | 8,264.9 | 240.71 | 50.23 |
| V6 | 429,389 | 419,500–429,701 | 2.329 | 6,953.7 | 240.82 | 49.10 |
| V7 | 9,542,722 | 8,801,585–9,571,109 | 0.105 | 312.6 | 72.29 | 28.01 |
| V8 | 63,580,066 | 60,334,009–64,421,367 | 0.016 | 47.0 | 48.82 | 4.08 |

| Version | Mean µs | p50 µs | p95 µs | p99 µs | p99.9 µs | p99 range µs |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| V5 | 2.859 | 3.000 | 5.100 | 5.200 | 9.900 | 5.100–5.400 |
| V6 | 2.417 | 2.600 | 4.400 | 4.500 | 8.500 | 4.500–4.500 |
| V7 | 0.144 | 0.100 | 0.200 | 0.200 | 0.500 | 0.200–0.200 |
| V8 | 0.054 | 0.100 | 0.100 | 0.100 | 0.200 | 0.100–0.100 |

### Five million submitted orders

All four versions produced 3,750,000 fills from 7,500,000 inbound commands.

| Version | Ops/s | Throughput range | Seconds | Thread cycles/op | Peak private MiB | Replay growth MiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| V5 | 360,748 | 359,752–361,608 | 20.790 | 8,277.4 | 1,533.61 | 194.16 |
| V6 | 429,231 | 427,410–429,269 | 17.473 | 6,957.0 | 1,533.35 | 193.93 |
| V7 | 9,174,168 | 9,151,618–9,261,330 | 0.818 | 325.3 | 453.09 | 209.41 |
| V8 | 61,843,837 | 61,300,202–62,462,158 | 0.121 | 48.2 | 265.07 | 21.74 |

| Version | Mean µs | p50 µs | p95 µs | p99 µs | p99.9 µs | p99 range µs |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| V5 | 2.847 | 3.000 | 5.100 | 5.200 | 9.200 | 5.200–5.200 |
| V6 | 2.410 | 2.600 | 4.400 | 4.600 | 8.500 | 4.600–4.600 |
| V7 | 0.147 | 0.100 | 0.200 | 0.200 | 0.400 | 0.200–0.200 |
| V8 | 0.054 | 0.100 | 0.100 | 0.100 | 0.100 | 0.100–0.100 |

On the long flow, the throughput gains over the predecessor were 19.0% for V6, 2,037.3% for V7 and 574.1% for V8. The native per-command timer reports samples in 100 ns increments on this machine. Sub-tick averages include the timer and reflect quantization across samples.

## Profiling and experiments

The V6 profile ran 120,000 commands. Python `_submit` spent 144 ms in its own code, `require_integer` spent 70 ms, `submit` spent 66 ms outside its callees, and `_rest` spent 60 ms. These are profiler timings from a separate 675 ms run. They identified repeated validation, dispatch and object creation as places to remove work. A separate throughput pass measured the actual thread-cycle change after moving that work into the native core.

Seven rotated runs per build on one million commands gave the following results in millions of ops/s. The sparse case used 240,000 commands, multiplying prices by 31 and spreading the signed IDs. It exercises the ordered sparse ladder and hash fallback.

| Build | Dense V7 | Dense V8 | Sparse V7 | Sparse V8 |
| --- | ---: | ---: | ---: | ---: |
| Native + LTO | 8.12 | 49.48 | 7.44 | 8.91 |
| x86-64-v2 | 8.02 | 49.99 | 7.38 | 8.60 |
| Native without LTO | 8.08 | 50.04 | 7.48 | 8.75 |
| Native + LTO + software prefetch | 8.15 | 49.28 | 7.57 | 8.56 |
| Native + LTO + two-command unroll | 8.11 | 48.55 | 7.52 | 8.86 |
| Native + LTO + PGO | 9.48 | 63.16 | 8.59 | 8.67 |

PGO improved dense V8 throughput by about 28% over the untrained native + LTO build. Sparse V8 ranges overlapped and its median was slightly lower with PGO. Manual input prefetch and two-command unrolling produced no stable gain. Sequential command loads already form a regular stream, and the next match still depends on the state left by the preceding command. Those are plausible reasons, since the instruction and cache counters were unavailable. Disassembly confirmed vector moves for fixed-size data and `lzcnt`, `shlx` and `bzhi` in bitmap traversal. SIMD executes data movement while order-book mutations remain sequential.

### What accounts for V8's gain

Seven runs of the untrained native + LTO build on one million commands isolated individual changes. The complete V8 delivered 50.38M ops/s and 59.3 thread cycles/op. Replacing only the bitmap price ladder with V7's tree dropped throughput to 12.92M and raised cycles to 231.0. Replacing only the paged ID index with V7's hash gave 15.69M and 190.4 cycles. Removing only the partial-head fast path gave 51.68M and 57.8 cycles, with overlapping throughput ranges. The dominant gain comes from the two indexes.

On the PGO build, seven runs gave 31.18M ops/s at 128 commands per batch, 56.44M at 1,024, 63.33M at 4,096 and 63.75M at 16,384. The ranges overlapped at the two largest settings. The reported throughput uses 4,096 to retain a smaller result buffer.

### Remaining costs

Across three one-million-command runs starting from prepared Python tuples, input packing plus replay reached 1.52M ops/s on V7 and 1.77M on V8. Decoding every result into Python objects on a separate 120,000-command case took throughput to 291K and 295K ops/s respectively. Calling the regular Python methods individually gave 190K and 203K ops/s. The native benchmark writes all order results and fills into typed buffers. Input encoding and Python object construction dominate at the boundary when the caller uses those paths.

Within the native engine, the sparse workload puts ordered tree and hash lookups back on the critical path. On the dense workload, serial book mutations still limit instruction-level parallelism. Each command reads a 32-byte input and writes a 40-byte result, plus 40 bytes per generated fill. The output buffers are reused within the benchmark, so these record sizes describe data moved by the algorithm and do not estimate DRAM traffic.

Windows listed the PMU events. Its NT Kernel Logger returned access denied (0x5) for a strict ETW capture, including when retried outside the sandbox. IPC, LLC misses and branch mispredictions therefore have no measured values in this report. Windows thread cycle counts come from a separate supported API. [ETW PMU capture](https://learn.microsoft.com/en-us/windows-hardware/test/wpt/recording-pmu-events) · [QueryThreadCycleTime](https://learn.microsoft.com/en-us/windows/win32/api/realtimeapiset/nf-realtimeapiset-querythreadcycletime)

## Validation

The existing Python suite passed all 84 tests. For each native backend the optimized build matched the reference on 200,000 randomized commands across five seeds, one million packed commands with 499,998 fills, periodic and final book state, and adversarial cases. These include signed and sparse IDs, duplicate IDs after cancellation or rejected FOK, price shifts beyond the bitmap range, oversized aggregate quantities, FIFO after replacement and fallback to arbitrary-size integers on a populated book. A separate C++ build with libstdc++ assertions also passed 30,000 randomized and 120,000 packed commands per backend.
