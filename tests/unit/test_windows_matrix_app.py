from unittest.mock import AsyncMock

import pytest

from common.protocol import dsm_pb2
from network.tcp.dsmapi_stub import RemoteDSMAPI
from scripts import windows_matrix_app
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


def test_automatic_tile_respects_budget_and_override(monkeypatch):
    monkeypatch.delenv("MARS_TILE_SIZE", raising=False)
    tile, slots = windows_matrix_app.automatic_tile(10000, 10000, 10000, 2, 1536 * MIB)
    assert distributed_plan(10000, 10000, 10000, 2, 1536 * MIB, tile) == slots
    monkeypatch.setenv("MARS_TILE_SIZE", "128")
    assert windows_matrix_app.automatic_tile(10, 10, 10, 2, 512 * MIB)[0] == 128
    monkeypatch.setenv("MARS_TILE_SIZE", "0")
    with pytest.raises(ValueError):
        windows_matrix_app.automatic_tile(10, 10, 10, 2, 512 * MIB)


def test_matrix_file_reads_dimensions_without_prompting_for_shape(tmp_path, monkeypatch):
    import numpy as np

    path = tmp_path / "matrix.npy"
    np.save(path, np.zeros((3, 5), dtype=np.float64))
    monkeypatch.setattr(windows_matrix_app, "file_path", lambda _: path)
    assert windows_matrix_app.matrix_file("A") == (path, (3, 5))
