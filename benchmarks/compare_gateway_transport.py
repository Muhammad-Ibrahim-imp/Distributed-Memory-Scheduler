"""Compare persistent TCP and gRPC streams using the same Protobuf data and mTLS."""

import argparse
import asyncio
import os
import statistics
from pathlib import Path
from time import perf_counter

import grpc

from common.protocol.dsm_pb2 import Envelope
from network.security.tls import client_context, server_context
from network.tcp.connection import Connection


async def main(certs: Path):
    os.environ["DSM_CERT_DIR"] = str(certs)
    ca, server_cert, server_key, client_cert, client_key = (
        (certs / name).read_bytes()
        for name in ("ca.pem", "server.pem", "server.key", "client.pem", "client.key")
    )
    peers = []

    async def accept(reader, writer):
        peer = Connection(reader, writer)
        peers.append(peer)
        peer.set_handler(peer.send)
        peer.start()

    async def echo(requests, context):
        async for request in requests:
            yield request

    endpoint = "/dsm.bench.Transport/Echo"
    tcp = await asyncio.start_server(accept, "127.0.0.1", 0, ssl=server_context())
    grpc_server = grpc.aio.server()
    grpc_server.add_generic_rpc_handlers((grpc.method_handlers_generic_handler(
        "dsm.bench.Transport", {"Echo": grpc.stream_stream_rpc_method_handler(
            echo, request_deserializer=Envelope.FromString,
            response_serializer=Envelope.SerializeToString,
        )},
    ),))
    grpc_port = grpc_server.add_secure_port("127.0.0.1:0", grpc.ssl_server_credentials(
        ((server_key, server_cert),), root_certificates=ca, require_client_auth=True,
    ))
    await grpc_server.start()
    try:
        async with tcp, grpc.aio.secure_channel(
            f"127.0.0.1:{grpc_port}", grpc.ssl_channel_credentials(ca, client_key, client_cert),
        ) as channel:
            reader, writer = await asyncio.open_connection(
                "127.0.0.1", tcp.sockets[0].getsockname()[1], ssl=client_context(),
            )
            client = Connection(reader, writer)
            client.start()
            stream = channel.stream_stream(
                endpoint, request_serializer=Envelope.SerializeToString,
                response_deserializer=Envelope.FromString,
            )(timeout=120)

            async def grpc_call(request):
                await stream.write(request)
                return await stream.read()

            async def trial(call, size, count):
                request = Envelope()
                request.write.data = b"x" * size
                started = perf_counter()
                for index in range(count):
                    request.write.request_id = str(index)
                    if await call(request) != request:
                        raise AssertionError("echo response differs from request")
                return 1000 * (perf_counter() - started) / count

            try:
                calls = (("tcp", client.call), ("grpc", grpc_call))
                for size, count in ((64, 200), (256 * 1024, 50)):
                    samples = {name: [] for name, _ in calls}
                    for repeat in range(6):
                        for name, call in (calls if repeat % 2 == 0 else reversed(calls)):
                            elapsed = await trial(call, size, count)
                            if repeat:
                                samples[name].append(elapsed)
                    for name, values in samples.items():
                        print(f"payload={size} transport={name} median_ms={statistics.median(values):.3f}")
                await stream.done_writing()
            finally:
                stream.cancel()
                await client.close()
    finally:
        await grpc_server.stop(grace=0)
        for peer in peers:
            await peer.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--certs", required=True, type=Path)
    asyncio.run(main(parser.parse_args().certs))
