import asyncio
import time

from network.tcp.registry import NodeRegistry
from common.transfer_diagnostics import log_transfer

PROBE_INTERVAL = 30.0


class BandwidthProbe:
    def __init__(self, registry: NodeRegistry, interval: float = PROBE_INTERVAL):
        self.registry = registry
        self.interval = interval
        self._stop = asyncio.Event()
        self._samples: dict[str, tuple[float, int, int]] = {}

    async def run(self) -> None:
        while not self._stop.is_set():
            for node_id in self.registry.list_ids():
                try:
                    await self._probe_one(node_id)
                except Exception:
                    pass
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval)
            except asyncio.TimeoutError:
                pass

    async def _probe_one(self, node_id: str) -> None:
        entry = self.registry.get(node_id)
        if entry is None:
            return
        stats = entry.connection.stats()
        now = time.monotonic()
        sent = int(stats["wire_bytes_sent"])
        received = int(stats["wire_bytes_received"])
        previous = self._samples.get(node_id)
        self._samples[node_id] = (now, sent, received)
        if previous is None:
            return
        prior_time, prior_sent, prior_received = previous
        elapsed = now - prior_time
        transferred = (sent - prior_sent) + (received - prior_received)
        if elapsed <= 0 or transferred <= 0:
            return
        mbps = transferred * 8 / elapsed / 1_000_000
        self.registry.set_bandwidth(node_id, mbps)
        log_transfer("bandwidth_observed", node_id=node_id,
                     measured_mbps=mbps, sample_bytes=transferred,
                     interval_seconds=elapsed)

    def stop(self) -> None:
        self._stop.set()
