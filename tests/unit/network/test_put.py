from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from common.protocol import dsm_pb2
from common.types.errors import ObjectUnavailableError
from network.tcp.coordinator import CoordinatorServer, NodeRouter


async def test_route_reports_worker_disconnect_as_unavailable():
    connection = SimpleNamespace(call=AsyncMock(side_effect=ConnectionError("connection closed")))
    entry = SimpleNamespace(connection=connection, last_heartbeat=None)
    router = NodeRouter(SimpleNamespace(get=lambda _: entry))
    env = dsm_pb2.Envelope()
    env.write.request_id = "write"

    with pytest.raises(ObjectUnavailableError, match="Lost connection to worker node-2"):
        await router.send("node-2", env)


@pytest.mark.parametrize("seal_fails", [False, True])
async def test_put_preserves_object_lifecycle_and_cleans_up_on_failure(seal_fails):
    server = CoordinatorServer.__new__(CoordinatorServer)
    server.generation = SimpleNamespace(value="generation")
    dsm = SimpleNamespace(alloc=AsyncMock(return_value="oid"), write=AsyncMock(),
                          seal=AsyncMock(), free=AsyncMock())
    server.runtime = SimpleNamespace(bind=lambda identity: dsm)
    server._send_error = AsyncMock()
    if seal_fails:
        dsm.seal.side_effect = RuntimeError("failed")
    conn = SimpleNamespace(send=AsyncMock())
    env = dsm_pb2.Envelope(identity="owner", coordinator_generation="generation")
    env.put.request_id = "request"
    env.put.data = b"contents"
    env.put.seal = True

    await server._route_to_runtime(env, conn)

    dsm.alloc.assert_awaited_once_with(8)
    dsm.write.assert_awaited_once_with("oid", b"contents")
    dsm.seal.assert_awaited_once_with("oid")
    if seal_fails:
        dsm.free.assert_awaited_once_with("oid")
        server._send_error.assert_awaited_once()
        conn.send.assert_not_awaited()
    else:
        dsm.free.assert_not_awaited()
        assert conn.send.await_args.args[0].put_response.object_id == "oid"
