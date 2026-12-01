"""Opt-in, payload-safe diagnostics for large DSM transfers."""
from __future__ import annotations

import json
import os
import time


def enabled() -> bool:
    return os.environ.get("DSM_TRANSFER_DIAGNOSTICS", "0").lower() in {
        "1", "true", "yes", "on"
    }


def log_transfer(stage: str, **fields) -> None:
    if not enabled():
        return
    print("[dsm-transfer] " + json.dumps(
        {"stage": stage, "timestamp": time.time(), **fields},
        sort_keys=True, separators=(",", ":"), default=str,
    ), flush=True)


def request_fields(env) -> dict:
    """Extract safe correlation fields; never include payloads or credentials."""
    kind = env.WhichOneof("payload") or "unknown"
    message = getattr(env, kind, None)
    object_id = getattr(message, "object_id", "") if message is not None else ""
    if kind in ("put", "write", "read_response"):
        payload_size = len(message.data)
    elif kind == "alloc":
        payload_size = int(message.size)
    else:
        payload_size = 0
    return {
        "request_id": getattr(message, "request_id", "") if message is not None else "",
        "object_id": object_id,
        "operation": kind,
        "payload_bytes": payload_size,
        "target_node_id": getattr(message, "diagnostic_node_id", "") if message is not None else "",
    }
