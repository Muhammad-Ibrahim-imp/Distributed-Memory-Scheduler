import time

from common.protocol import dsm_pb2
from network.tcp.registry import NodeRegistry


def test_activity_touch_does_not_falsely_refresh_heartbeat():
    registry = NodeRegistry()
    registry.register("node-1", object())
    entry = registry.get("node-1")
    heartbeat = entry.last_heartbeat
    time.sleep(.002)
    registry.touch("node-1", rtt_ms=1)
    assert entry.last_seen > heartbeat
    assert entry.last_heartbeat == heartbeat

    registry.set_stats("node-1", dsm_pb2.NodeStatsReport(node_id="node-1"))
    assert entry.last_heartbeat > heartbeat
