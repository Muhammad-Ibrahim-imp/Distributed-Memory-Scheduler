import numpy as np
from unittest.mock import AsyncMock

import pytest

from common.protocol import dsm_pb2
from network.tcp.dsmapi_stub import RemoteDSMAPI


@pytest.mark.asyncio
async def test_tile_upload_uses_session_request_timeout():
    api = RemoteDSMAPI("localhost", 8443, "matrix-app", "test", request_timeout=480)
    response = dsm_pb2.Envelope()
    response.put_response.object_id = "tile"
    api.connection = AsyncMock()
    api.connection.call.return_value = response

    assert await api.put(b"tile", seal=True) == "tile"
    assert api.connection.call.await_args.kwargs["timeout"] == 480

from scripts.windows_matrix_app import GIB, MIB, distributed_plan, local_workspace, multiply_local


def test_tile_plan_varies_with_cap_and_matrix_size():
    assert 2 * GIB < local_workspace(10_000, 10_000, 10_000) <= 4 * GIB
    baseline, slots = distributed_plan(10_000, 10_000, 10_000, 2, 1536 * MIB)
    larger, _ = distributed_plan(10_000, 10_000, 10_000, 2, 2 * GIB)
    assert (baseline, slots) == (1536, 2)
    assert baseline < larger
    assert distributed_plan(25, 13, 20, 5, 512 * MIB) == (25, 1)


def test_local_matrix_writes_float64_output_in_multiple_row_batches(tmp_path):
    a = np.arange(771, dtype=np.float64).reshape(257, 3)
    b = np.arange(6, dtype=np.float64).reshape(3, 2)
    left, right, output = (tmp_path / name for name in ("a.npy", "b.npy", "result.npy"))
    np.save(left, a)
    np.save(right, b)
    multiply_local(left, right, output, 384 * MIB + b.nbytes + 256 * 8 * 5)
    np.testing.assert_array_equal(np.load(output), a @ b)
