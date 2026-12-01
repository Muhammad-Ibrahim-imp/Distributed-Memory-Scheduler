"""Compare two tile sizes on a running authenticated cluster.

Run from the project root with python -m benchmarks.compare_matrix_tiles.
"""
import asyncio
import os
import statistics
import time

import numpy as np

from application.matrix_multiplication.matrix_adapter import MatrixMultiplicationAdapter
from compute import NetworkComputeAPI
from network.tcp.dsmapi_stub import RemoteDSMAPI


async def main():
    host = os.getenv("DSM_COORDINATOR_HOST", "localhost")
    client = RemoteDSMAPI(
        host, int(os.getenv("DSM_COORDINATOR_PORT", "8443")), "tile-comparison",
        os.environ["DSM_CLIENT_ENROLLMENT_SECRET"],
        server_hostname=os.getenv("DSM_TLS_SERVER_NAME", host),
    )
    rng = np.random.default_rng(22)
    left, right = (rng.standard_normal((256, 256), dtype=np.float32) for _ in range(2))
    expected = left @ right
    timings = {128: [], 256: []}
    requests = {128: [], 256: []}
    try:
        await client.connect()
        compute = NetworkComputeAPI(client, max_pending=4)
        for repetition in range(4):
            for tile in ((128, 256) if repetition % 2 == 0 else (256, 128)):
                adapter = MatrixMultiplicationAdapter(client, tile, compute, io_concurrency=1)
                before = client.connection.stats()["requests_sent"]
                started = time.perf_counter()
                result = await adapter.run((left, right))
                elapsed = time.perf_counter() - started
                count = client.connection.stats()["requests_sent"] - before
                np.testing.assert_allclose(result, expected, rtol=0.0002, atol=0.0001)
                print(f"pair={repetition} tile={tile} seconds={elapsed:.4f} requests={count}")
                if repetition:
                    timings[tile].append(elapsed)
                    requests[tile].append(count)
        for tile in timings:
            print(f"tile={tile} median_seconds={statistics.median(timings[tile]):.4f}"
                  f" median_requests={statistics.median(requests[tile])}")
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
