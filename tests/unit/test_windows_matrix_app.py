from unittest.mock import AsyncMock

import pytest

from common.protocol import dsm_pb2
from network.tcp.dsmapi_stub import RemoteDSMAPI
from scripts.windows_matrix_app import MIB, distributed_plan


@pytest.mark.asyncio
async def test_tile_upload_uses_session_request_timeout():
    api = RemoteDSMAPI("localhost", 8443, "matrix-app", "test", request_timeout=480)
    response = dsm_pb2.Envelope()
    response.put_response.object_id = "tile"
    api.connection = AsyncMock()
    api.connection.call.return_value = response

    assert await api.put(b"tile", seal=True) == "tile"
    assert api.connection.call.await_args.kwargs["timeout"] == 480

def test_manual_tile_uses_all_available_workers_when_safe():
    assert distributed_plan(10_000, 10_000, 10_000, 2, 1536 * MIB, 1536) == 2
    assert distributed_plan(25, 13, 20, 5, 512 * MIB, 1_024) == 1
    with pytest.raises(ValueError, match="transfer or memory limit"):
        distributed_plan(10_000, 10_000, 10_000, 2, 1536 * MIB, 4_096)
    with pytest.raises(ValueError, match="more than 10,000 tasks"):
        distributed_plan(1000, 1000, 1000, 2, 1536 * MIB, 10)
