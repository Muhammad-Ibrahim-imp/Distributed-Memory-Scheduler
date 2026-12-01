# Optimization comparison

The earlier report covers reduced copying and the tile-size sweep. This follow-up tests optional changes on top of that code. The matrix timings below use deterministic 256 × 256 float32 inputs, 128-wide tiles and three TLS node processes on one Windows host. Each run compared the full output with NumPy. Each comparison ran one warm-up pair and then three measured pairs. Request counts include retries.

## Results

| Experiment | Baseline | Variant | Result |
|---|---:|---:|---|
| Fuse allocation, write and seal into one client request per tile | 9.639 s, 141 requests | 6.365 s, 106 requests | 34% lower median time |
| Completion wait vs periodic polling | 9.627 s, 139 requests | 9.556 s, 145 requests | Timing within 1%, total requests increased |
| Completion wait with fused uploads | 6.365 s, 106 requests with polling | 6.442 s, 114 requests with waiting | Polling was slightly faster in this run |
| Zarr vs NPY local tile reads, 512 × 512 matrices and 64-wide tiles | 4.06 ms | 262.74 ms | Checksums matched. NPY was faster on this local dense workload |
| Explicit TCP_NODELAY, 400 sequential Protocol Buffer echo requests | 60.98 ms | 58.83 ms | The seven measured sample ranges overlapped |
| Compute scheduling, round robin vs locality | 9.382 s, 25% local input bytes | 9.115 s, 67% local input bytes | Locality reduced mediated reads in this measured pair |
| Increase tile width with fused uploads already enabled | 6.365 s, 110 requests at 128 | 1.204 s, 16 requests at 256 | 81% lower median time for this small multiply |
| Persist a local burst of 128 audit events in SQLite | 514.97 ms | 43.29 ms | 92% lower median burst time |
| Shard the in-memory object directory into 16 dictionaries | 0.2651 s | 0.5914 s | Sharding was slower in all five paired rounds |
| Compile image tile reassembly as a C helper | 122.57 ms | 91.22 ms | 26% lower median, byte-exact output |

The fused RPC uses the same authenticated owner and existing object lifecycle operations. It reduces client round trips while preserving placement order. The coordinator still performs allocation, writing and sealing against the node. The branch exposes the variant as `fused_upload=True` for remote matrix clients.

Rolling uploads are available with `rolling_upload=True` and concurrency above one. Deterministic tests verify that a freed slot starts another upload while a slower write remains active. The earlier paired timings showed a roughly 4% slowdown at concurrency four. A later four-way cluster run exercised waves and rolling uploads with both polling and completion waits. Some runs then took several minutes and the cluster reported no eligible placement nodes. That incomplete run provides no comparable median.

The scheduler comparison used separate coordinator startups with `DSM_COMPUTE_SCHEDULER` set explicitly to `round_robin` and `locality`. A longer initial run stopped with a worker serialization error. The retry completed one warm-up and one measured run per policy. The measured workloads each read 1.5 MiB of inputs. The local share rose from 0.375 MiB to 1 MiB under locality. This sample is too small to establish a repeatable timing difference.

A separate TLS smoke test enabled fused uploads, completion waits, locality, explicit TCP_NODELAY, the 16-shard directory and batched audits together. The measured 128-wide workload matched NumPy and took 6.139 s after one warm-up. This verifies that the flags can run together. The paired four-way fused comparison provides the timing attribution.

The coordinator and node entry points accept `DSM_EVENT_LOOP=uvloop` when uvloop is installed on a supported host. The Windows test host uses asyncio. The available WSL environment failed to start, so this comparison has no Linux timing.

The final unit and security run with the compiled DLL available passed **556 tests with 2 skipped**. The three-node TLS integration test passed before the last component additions. The separate combined smoke test covered the later audit and directory flags. The prior 545-test full regression result applies to the earlier copy reductions.

`DSM_BATCH_AUDIT=1` groups eligible coordinator audit records into SQLite transactions on a background thread. Requests wait for the commit and listener notification. Each batch contains at most 64 records. The local audit comparison used seven measured pairs after a warm-up and counted every database row. It measures audit bursts and does not establish a matrix workload speedup.

Set `DSM_DIRECTORY_SHARDS=16` to reproduce the sharded layout on the coordinator. The local comparison timed inserts, lookups, a full node-state scan and removal for 100,000 records. Sharding adds an ordered index and a hash lookup. Both variants retain per-object locks and run directory operations on one event loop.

