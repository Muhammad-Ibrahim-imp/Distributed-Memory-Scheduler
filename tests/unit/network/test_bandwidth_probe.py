from network.tcp.bandwidth_probe import BandwidthProbe
from network.tcp.registry import NodeRegistry


class TrafficCounter:
    def __init__(self):
        self.sent = self.received = 0
        self.calls = 0

    def stats(self):
        return {"wire_bytes_sent": self.sent, "wire_bytes_received": self.received}

    async def call(self, *_args, **_kwargs):
        self.calls += 1
        raise AssertionError("bandwidth sampling must not send synthetic RPC traffic")


async def test_bandwidth_sampling_observes_existing_traffic_only():
    connection = TrafficCounter()
    registry = NodeRegistry()
    registry.register("node-1", connection)
    probe = BandwidthProbe(registry, interval=.01)

    await probe._probe_one("node-1")
    connection.sent += 1_000_000
    await probe._probe_one("node-1")

    assert connection.calls == 0
    assert registry.get("node-1").bandwidth_mbps > 0
