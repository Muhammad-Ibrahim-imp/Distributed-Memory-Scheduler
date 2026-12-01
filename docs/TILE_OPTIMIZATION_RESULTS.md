# Tile transfer experiments

The comparison starts at commit `82ac957`. The host ran Windows 11, Python 3.12.10 and NumPy 2.5.5. The network tests used an authenticated coordinator and three independent resource-node processes on that host.

The full regression suite on the optimized code passed 545 tests with 2 skipped, including the TLS integration tests.

## Image serialization

The framework image adapter calls `pack_array` when it prepares tiles. Previously, packing created a full temporary bytes object and copied it again to append the header. Joining the header with a byte view of the contiguous array writes the same wire format with one fewer tile-sized allocation. Strided inputs still need conversion to contiguous storage. The separate distributed image adapter uses a different encoding.

Packing one contiguous 4 MiB uint8 array 30 times averaged **5.979 ms** per call with the old implementation and **4.246 ms** with the new one. Peak allocation tracked by Python fell from **8 MiB to 4 MiB**. The timing covers serialization only. Compatibility tests compare bytes to the original encoder for strided, scalar, empty, datetime and big-endian inputs.

## Matrix decoding and accumulation

The matrix adapter now reads tiles as NumPy views over the immutable DSM response bytes. Its consumers either multiply the tiles or copy them into a separately owned result matrix. Client-side multiplication also reuses the first product as the accumulator for subsequent products. Distributed workers already decoded their own block inputs without copying.

For six alternating pairs we prepared the same two seeded 768 × 768 float64 matrices (seed 20261201, tile width 128) using a fresh in-memory test DSM for each run. The timer and Python allocation tracer covered `execute` plus `collect_result`. Each result matched `a @ b`. The committed baseline and candidate ran in the same process.

| Implementation | Times in seconds | Median | Median peak traced bytes |
|---|---|---:|---:|
| Baseline | .1119, .1259, .1329, .1168, .1443, .1252 | .1255 s | 9,728,752 |
| Optimized | .1066, .0984, .1128, .0955, .1067, .1108 | .1067 s | 9,467,067 |

The median for this client-side stage fell about 15%. This isolates local computation and collection. The cluster experiment below measures a different variable.

## Matrix tile size on the authenticated cluster

The two input matrices contained deterministic float32 values (seed 22). Both were 256 × 256. The client used one upload group at a time, a limit of four pending compute tasks, and the same persistent connection throughout. Each timed call included preparation, remote execution, collection and cleanup. Each complete result was checked against NumPy outside the timer. One warm-up pair preceded three measured pairs. Tile sizes alternated in order between pairs.

| Tile width | Elapsed seconds in run order | Median seconds | Client requests in run order |
|---|---|---:|---|
| 128 | 9.5252, 9.7112, 9.5061 | 9.5252 | 142, 146, 143 |
| 256 | 2.0798, 1.8943, 2.0939 | 2.0798 | 25, 24, 25 |

With 128-wide tiles, eight input objects produce eight block products and four additions. At width 256, two inputs produce one product. The one-product case gives up parallel multiplication across workers but eliminates the extra object operations, task submissions and reductions. The median wall time fell **78% for this problem size**. This comparison measures the existing tile-size setting. Both tile sizes were available on the baseline.

To repeat on a running test cluster, use the project Python environment, configure the usual client certificates and enrollment secret, set the coordinator host and port, and run `python -m benchmarks.compare_matrix_tiles` from the project root. Use single-threaded BLAS for the comparison. Larger matrices merit a new sweep because the number of independent tasks and each worker's memory budget change.

## Rolling uploads

The document suggested starting a new upload as soon as another finishes. A candidate did this while preserving serial allocation order. The comparison held matrix size (256 × 256), tile width (128), connection and input data fixed. Each timed preparation stored eight tiles and sealed them. The harness read every tile back and checked its bytes before cleanup. One warm-up pair preceded five measured pairs in alternating order.

| Maximum concurrent tile uploads | Baseline preparation median | Rolling pipeline median |
|---|---:|---:|
| 1 | 4.864 s | 4.857 s |
| 4 | 4.687 s | 4.866 s |

The pipeline still needed 24 client operations to allocate, write and seal eight objects. The baseline coordinator's ordinary per-identity rate limiter refills at five requests per second with a burst of 20. The sustained timings are consistent with that limit. The branch retains the existing upload scheduler.

## Other options

* **Batch tile operations.** A single allocate/write/seal request could eliminate round trips. A protocol change would need per-object authorization, accounting and recovery from a partially completed batch. The measured tile-size experiment offers a way to reduce calls using the existing protocol.
* **Change storage format.** Zarr could help workloads that require chunked compression or selective disk access. These tests used dense arrays and showed a cost from issuing many small requests. Switching file formats alone leaves those requests in place.
* **Change the gateway or database.** The client already reuses its TLS connection. The experiments provide no separate measure of TLS parsing time, event-loop overhead or SQLite commit time that would justify a gateway rewrite or changing audit durability.