The C helper is opt-in through `reassemble(..., use_native=True)`. It checks array dtypes, layout and copy bounds before dispatch and uses the Python implementation for unsupported inputs. The Windows x64 build used Zig 0.17.1 because the installed GCC targeted x86. Eight tests passed with the compiled DLL available. Seven local runs of the 2048 × 2048 RGB image benchmark compared 1,024 tiles with a two-pixel halo. The ranges overlapped, so this result applies to the measured workload.

## Reproduction

Start the normal TLS coordinator and nodes with a test client identity. Use single-threaded BLAS and set the standard coordinator host, port, certificate and enrollment configuration. Run `python -m benchmarks.compare_matrix_tiles --comparison fused` for the four upload and completion combinations, or pass `completion`, `upload`, `combined`, `tile` or `tile-fused`. Use `python scripts/benchmark_zarr_input.py --dimension 512 --tile 64 --repeats 3 --work-dir .test-tmp/zarr-benchmark` to compare local input reads with the optional Zarr library installed.

For the compiled image benchmark, build a library matching the Python process architecture with `python scripts/build_native_image_reassemble.py`. Pass `--zig PATH_TO_ZIG` when using Zig. Set `DSM_NATIVE_IMAGE_LIBRARY` to the built path if using a custom output location, then run `python scripts/benchmark_native_image_reassemble.py`.

The existing connection already reuses the TLS session and the coordinator already holds rate-limit and trust state in memory. The rolling upload variant overlaps operations within the input stage. It keeps the existing boundary between input preparation and compute.

The larger alternatives from the document still require separate implementations and acceptance tests. Those include a compiled or gRPC gateway, external metadata and a durable task queue. A gateway comparison would need equivalent certificate and identity handling. The storage and queue variants would need equivalent recovery and durability guarantees.

## Upload-to-compute overlap

`MatrixMultiplicationAdapter.run_pipelined` uploads B once. It processes one row of A tiles while uploading the next row. After collecting the current result row, it frees its input and output tiles. It keeps at most two A rows in DSM at a time, in addition to B and compute intermediates. The result array is assembled in client memory.

The 384 × 384 Windows loopback test used 128-wide tiles, fused upload in both paths, and three authenticated resource nodes. One warm-up pair preceded two measured pairs. Every result matched NumPy.

| Path | Measured seconds | Median seconds | Median client requests |
|---|---|---:|---:|
| Upload all inputs before compute | 19.3430, 19.4487 | 19.3958 | 316 |
| Overlap uploads and compute by tile row | 18.0149, 17.9576 | 17.9862 | 286.5 |

The pipelined path took about 7% less time in this sample. Call counts include retries, and the two paths can place tiles differently. Run `python -m benchmarks.compare_matrix_tiles --comparison pipeline --dimension 384 --pairs 3` on an authenticated cluster to repeat.

## Gateway transport isolation

`python -m benchmarks.compare_gateway_transport --certs PATH` compares the project's framed TCP connection with a gRPC bidirectional stream. Both use persistent loopback connections, the same mTLS credentials and Protobuf envelopes, and verify each echoed message. Five measured pairs followed one warm-up pair. This experiment measures transport round trips. A production gateway replacement would also need coordinator identity, revocation, and worker routing tests.

| Payload | TCP median ms per echo | gRPC median ms per echo |
|---|---:|---:|
| 64 B | 0.154 | 0.802 |
| 256 KiB | 7.839 | 12.681 |

The uvloop retry hit a host disk-space error while WSL tried to create its swap disk. Linux performance remains unmeasured.

## Rolling upload and completion wait rerun

A fresh three-node TLS cluster completed all four combinations for the 256 × 256 workload, with four upload slots and 128-wide tiles. All products matched NumPy. There was one warm-up and one measured run per configuration.

| Upload | Completion | Seconds | Client requests |
|---|---|---:|---:|
| Waves | Polling | 9.4631 | 152 |
| Rolling | Polling | 9.7702 | 173 |
| Waves | Completion wait | 9.7050 | 159 |
| Rolling | Completion wait | 9.4472 | 172 |

The timing spread was 0.323 seconds across the four configurations. This run verifies the combinations and does not establish a speed advantage. Repeat with `python -m benchmarks.compare_matrix_tiles --comparison combined --pairs 2`.

## Scheduler rerun

Three measured runs per policy followed one warm-up on each fresh coordinator. Every 256 × 256 product matched NumPy with 128-wide tiles and three TLS nodes. Locality increased the median share of worker input bytes served on the same node, with a wall-time difference under 1%.

| Compute scheduler | Measured seconds | Median seconds | Median local share |
|---|---|---:|---:|
| Round robin | 9.3587, 9.6830, 9.6516 | 9.6516 | 37.5% |
| Locality | 9.4620, 9.7171, 9.5854 | 9.5854 | 58.3% |
