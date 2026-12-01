import asyncio
import socket
import pytest
from common.protocol import dsm_pb2
from common.types.errors import DSMTimeoutError
from network.tcp.connection import Connection


async def _pair():
    accepted = asyncio.Event()
    box = {}

    async def on_accept(reader, writer):
        box["sr"], box["sw"] = reader, writer
        accepted.set()

    server = await asyncio.start_server(on_accept, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    cr, cw = await asyncio.open_connection("127.0.0.1", port)
    await accepted.wait()
    server.close()
    return Connection(cr, cw), Connection(box["sr"], box["sw"])


async def test_roundtrip():
    client, server = await _pair()
    assert client.writer.get_extra_info("socket").getsockopt(
        socket.IPPROTO_TCP, socket.TCP_NODELAY
    ) == 1
    client.start(); server.start()

    async def echo(env):
        resp = dsm_pb2.Envelope()
        resp.read_response.request_id = env.read.request_id
        resp.read_response.data = b"pong"
        await server.send(resp)

    server.set_handler(echo)
    env = dsm_pb2.Envelope()
    env.read.request_id = "req-1"
    env.read.object_id = "obj-1"
    resp = await client.call(env, timeout=2.0)
    assert resp.read_response.data == b"pong"
    stats = client.stats()
    assert stats["requests_sent"] == stats["responses_received"] == 1
    assert stats["wire_bytes_sent"] == len(env.SerializeToString()) + 4
    assert stats["wire_bytes_received"] == len(resp.SerializeToString()) + 4
    assert stats["wire_bytes_sent_by_payload"]["read"] == stats["wire_bytes_sent"]
    assert stats["wire_bytes_received_by_payload"]["read_response"] == stats["wire_bytes_received"]
    await client.close(); await server.close()


async def test_timeout():
    client, server = await _pair()
    client.start(); server.start()
    env = dsm_pb2.Envelope()
    env.read.request_id = "req-x"
    with pytest.raises(DSMTimeoutError):
        await client.call(env, timeout=0.2)
    await client.close(); await server.close()


async def test_timeout_covers_socket_send_and_closes_partial_frame(monkeypatch):
    monkeypatch.setenv("DSM_DIAGNOSTIC_BANDWIDTH_MBPS", "1")
    client, server = await _pair()
    client.start(); server.start()
    env = dsm_pb2.Envelope()
    env.write.request_id = "slow-send"
    env.write.data = b"x" * (1024 * 1024)
    with pytest.raises(DSMTimeoutError):
        await client.call(env, timeout=0.02)
    assert client._closed
    await server.close()


async def test_duplicate_in_flight_request_id_is_rejected():
    client, server = await _pair()
    client.start(); server.start()
    env = dsm_pb2.Envelope()
    env.read.request_id = "same-id"
    first = asyncio.create_task(client.call(env, timeout=.1))
    await asyncio.sleep(.01)
    with pytest.raises(ValueError, match="duplicate in-flight"):
        await client.call(env, timeout=.1)
    with pytest.raises(DSMTimeoutError):
        await first
    await client.close(); await server.close()


async def test_concurrent_100():
    client, server = await _pair()
    client.start(); server.start()

    async def echo(env):
        resp = dsm_pb2.Envelope()
        resp.read_response.request_id = env.read.request_id
        resp.read_response.data = env.read.request_id.encode()
        await server.send(resp)

    server.set_handler(echo)

    async def one(i):
        env = dsm_pb2.Envelope()
        env.read.request_id = f"r-{i}"
        return (await client.call(env, timeout=2.0)).read_response.data.decode()

    got = await asyncio.gather(*(one(i) for i in range(100)))
    assert got == [f"r-{i}" for i in range(100)]
    await client.close(); await server.close()
