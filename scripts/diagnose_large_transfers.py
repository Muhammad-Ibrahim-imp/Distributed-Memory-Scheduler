"""Authenticated allocation/write/read/free diagnostics for DSM transfer sizes."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml
from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
DEFAULT_SIZES = (64 * 1024, 1 << 20, 4 << 20, 8 << 20, 16 << 20, 32 << 20)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_for_tls(proc: subprocess.Popen, port: int, ca_file: Path) -> None:
    deadline = time.monotonic() + 25
    context = ssl.create_default_context(cafile=str(ca_file))
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError("coordinator exited during startup; inspect coordinator.log")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=.2) as sock:
                with context.wrap_socket(sock, server_hostname="localhost"):
                    return
        except (OSError, ssl.SSLError):
            time.sleep(.1)
    raise TimeoutError("coordinator TLS listener did not become ready")


def parse_sizes(value: str) -> tuple[int, ...]:
    sizes = tuple(int(item.strip()) for item in value.split(",") if item.strip())
    if not sizes or any(size <= 0 or size > 32 * 1024 * 1024 for size in sizes):
        raise argparse.ArgumentTypeError("sizes must be positive byte counts no larger than 32 MiB")
    return sizes


def make_payload(size: int) -> bytes:
    return bytes(range(256)) * (size // 256) + bytes(range(size % 256))


async def wait_for_node_ids(api, expected: int = 1,
                            required: list[str] | None = None) -> list[str]:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        reports = await api.get_cluster_stats()
        ids = sorted(report.node_id for report in reports if report.node_id)
        if len(ids) >= expected and (required is None or set(required) <= set(ids)):
            return ids
        await asyncio.sleep(.25)
    raise TimeoutError(f"expected {expected} registered nodes; observed {len(ids)}")


async def run_transfer_sweep(api, node_ids: list[str], sizes: tuple[int, ...]) -> dict:
    from common.transfer_diagnostics import log_transfer

    rows = []
    baseline_reports = await api.get_cluster_stats()
    baseline_used = {report.node_id: int(report.used_memory) for report in baseline_reports}
    for node_id in node_ids:
        for size in sizes:
            row = {"node_id": node_id, "payload_bytes": size,
                   "write_seconds": None, "read_seconds": None,
                   "write_mib_s": None, "read_mib_s": None,
                   "verified": False, "error": None}
            object_id = None
            payload = make_payload(size)
            expected_hash = hashlib.sha256(payload).hexdigest()
            try:
                alloc_started = time.perf_counter()
                object_id = await api.alloc(size, diagnostic_node_id=node_id)
                row["allocation_seconds"] = time.perf_counter() - alloc_started
                row["object_id"] = object_id

                started = time.perf_counter()
                await api.write(object_id, payload)
                row["write_seconds"] = time.perf_counter() - started
                row["write_mib_s"] = size / (1 << 20) / max(row["write_seconds"], 1e-9)

                started = time.perf_counter()
                received = await api.read(object_id)
                row["read_seconds"] = time.perf_counter() - started
                row["read_mib_s"] = size / (1 << 20) / max(row["read_seconds"], 1e-9)
                row["verified"] = len(received) == size and hashlib.sha256(received).hexdigest() == expected_hash
                if not row["verified"]:
                    row["error"] = f"retrieved payload mismatch (received {len(received)} bytes)"
            except Exception as exc:
                row["error"] = f"{type(exc).__name__}: {exc}"
            finally:
                if object_id is not None:
                    started = time.perf_counter()
                    for attempt in range(8):
                        try:
                            await api.free(object_id)
                            row["cleanup_seconds"] = time.perf_counter() - started
                            row["freed"] = True
                            break
                        except Exception as exc:
                            row["cleanup_error"] = f"{type(exc).__name__}: {exc}"
                            # NodeRouter marks a timed-out link unavailable before
                            # the resource process reconnects. Its error includes
                            # the node ID between "node" and "not connected", so
                            # match the stable phrase instead of an exact string.
                            if attempt == 7 or not any(
                                marker in str(exc).lower()
                                for marker in ("not connected", "connection lost")
                            ):
                                row["freed"] = False
                                break
                            await asyncio.sleep(1)
            rows.append(row)
            log_transfer("diagnostic_case", request_id="", object_id=object_id or "",
                         node_id=node_id, operation="transfer_sweep", payload_bytes=size,
                         verified=row["verified"], error=row["error"])
            print(json.dumps(row, sort_keys=True), flush=True)

    reports = await api.get_cluster_stats()
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline and any(
        int(report.used_memory) > baseline_used.get(report.node_id, 0)
        for report in reports if report.node_id in node_ids
    ):
        await asyncio.sleep(.25)
        reports = await api.get_cluster_stats()
    capacity = {
        report.node_id: {"total_bytes": int(report.total_memory),
                         "used_bytes": int(report.used_memory),
                         "available_bytes": int(report.available_memory)}
        for report in reports
    }
    capacity_restored = all(
        capacity.get(node_id, {}).get("used_bytes", 0) <= baseline_used.get(node_id, 0)
        for node_id in node_ids
    )
    return {"rows": rows, "capacity_before": baseline_used,
            "capacity_after": capacity, "capacity_restored": capacity_restored,
            "all_verified": bool(rows) and all(row["verified"] for row in rows),
            "all_cleaned": all(row.get("freed", False) for row in rows) and capacity_restored}


async def run_matrix_smoke(api) -> dict:
    import numpy as np
    from application.matrix_multiplication.matrix_adapter import MatrixMultiplicationAdapter
    from compute import NetworkComputeAPI

    rng = np.random.default_rng(20261201)
    small_a = rng.standard_normal((17, 17), dtype=np.float32)
    small_b = rng.standard_normal((17, 17), dtype=np.float32)
    compute = NetworkComputeAPI(api, max_pending=2, poll_interval=.1)
    tile_checks = []
    for tile in (128, 256, 512, 1024, 2048):
        result = await MatrixMultiplicationAdapter(
            api, block_size=tile, compute_api=compute,
        ).run((small_a, small_b))
        np.testing.assert_allclose(result, small_a @ small_b, rtol=2e-4, atol=2e-3)
        tile_checks.append(tile)

    left = rng.standard_normal((2048, 2048), dtype=np.float32)
    right = rng.standard_normal((2048, 2048), dtype=np.float32)
    expected = left @ right
    before = {report.node_id: int(report.used_memory)
              for report in await api.get_cluster_stats()}
    started = time.perf_counter()
    actual = await asyncio.wait_for(
        MatrixMultiplicationAdapter(api, block_size=2048, compute_api=compute).run(
            (left, right)), timeout=300,
    )
    np.testing.assert_allclose(actual, expected, rtol=2e-4, atol=2e-3)
    deadline = time.monotonic() + 8
    reports = await api.get_cluster_stats()
    while time.monotonic() < deadline and any(
        int(report.used_memory) > before.get(report.node_id, 0) for report in reports
    ):
        await asyncio.sleep(.25)
        reports = await api.get_cluster_stats()
    matrix_cleanup = all(
        int(report.used_memory) <= before.get(report.node_id, 0) for report in reports
    )
    return {"dimension": 2048, "tile": 2048, "dtype": "float32",
            "seconds": time.perf_counter() - started,
            "max_abs_error": float(np.max(np.abs(actual - expected))),
            "matches_numpy": True, "supported_tile_checks": tile_checks,
            "cleanup_restored_capacity": matrix_cleanup}


def local_cluster(work: Path, count: int, capacity_mib: int,
                  simulate_mbps: float | None,
                  node_timeout: float | None) -> tuple[subprocess.Popen, list[subprocess.Popen], list, dict, int]:
    for name in ("certs",):
        (work / name).mkdir(parents=True, exist_ok=True)
    subprocess.run([sys.executable, str(ROOT / "scripts/gen_certs.py")], cwd=work,
                   check=True, capture_output=True, timeout=30)
    for index in range(2, count + 1):
        subprocess.run([sys.executable, str(ROOT / "scripts/gen_certs.py"),
                        "--issue-node", f"node-{index}"], cwd=work,
                       check=True, capture_output=True, timeout=30)
    cert_dir = work / "certs"
    config = yaml.safe_load((ROOT / "configs/security.yaml").read_text(encoding="utf-8"))
    config["persistence"]["database_path"] = str(work / "security.db")
    config["audit"]["path"] = str(work / "audit.jsonl")
    config["enrollment"]["denylist_path"] = str(work / "denylist.json")
    security_path = work / "security.yaml"
    security_path.write_text(yaml.safe_dump(config), encoding="utf-8")

    port = free_port()
    secret = secrets.token_urlsafe(32)
    env = os.environ.copy()
    env.update({
        "PYTHONUNBUFFERED": "1", "DSM_TRANSFER_DIAGNOSTICS": "1",
        "DSM_ENABLE_TARGETED_ALLOCATIONS": "1",
        "DSM_CERT_DIR": str(cert_dir), "DSM_SECURITY_CONFIG": str(security_path),
        "DSM_NODE_ENROLLMENT_SECRET": secret, "DSM_CLIENT_ENROLLMENT_SECRET": secret,
        "DSM_TOKEN_KEY": Fernet.generate_key().decode("ascii"),
        "SECURITY_HOST": "127.0.0.1", "SECURITY_PORT": str(port),
        "DSM_COORDINATOR_HOST": "127.0.0.1", "DSM_COORDINATOR_PORT": str(port),
        "DSM_TLS_SERVER_NAME": "localhost", "NODE_CAPACITY_BYTES": str(capacity_mib * (1 << 20)),
        "NODE_HEADROOM_FRACTION": "0", "NODE_HEADROOM_MIN_BYTES": "0",
        "NODE_HEARTBEAT_INTERVAL": "1", "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1",
        "NODE_COMPUTE_MEMORY_BYTES": str(256 * (1 << 20)),
        "DSM_CA_CERT_FILE": str(cert_dir / "ca.pem"),
        "DSM_CLIENT_CERT_FILE": str(cert_dir / "client.pem"),
        "DSM_CLIENT_KEY_FILE": str(cert_dir / "client.key"),
    })
    if simulate_mbps:
        env["DSM_DIAGNOSTIC_BANDWIDTH_MBPS"] = str(simulate_mbps)
    if node_timeout is not None:
        env["DSM_NODE_OPERATION_TIMEOUT"] = str(node_timeout)
    coordinator_log = (work / "coordinator.log").open("w", encoding="utf-8")
    coordinator = subprocess.Popen([sys.executable, str(ROOT / "scripts/coordinator_main.py")],
                                   cwd=ROOT, env=env, stdout=coordinator_log, stderr=subprocess.STDOUT)
    wait_for_tls(coordinator, port, cert_dir / "ca.pem")

    nodes, handles = [], [coordinator_log]
    for index in range(1, count + 1):
        name = f"node-{index}"
        node_env = env.copy()
        node_env["NODE_ID"] = name
        node_env["DSM_NODE_CERT_FILE"] = str(cert_dir / "nodes" / f"{name}.pem")
        node_env["DSM_NODE_KEY_FILE"] = str(cert_dir / "nodes" / f"{name}.key")
        log_handle = (work / f"{name}.log").open("w", encoding="utf-8")
        handles.append(log_handle)
        nodes.append(subprocess.Popen([sys.executable, str(ROOT / "scripts/node_main.py")],
                                      cwd=ROOT, env=node_env, stdout=log_handle,
                                      stderr=subprocess.STDOUT))
    return coordinator, nodes, handles, env, port


async def execute(host: str, port: int, server_name: str, secret: str,
                  sizes: tuple[int, ...], requested_nodes: list[str] | None,
                  expected_nodes: int = 1, matrix_smoke: bool = False) -> dict:
    from network.tcp.dsmapi_stub import RemoteDSMAPI

    api = RemoteDSMAPI(host, port, "large-transfer-diagnostic", secret,
                       server_hostname=server_name)
    try:
        await api.connect()
        registered = await wait_for_node_ids(
            api, len(requested_nodes) if requested_nodes else expected_nodes,
            required=requested_nodes,
        )
        nodes = requested_nodes or registered
        missing = sorted(set(nodes) - set(registered))
        if missing:
            raise ValueError(f"requested nodes are not registered: {missing}")
        result = await run_transfer_sweep(api, nodes, sizes)
        if matrix_smoke:
            result["matrix_2048"] = await run_matrix_smoke(api)
            result["all_cleaned"] = (
                result["all_cleaned"]
                and result["matrix_2048"]["cleanup_restored_capacity"]
            )
        result["registered_nodes"] = registered
        result["tested_nodes"] = nodes
        return result
    finally:
        await api.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=os.getenv("DSM_COORDINATOR_HOST", "localhost"))
    parser.add_argument("--port", type=int, default=int(os.getenv("DSM_COORDINATOR_PORT", "8443")))
    parser.add_argument("--server-name", default=os.getenv("DSM_TLS_SERVER_NAME"))
    parser.add_argument("--secret", default=os.getenv("DSM_CLIENT_ENROLLMENT_SECRET"))
    parser.add_argument("--sizes", type=parse_sizes,
                        default=DEFAULT_SIZES,
                        help="comma-separated byte counts (default: 64KiB,1,4,8,16,32MiB)")
    parser.add_argument("--node-id", action="append", dest="node_ids",
                        help="test only this registered node; repeat to select several")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--local-nodes", type=int, choices=range(1, 6), metavar="1..5",
                        help="launch an isolated authenticated localhost cluster")
    parser.add_argument("--local-work-dir", type=Path,
                        help="retain isolated local certificates and per-process diagnostic logs here")
    parser.add_argument("--expected-nodes", type=int, default=1,
                        help="wait for this many resource nodes in an existing cluster")
    parser.add_argument("--capacity-mib", type=int, default=128)
    parser.add_argument("--simulate-mbps", type=float,
                        help="throttle each local TCP sender at this simulated rate")
    parser.add_argument("--matrix-smoke", action="store_true",
                        help="also run authenticated 2048x2048 float32 multiplication with tile=2048")
    parser.add_argument("--node-operation-timeout", type=float,
                        help="override the local coordinator timeout for deliberate timeout/recovery experiments")
    args = parser.parse_args()

    if not args.secret and args.local_nodes is None:
        parser.error("set DSM_CLIENT_ENROLLMENT_SECRET or pass --secret")
    if args.simulate_mbps is not None and args.simulate_mbps <= 0:
        parser.error("--simulate-mbps must be positive")
    if args.local_nodes is not None:
        available = __import__("psutil").virtual_memory().available
        budget = args.local_nodes * args.capacity_mib * (1 << 20) * 2
        if budget > available * .7:
            parser.error("requested local node pools exceed 70% of currently available RAM")
        temporary = None
        if args.local_work_dir:
            work = args.local_work_dir.resolve()
            work.mkdir(parents=True, exist_ok=True)
        else:
            temporary = tempfile.TemporaryDirectory(prefix="dsm-large-transfer-")
            work = Path(temporary.name)
        try:
            coordinator = None
            nodes, handles = [], []
            try:
                coordinator, nodes, handles, env, port = local_cluster(
                    work, args.local_nodes, args.capacity_mib, args.simulate_mbps,
                    args.node_operation_timeout)
                os.environ.update(env)
                result = asyncio.run(execute("127.0.0.1", port, "localhost",
                                             env["DSM_CLIENT_ENROLLMENT_SECRET"],
                                             args.sizes, args.node_ids,
                                             expected_nodes=args.local_nodes,
                                             matrix_smoke=args.matrix_smoke))
                result["environment"] = "localhost subprocesses; authenticated TLS; simulated_bandwidth_mbps=" + str(args.simulate_mbps or 0)
            finally:
                for proc in nodes:
                    proc.terminate()
                if coordinator is not None:
                    coordinator.terminate()
                for proc in [*nodes, coordinator]:
                    if proc is not None:
                        try:
                            proc.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                for handle in handles:
                    handle.close()
        finally:
            if temporary is not None:
                temporary.cleanup()
    else:
        if args.simulate_mbps:
            os.environ["DSM_DIAGNOSTIC_BANDWIDTH_MBPS"] = str(args.simulate_mbps)
            print("For end-to-end simulation, also set DSM_DIAGNOSTIC_BANDWIDTH_MBPS on the coordinator and every node before starting them.", file=sys.stderr)
        os.environ["DSM_TRANSFER_DIAGNOSTICS"] = "1"
        result = asyncio.run(execute(args.host, args.port,
                                     args.server_name or args.host, args.secret,
                                     args.sizes, args.node_ids,
                                     expected_nodes=args.expected_nodes,
                                     matrix_smoke=args.matrix_smoke))
        result["environment"] = "connected coordinator; physical or user-provided network"
    output = json.dumps(result, indent=2, sort_keys=True)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(output + "\n", encoding="utf-8")
    print(output)
    return 0 if result["all_verified"] and result["all_cleaned"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
