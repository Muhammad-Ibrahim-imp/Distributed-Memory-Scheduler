import asyncio
import os
import random
import time
import weakref

from common.protocol import dsm_pb2
from common.types.errors import RateLimitedError, TokenExpiredError
from network.security.tls import client_context
from network.tcp.connection import Connection, DEFAULT_TIMEOUT
from network.tcp.errors import code_to_error
from common.transfer_diagnostics import log_transfer, request_fields


class RemoteDSMAPI:
    def __init__(self, host, port, label, enrollment_secret, refresh_callback=None,
                 server_hostname=None, *, request_timeout=DEFAULT_TIMEOUT):
        self.host, self.port = host, port
        self.label, self.enrollment_secret = label, enrollment_secret
        self.server_hostname = server_hostname or host
        self.request_timeout = request_timeout
        self.identity: str | None = None
        self.token: str | None = None
        self.credential: str | None = None
        self.connection: Connection | None = None
        self.refresh_callback = refresh_callback   # optional override; default is the built-in refresh
        self.coordinator_generation = ""
        self._counter = 0
        self._compute_listeners = []
        self._refresh_lock = asyncio.Lock()
        self._request_pace_lock = asyncio.Lock()
        try:
            from security.config import load_security_config
            request_policy = load_security_config(
                os.environ.get("DSM_SECURITY_CONFIG") or None
            ).rate_limit.connection_level
            self._request_capacity = request_policy.bucket_capacity
            self._request_rate = request_policy.refill_per_second
        except (OSError, ValueError):
            self._request_capacity = 20
            self._request_rate = 5.0
        self._request_tokens = float(self._request_capacity)
        self._request_last = 0.0

    async def connect(self):
        started = time.perf_counter()
        reader, writer = await asyncio.open_connection(
            self.host, self.port, ssl=client_context(), server_hostname=self.server_hostname
        )
        log_transfer("tls_connect_complete", role="client", endpoint=f"{self.host}:{self.port}",
                     server_name=self.server_hostname, tls=True,
                     tls_handshake_ms=(time.perf_counter() - started) * 1000)
        self.connection = Connection(reader, writer)
        self.connection.set_handler(self._handle_notification)
        self.connection.start()
        if self.identity and self.credential:
            await self._refresh()
        else:
            await self._register()
            await self._refresh()

    async def close(self):
        if self.connection:
            await self.connection.close()

    def add_compute_listener(self, listener):
        self._compute_listeners.append(weakref.WeakMethod(listener))

    async def _handle_notification(self, env):
        if env.WhichOneof("payload") != "compute_response":
            return
        if not env.compute_response.request_id.startswith("compute-complete-"):
            return
        active = []
        for listener_ref in self._compute_listeners:
            listener = listener_ref()
            if listener is not None:
                active.append(listener_ref)
                listener(env.compute_response)
        self._compute_listeners = active

    def _rid(self) -> str:
        self._counter += 1
        return f"r-{time.time_ns()}-{self._counter}"

    def _env(self) -> dsm_pb2.Envelope:
        env = dsm_pb2.Envelope()
        env.protocol_version = 1
        env.identity = self.identity or ""
        env.token = self.token or ""
        env.nonce = self._rid()
        env.timestamp = time.time()
        env.coordinator_generation = self.coordinator_generation
        return env

    async def _register(self):
        env = self._env()
        env.register.request_id = self._rid()
        env.register.enrollment_secret = self.enrollment_secret
        env.register.role = "client"
        env.register.label = self.label
        resp = await self.connection.call(env)
        if resp.WhichOneof("payload") == "error":
            raise RuntimeError(f"register failed: {resp.error.message}")
        self.identity = resp.register_response.identity
        self.credential = resp.register_response.credential
        self.coordinator_generation = resp.coordinator_generation

    async def _refresh(self, expected_token: str | None = None):
        """Exchange the credential for a fresh token."""
        async with self._refresh_lock:
            if expected_token is not None and self.token != expected_token:
                return
            if self.refresh_callback is not None:
                self.token = self.refresh_callback(self.token)
                return
            env = self._env()
            env.refresh.request_id = self._rid()
            env.refresh.identity = self.identity or ""
            env.refresh.credential = self.credential or ""
            resp = await self.connection.call(env)
            if resp.WhichOneof("payload") == "error":
                raise code_to_error(resp.error.code, resp.error.message)
            if not resp.coordinator_generation:
                raise ConnectionError("coordinator omitted its generation during refresh")
            self.token = resp.refresh_response.token
            self.coordinator_generation = resp.coordinator_generation

    async def _call(self, env):
        pace_started = time.perf_counter()
        for attempt in range(8):
            # Concurrent callers may have refreshed while this envelope waited.
            env.token = self.token or ""
            if env.WhichOneof("payload") not in (
                "compute_submit", "compute_status", "compute_cancel", "compute_object_access"
            ):
                async with self._request_pace_lock:
                    loop = asyncio.get_running_loop()
                    while True:
                        now = loop.time()
                        if not self._request_last:
                            self._request_last = now
                        self._request_tokens = min(
                            self._request_capacity,
                            self._request_tokens + (now - self._request_last) * self._request_rate,
                        )
                        self._request_last = now
                        if self._request_tokens >= 1:
                            self._request_tokens -= 1
                            break
                        await asyncio.sleep((1 - self._request_tokens) / self._request_rate)
            # A refresh may have completed while this call waited for pacing.
            env.token = self.token or ""
            log_transfer("client_request_paced", **request_fields(env),
                         client_identity=self.identity or "",
                         pace_wait_ms=(time.perf_counter() - pace_started) * 1000,
                         retry=attempt)
            resp = await self.connection.call(env, timeout=self.request_timeout)
            if resp.WhichOneof("payload") != "error":
                return resp
            err = code_to_error(resp.error.code, resp.error.message)
            if isinstance(err, TokenExpiredError):
                await self._refresh(expected_token=env.token)
            elif isinstance(err, RateLimitedError) and attempt < 7:
                await asyncio.sleep(min(2.0, 0.1 * (2 ** attempt)) + random.uniform(0, 0.05))
            else:
                raise err
            # Rejected requests may be retried with the same request id, but
            # replay protection requires a fresh nonce and current timestamp.
            env.nonce = self._rid()
            env.timestamp = time.time()
        raise RateLimitedError("request retry budget exhausted")

    async def alloc(self, size: int, diagnostic_node_id: str | None = None) -> str:
        env = self._env()
        env.alloc.request_id = self._rid()
        env.alloc.size = size
        if diagnostic_node_id:
            env.alloc.diagnostic_node_id = diagnostic_node_id
        return (await self._call(env)).alloc_response.object_id

    async def put(self, data: bytes, *, seal: bool = False) -> str:
        """Allocate and populate one object in one coordinator request."""
        env = self._env()
        env.put.request_id = self._rid()
        env.put.data = data
        env.put.seal = seal
        return (await self._call(env)).put_response.object_id

    async def get_cluster_stats(self):
        """Return the coordinator's latest registered-node capacity and usage reports."""
        env = self._env()
        env.cluster_stats_request.request_id = self._rid()
        response = await self._call(env)
        return tuple(response.cluster_stats_report.nodes)

    async def read(self, object_id: str) -> bytes:
        env = self._env()
        env.read.request_id = self._rid()
        env.read.object_id = object_id
        env.read.owner_identity = self.identity or ""
        return (await self._call(env)).read_response.data

    async def write(self, object_id: str, data: bytes) -> None:
        env = self._env()
        env.write.request_id = self._rid()
        env.write.object_id = object_id
        env.write.owner_identity = self.identity or ""
        env.write.data = data
        await self._call(env)

    async def free(self, object_id: str) -> None:
        env = self._env()
        env.free.request_id = self._rid()
        env.free.object_id = object_id
        env.free.owner_identity = self.identity or ""
        await self._call(env)

    async def seal(self, object_id: str) -> None:
        env = self._env()
        env.seal.request_id = self._rid()
        env.seal.object_id = object_id
        env.seal.owner_identity = self.identity or ""
        await self._call(env)
