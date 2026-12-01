"""Two authenticated, long-lived workers processing physical-sized tiles."""
import asyncio
import json
import os
import socket
import ssl
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest
import yaml
from cryptography.fernet import Fernet

from application.image_processing.image_adapter import ImageProcessingAdapter, apply_operation
from application.matrix_multiplication.matrix_adapter import MatrixMultiplicationAdapter
from compute import NetworkComputeAPI
from network.tcp.dsmapi_stub import RemoteDSMAPI


ROOT = Path(__file__).resolve().parents[3]
PYTHON = sys.executable
pytestmark = [pytest.mark.integration, pytest.mark.full_stack]


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def _wait_for(predicate, description, timeout=25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if await value if asyncio.iscoroutine(value) else value:
            return
        await asyncio.sleep(0.1)
    raise AssertionError(f"timed out waiting for {description}")


@pytest.mark.asyncio
async def test_two_authenticated_workers_512_image_and_token_refresh(tmp_path, monkeypatch):
    cert_work = tmp_path / "cert-work"
    cert_work.mkdir()
    subprocess.run([PYTHON, str(ROOT / "scripts/gen_certs.py")], cwd=cert_work,
                   check=True, capture_output=True, text=True, timeout=30)
    cert_dir = cert_work / "certs"
    subprocess.run([PYTHON, str(ROOT / "scripts/gen_certs.py"), "--issue-node", "node-2"],
                   cwd=cert_work, check=True, capture_output=True, text=True, timeout=30)
    monkeypatch.setenv("DSM_CERT_DIR", str(cert_dir))

    security = yaml.safe_load((ROOT / "configs/security.yaml").read_text())
    security["token"]["ttl_seconds"] = 3
    security["rate_limit"]["compute_level"] = {"bucket_capacity": 128, "refill_per_second": 64}
    security["persistence"]["database_path"] = str(tmp_path / "security.db")
    security["audit"]["path"] = str(tmp_path / "audit.jsonl")
    security["enrollment"]["denylist_path"] = str(tmp_path / "denylist.json")
    security_path = tmp_path / "security.yaml"
    security_path.write_text(yaml.safe_dump(security))
    monkeypatch.setenv("DSM_SECURITY_CONFIG", str(security_path))

    secret = "two-worker-expiration-regression-secret"
    port = _free_port()
    env = os.environ.copy()
    env.update({
        "PYTHONUNBUFFERED": "1", "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1", "DSM_CERT_DIR": str(cert_dir),
        "DSM_SECURITY_CONFIG": str(security_path),
        "DSM_NODE_ENROLLMENT_SECRET": secret, "DSM_CLIENT_ENROLLMENT_SECRET": secret,
        "DSM_TOKEN_KEY": Fernet.generate_key().decode("ascii"),
        "SECURITY_HOST": "127.0.0.1", "SECURITY_PORT": str(port),
        "NODE_CAPACITY_BYTES": str(1024 * 1024 * 1024), "NODE_COMPUTE_SLOTS": "2",
        "NODE_HEADROOM_FRACTION": "0.01", "NODE_HEADROOM_MIN_BYTES": "0",
        "NODE_HEARTBEAT_INTERVAL": "0.2", "NODE_CPU_THREADS": "1",
        "NODE_COMPUTE_MEMORY_BYTES": str(64 * 1024 * 1024),
    })
    coordinator_log = (tmp_path / "coordinator.log").open("w+")
    coordinator = subprocess.Popen([PYTHON, str(ROOT / "scripts/coordinator_main.py")],
                                   cwd=ROOT, env=env, stdout=coordinator_log,
                                   stderr=subprocess.STDOUT)
    nodes, node_logs, client = [], [], None
    try:
        async def coordinator_ready():
            try:
                _, writer = await asyncio.open_connection(
                    "127.0.0.1", port,
                    ssl=ssl.create_default_context(cafile=str(cert_dir / "ca.pem")),
                    server_hostname="localhost",
                )
                writer.close()
                await writer.wait_closed()
                return True
            except OSError:
                return False

        await _wait_for(coordinator_ready, "coordinator TLS readiness")
        for index, cert_id in enumerate(("node-1", "node-2"), 1):
            node_env = env.copy()
            node_env["NODE_ID"] = f"physical-regression-{cert_id}"
            node_env["DSM_NODE_CERT_FILE"] = str(cert_dir / f"nodes/{cert_id}.pem")
            node_env["DSM_NODE_KEY_FILE"] = str(cert_dir / f"nodes/{cert_id}.key")
            log = (tmp_path / f"node-{index}.log").open("w+")
            node_logs.append(log)
            nodes.append(subprocess.Popen([PYTHON, str(ROOT / "scripts/node_main.py")],
                                          cwd=ROOT, env=node_env, stdout=log,
                                          stderr=subprocess.STDOUT))
        await _wait_for(lambda: all(
            "[node] registered as " in (tmp_path / f"node-{i}.log").read_text(errors="replace")
            for i in (1, 2)
        ), "two TLS-authenticated worker registrations")

        client = RemoteDSMAPI("127.0.0.1", port, "two-worker-client", secret)
        await asyncio.wait_for(client.connect(), timeout=10)
        compute = NetworkComputeAPI(client, max_pending=8, poll_interval=0.05)
        run_started = time.monotonic()
        rng = np.random.default_rng(4026)
        image = rng.integers(0, 256, (512, 512, 3), dtype=np.uint8)
        for operation in ("invert", "grayscale", "blur"):
            result = await asyncio.wait_for(ImageProcessingAdapter(
                client, operation=operation, tile_height=128, tile_width=128,
                halo=2 if operation == "blur" else 0, compute_api=compute,
            ).run(image), timeout=120)
            np.testing.assert_array_equal(result, apply_operation(image, operation))

        a, b = rng.standard_normal((8, 8)), rng.standard_normal((8, 8))
        product = await asyncio.wait_for(
            MatrixMultiplicationAdapter(client, block_size=4, compute_api=compute).run((a, b)),
            timeout=90,
        )
        np.testing.assert_allclose(product, a @ b)
        assert len({result.node_id for result in compute._results.values()
                    if result.status.value == "COMPLETED"}) == 2
        assert time.monotonic() - run_started > 3, "regression did not cross token expiration"

        await asyncio.sleep(3.2)  # Cross another token TTL while both workers heartbeat.
        assert all("heartbeat error" not in (tmp_path / f"node-{i}.log").read_text(errors="replace")
                   for i in (1, 2))
        audit = [json.loads(line) for line in (tmp_path / "audit.jsonl").read_text().splitlines()]
        assert not any(event.get("event_type") == "rate_limit_violation" for event in audit)
        for i in (1, 2):
            log = (tmp_path / f"node-{i}.log").read_text(errors="replace")
            assert log.count("[auth] node refresh complete") >= 2
    finally:
        if client is not None:
            await client.close()
        for process in nodes:
            process.terminate()
        coordinator.terminate()
        for process in [*nodes, coordinator]:
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
        for log in [*node_logs, coordinator_log]:
            log.close()
