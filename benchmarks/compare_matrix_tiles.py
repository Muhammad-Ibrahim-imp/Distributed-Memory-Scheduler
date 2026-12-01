"""Compare matrix tile sizes, upload modes and completion modes.

Run from the project root with python -m benchmarks.compare_matrix_tiles.
"""
import asyncio
import argparse
import os
import statistics
import time

import numpy as np

from application.matrix_multiplication.matrix_adapter import MatrixMultiplicationAdapter
from compute import NetworkComputeAPI
from network.tcp.dsmapi_stub import RemoteDSMAPI


async def main(comparison="tile", dimension=256, pairs=4):
    host = os.getenv("DSM_COORDINATOR_HOST", "localhost")
    client = RemoteDSMAPI(
        host, int(os.getenv("DSM_COORDINATOR_PORT", "8443")), "tile-comparison",
        os.environ["DSM_CLIENT_ENROLLMENT_SECRET"],
        server_hostname=os.getenv("DSM_TLS_SERVER_NAME", host),
    )
    rng = np.random.default_rng(22)
    left, right = (rng.standard_normal((dimension, dimension), dtype=np.float32) for _ in range(2))
    expected = left @ right
    variants = {
        "tile": (128, 256),
        "tile-fused": (128, 256),
        "completion": ("poll", "wait"),
        "upload": ("waves", "rolling"),
        "fused": ("separate", "fused", "separate/wait", "fused/wait"),
        "combined": ("waves/poll", "rolling/poll", "rolling/wait", "waves/wait"),
        "pipeline": ("staged", "pipelined"),
    }[comparison]
    timings = {variant: [] for variant in variants}
    requests = {variant: [] for variant in variants}
    try:
        await client.connect()
        apis = {
            variant: NetworkComputeAPI(client, max_pending=4, wait_for_completion=str(variant).endswith("wait"))
            for variant in variants
        }
        for repetition in range(pairs):
            for variant in (variants if repetition % 2 == 0 else reversed(variants)):
                tile = variant if isinstance(variant, int) else 128
                adapter = MatrixMultiplicationAdapter(
                    client, tile, apis[variant],
                    io_concurrency=4 if comparison in ("upload", "combined") else 1,
                    rolling_upload=str(variant).startswith("rolling"),
                    fused_upload=comparison in ("tile-fused", "pipeline") or str(variant).startswith("fused"),
                )
                before = client.connection.stats()["requests_sent"]
                started = time.perf_counter()
                run = adapter.run_pipelined if variant == "pipelined" else adapter.run
                result = await asyncio.wait_for(run((left, right)), timeout=120)
                elapsed = time.perf_counter() - started
                count = client.connection.stats()["requests_sent"] - before
                np.testing.assert_allclose(result, expected, rtol=0.0002, atol=0.0001)
                print(f"pair={repetition} {comparison}={variant} seconds={elapsed:.4f} requests={count}")
                if repetition:
                    timings[variant].append(elapsed)
                    requests[variant].append(count)
        for variant in variants:
            print(f"{comparison}={variant} median_seconds={statistics.median(timings[variant]):.4f}"
                  f" median_requests={statistics.median(requests[variant])}")
    finally:
        await client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--comparison", choices=("tile", "tile-fused", "completion", "upload", "combined", "fused", "pipeline"),
                        default="tile")
    parser.add_argument("--dimension", type=int, default=256)
    parser.add_argument("--pairs", type=int, default=4, help="includes one warm-up pair")
    args = parser.parse_args()
    if args.dimension < 1 or args.pairs < 2:
        parser.error("dimension must be positive and pairs must include a warm-up plus a measured pair")
    asyncio.run(main(args.comparison, args.dimension, args.pairs))
