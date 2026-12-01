import asyncio
import os
import socket
import time
from collections import defaultdict
from time import perf_counter
from typing import Awaitable, Callable

from common.protocol import dsm_pb2
from common.types.errors import DSMTimeoutError
from network.serialization.framing import read_frame, write_frame
from common.transfer_diagnostics import log_transfer, request_fields

DEFAULT_TIMEOUT = 120.0

def request_id_of(env: dsm_pb2.Envelope) -> str | None:
    field = env.WhichOneof("payload")
    if field is None:
        return None
    return getattr(getattr(env, field), "request_id", None)

class Connection:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.reader, self.writer = reader, writer
        sock = writer.get_extra_info("socket")
        if os.environ.get("DSM_TCP_NODELAY", "1") == "1" and sock is not None and sock.family in (socket.AF_INET, socket.AF_INET6):
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
        self._pending: dict[str, asyncio.Future] = {}
        self._handler: Callable[[dsm_pb2.Envelope], Awaitable[None]] | None = None
        self._reader_task: asyncio.Task | None = None
        self._closed = False
        self.on_close: Callable[[], Awaitable[None]] | None = None
        self._handlers: set[asyncio.Task] = set()
        self._wire_tx_bytes = 0
        self._wire_rx_bytes = 0
        self._requests_sent = 0
        self._responses_received = 0
        self._timeouts = 0
        self._call_seconds = 0.0
        self._tx_bytes_by_payload = defaultdict(int)
        self._rx_bytes_by_payload = defaultdict(int)
        self.diagnostic_node_id = ""
        self._diagnostic_send_lock = asyncio.Lock()

    def set_handler(self, handler):
        self._handler = handler

    def start(self):
        self._reader_task = asyncio.create_task(self._read_loop())

    async def _read_loop(self):
        try:
            while not self._closed:
                frame_started = perf_counter()
                raw = await read_frame(self.reader)
                frame_read_seconds = perf_counter() - frame_started
                parse_started = perf_counter()
                env = dsm_pb2.Envelope()
                env.ParseFromString(raw)
                fields = request_fields(env)
                log_transfer("frame_received", **fields,
                             deserialize_ms=(perf_counter() - parse_started) * 1000,
                             socket_read_ms=frame_read_seconds * 1000,
                             frame_bytes=len(raw), node_id=self.diagnostic_node_id)
                field = env.WhichOneof("payload") or "unknown"
                self._wire_rx_bytes += len(raw) + 4
                self._rx_bytes_by_payload[field] += len(raw) + 4
                rid = request_id_of(env)
                fut = self._pending.pop(rid, None) if rid else None
                if fut is not None and not fut.done():
                    self._responses_received += 1
                    fut.set_result(env)
                elif self._handler is not None:
                    task = asyncio.create_task(self._dispatch_handler(env, perf_counter()))
                    self._handlers.add(task)
                    task.add_done_callback(self._handlers.discard)
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        finally:
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(ConnectionError("connection closed"))
            self._pending.clear()
            if self.on_close:
                await self.on_close()

    async def _dispatch_handler(self, env: dsm_pb2.Envelope, queued_at: float) -> None:
        fields = request_fields(env)
        started = perf_counter()
        log_transfer("request_handler_started", **fields,
                     node_id=self.diagnostic_node_id,
                     dispatch_delay_ms=(perf_counter() - queued_at) * 1000)
        try:
            await self._handler(env)
        finally:
            log_transfer("request_handler_completed", **fields,
                         node_id=self.diagnostic_node_id,
                         handler_ms=(perf_counter() - started) * 1000)

    async def send(self, env: dsm_pb2.Envelope) -> None:
        serialize_started = perf_counter()
        raw = env.SerializeToString()
        serialize_seconds = perf_counter() - serialize_started
        write_seconds = drain_seconds = throttle_seconds = 0.0
        throttle_mbps = float(os.environ.get("DSM_DIAGNOSTIC_BANDWIDTH_MBPS", "0") or 0)
        async with self._diagnostic_send_lock:
            write_seconds, drain_seconds, throttle_seconds = await write_frame(
                self.writer, raw, bandwidth_mbps=throttle_mbps)
        field = env.WhichOneof("payload") or "unknown"
        self._wire_tx_bytes += len(raw) + 4
        self._tx_bytes_by_payload[field] += len(raw) + 4
        log_transfer("frame_sent", **request_fields(env),
                     node_id=self.diagnostic_node_id,
                     serialization_ms=serialize_seconds * 1000,
                     socket_write_ms=write_seconds * 1000,
                     drain_ms=drain_seconds * 1000,
                     simulated_throttle_ms=throttle_seconds * 1000,
                     frame_bytes=len(raw))

    def stats(self) -> dict:
        """Return actual framed wire counters for this connection."""
        return {
            "wire_bytes_sent": self._wire_tx_bytes,
            "wire_bytes_received": self._wire_rx_bytes,
            "requests_sent": self._requests_sent,
            "responses_received": self._responses_received,
            "timeouts": self._timeouts,
            "call_duration_seconds": self._call_seconds,
            "wire_bytes_sent_by_payload": dict(self._tx_bytes_by_payload),
            "wire_bytes_received_by_payload": dict(self._rx_bytes_by_payload),
        }

    async def call(self, env: dsm_pb2.Envelope, timeout: float = DEFAULT_TIMEOUT) -> dsm_pb2.Envelope:
        rid = request_id_of(env)
        if rid is None:
            raise ValueError("request has no request_id")
        if rid in self._pending:
            raise ValueError(f"duplicate in-flight request id: {rid}")
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        started = perf_counter()
        self._requests_sent += 1
        sent = False
        try:
            await asyncio.wait_for(self.send(env), timeout)
            sent = True
            response_started = perf_counter()
            remaining = max(0.0, timeout - (perf_counter() - started))
            return await asyncio.wait_for(fut, remaining)
        except asyncio.TimeoutError:
            self._timeouts += 1
            self._pending.pop(rid, None)
            log_transfer("response_timeout", **request_fields(env),
                         node_id=self.diagnostic_node_id, timeout_seconds=timeout,
                         total_ms=(perf_counter() - started) * 1000,
                         heartbeat_state="see coordinator registry/node logs")
            if not sent:
                # A timed-out drain may have emitted only part of a frame; do not
                # reuse a byte stream whose framing state is unknown.
                await self.close()
            raise DSMTimeoutError(f"no response for request {rid}")
        except (ConnectionError, OSError) as exc:
            log_transfer("connection_failure", **request_fields(env),
                         node_id=self.diagnostic_node_id, error=type(exc).__name__,
                         total_ms=(perf_counter() - started) * 1000)
            self._pending.pop(rid, None)
            raise
        except BaseException as exc:
            self._pending.pop(rid, None)
            if isinstance(exc, asyncio.CancelledError):
                log_transfer("request_cancelled", **request_fields(env),
                             node_id=self.diagnostic_node_id, sent=sent,
                             total_ms=(perf_counter() - started) * 1000)
                if not sent:
                    await self.close()
            raise
        finally:
            self._call_seconds += perf_counter() - started
            if "response_started" in locals():
                log_transfer("response_wait_complete", **request_fields(env),
                             node_id=self.diagnostic_node_id,
                             response_wait_ms=(perf_counter() - response_started) * 1000,
                             total_ms=(perf_counter() - started) * 1000,
                             timeout_seconds=timeout)

    async def close(self) -> None:
        self._closed = True
        if self._reader_task:
            self._reader_task.cancel()
        try:
            self.writer.close()
            await self.writer.wait_closed()
        except (ConnectionError, OSError):
            pass
        if self._reader_task and self._reader_task is not asyncio.current_task():
            await asyncio.gather(self._reader_task, return_exceptions=True)
        current = asyncio.current_task()
        handlers = tuple(task for task in self._handlers if task is not current)
        for task in handlers:
            task.cancel()
        if handlers:
            await asyncio.gather(*handlers, return_exceptions=True)
