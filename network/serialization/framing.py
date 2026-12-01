import asyncio
import time

MAX_FRAME_SIZE = 65 * 1024 * 1024  # 64 MB payload + 1 MB header budget


async def write_frame(
    writer: asyncio.StreamWriter, payload: bytes, bandwidth_mbps: float = 0.0,
) -> tuple[float, float, float]:
    if len(payload) > MAX_FRAME_SIZE:
        raise ValueError(f"frame too large: {len(payload)}")
    # Keep the length prefix and protobuf buffer separate to avoid one extra
    # full-frame allocation for 16–32 MiB transfer messages.
    write_started = time.perf_counter()
    writer.write(len(payload).to_bytes(4, "big"))
    write_seconds = time.perf_counter() - write_started
    drain_started = time.perf_counter()
    await writer.drain()
    drain_seconds = time.perf_counter() - drain_started
    throttle_seconds = 0.0
    if bandwidth_mbps > 0:
        rate_bytes_per_second = bandwidth_mbps * 1_000_000 / 8
        view = memoryview(payload)
        for offset in range(0, len(view), 64 * 1024):
            chunk = view[offset:offset + 64 * 1024]
            write_started = time.perf_counter()
            writer.write(chunk)
            write_seconds += time.perf_counter() - write_started
            drain_started = time.perf_counter()
            await writer.drain()
            drain_seconds += time.perf_counter() - drain_started
            throttle_started = time.perf_counter()
            await asyncio.sleep(len(chunk) / rate_bytes_per_second)
            throttle_seconds += time.perf_counter() - throttle_started
    else:
        write_started = time.perf_counter()
        writer.write(payload)
        write_seconds += time.perf_counter() - write_started
        drain_started = time.perf_counter()
        await writer.drain()
        drain_seconds += time.perf_counter() - drain_started
    return write_seconds, drain_seconds, throttle_seconds


async def read_frame(reader: asyncio.StreamReader) -> bytes:
    header = await reader.readexactly(4)
    size = int.from_bytes(header, "big")
    if size > MAX_FRAME_SIZE:
        raise ValueError(f"frame too large: {size}")
    return await reader.readexactly(size)
