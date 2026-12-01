"""Run isolated, authenticated local and DSM matrix benchmark comparisons."""
from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import socket
import statistics
import subprocess
import sys
import time
from pathlib import Path

import yaml
from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PYTHON = sys.executable
def port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def run(cmd: list[str], *, cwd: Path, env: dict | None = None, timeout: int = 180) -> None:
    subprocess.run(cmd, cwd=cwd, env=env, check=True, timeout=timeout,
                   stdout=subprocess.DEVNULL)


def await_ready(proc: subprocess.Popen, log: Path, endpoint: tuple[str, int]) -> None:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"coordinator exited; see {log}")
        try:
            with socket.create_connection(endpoint, timeout=.2):
                return
        except OSError:
            time.sleep(.1)
    raise TimeoutError(f"coordinator did not listen; see {log}")


def cluster(root: Path, placement: str, compute: str, args) -> dict:
    work = root / f"{placement}-{compute}"
    work.mkdir(parents=True)
    run([PYTHON, str(ROOT / "scripts/gen_certs.py")], cwd=work)
    for name in ("node-2", "node-3"):
        run([PYTHON, str(ROOT / "scripts/gen_certs.py"), "--issue-node", name], cwd=work)
    certs = work / "certs"
    config = yaml.safe_load((ROOT / "configs/security.yaml").read_text(encoding="utf-8"))
    config["persistence"]["database_path"] = str(work / "security.db")
    config["audit"]["path"] = str(work / "audit.jsonl")
    config["enrollment"]["denylist_path"] = str(work / "denylist.json")
    security = work / "security.yaml"
    security.write_text(yaml.safe_dump(config), encoding="utf-8")
    scheduler = work / "scheduler.json"
    scheduler.write_text(json.dumps({"policy": placement}), encoding="utf-8")
    listen_port = port()
    env = os.environ.copy()
    env.update({"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1",
                "MKL_NUM_THREADS": "1", "NUMEXPR_NUM_THREADS": "1"})
    secret = secrets.token_urlsafe(32)
    env.update({
        "PYTHONUNBUFFERED": "1", "DSM_CERT_DIR": str(certs),
        "DSM_SECURITY_CONFIG": str(security), "DSM_SCHEDULER_CONFIG": str(scheduler),
        "DSM_NODE_ENROLLMENT_SECRET": secret, "DSM_CLIENT_ENROLLMENT_SECRET": secret,
        "DSM_TOKEN_KEY": Fernet.generate_key().decode("ascii"),
        "DSM_COMPUTE_SCHEDULER": compute, "SECURITY_HOST": "127.0.0.1",
        "SECURITY_PORT": str(listen_port), "NODE_CAPACITY_BYTES": str(512 * 1024 * 1024),
        "NODE_HEADROOM_FRACTION": "0", "NODE_HEADROOM_MIN_BYTES": "0",
        "NODE_COMPUTE_MEMORY_BYTES": str(256 * 1024 * 1024),
        "NODE_COMPUTE_SLOTS": "2", "NODE_HEARTBEAT_INTERVAL": "1",
        "DSM_TLS_SERVER_NAME": "localhost",
        "DSM_COORDINATOR_HOST": "127.0.0.1", "DSM_COORDINATOR_PORT": str(listen_port),
        "DSM_CA_CERT_FILE": str(certs / "ca.pem"),
        "DSM_CLIENT_CERT_FILE": str(certs / "client.pem"),
        "DSM_CLIENT_KEY_FILE": str(certs / "client.key"),
    })
    log_path = work / "coordinator.log"
    log = log_path.open("w", encoding="utf-8")
    coordinator = subprocess.Popen([PYTHON, str(ROOT / "scripts/coordinator_main.py")],
                                   cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    nodes = []
    handles = []
    try:
        await_ready(coordinator, log_path, ("127.0.0.1", listen_port))
        for name in ("node-1", "node-2", "node-3"):
            node_env = env.copy()
            node_env.update({"NODE_ID": name,
                             "DSM_NODE_CERT_FILE": str(certs / "nodes" / f"{name}.pem"),
                             "DSM_NODE_KEY_FILE": str(certs / "nodes" / f"{name}.key")})
            node_log_path = work / f"{name}.log"
            handle = node_log_path.open("w", encoding="utf-8")
            handles.append(handle)
            nodes.append(subprocess.Popen([PYTHON, str(ROOT / "scripts/node_main.py")],
                                          cwd=ROOT, env=node_env, stdout=handle,
                                          stderr=subprocess.STDOUT))
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            if all("[node] registered as " in (work / f"node-{i}.log").read_text(
                    errors="replace") for i in range(1, 4)):
                break
            if any(p.poll() is not None for p in nodes):
                raise RuntimeError(f"node exited in {work}")
            time.sleep(.2)
        else:
            raise TimeoutError(f"three-node cluster failed to register in {work}")
        time.sleep(2.2)  # allow multiple capability heartbeats to reach the coordinator
        import asyncio
        from network.tcp.dsmapi_stub import RemoteDSMAPI
        async def capabilities():
            api = RemoteDSMAPI("127.0.0.1", listen_port, "benchmark-check", secret,
                               server_hostname="localhost")
            try:
                await api.connect()
                nodes_now = await api.get_cluster_stats()
                capable = [node for node in nodes_now if node.compute_slots and node.compute_operations]
                if len(capable) != 3:
                    raise RuntimeError(f"expected 3 compute-capable nodes, observed {len(capable)}")
                return sorted(node.node_id for node in capable)
            finally:
                await api.close()
        client_env_keys = ("DSM_SECURITY_CONFIG", "DSM_CA_CERT_FILE", "DSM_CLIENT_CERT_FILE",
                           "DSM_CLIENT_KEY_FILE", "DSM_CLIENT_ENROLLMENT_SECRET")
        old_client_env = {key: os.environ.get(key) for key in client_env_keys}
        try:
            for key in client_env_keys:
                os.environ[key] = env[key]
            registered = asyncio.run(capabilities())
        finally:
            for key, value in old_client_env.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        output = work / "benchmark.json"
        run([PYTHON, str(ROOT / "scripts/benchmark_final.py"),
             "--mode", "optimized", "--input-access", "direct",
             "--dimensions", str(args.dimension), "--tile", str(args.tile),
             "--repeats", str(args.repeats), "--seed", str(args.seed),
             "--require-workers", "3", "--scheduler", compute,
             "--work-dir", str(work / "data"),
             "--output", str(output)], cwd=ROOT, env=env, timeout=900)
        row = json.loads(output.read_text(encoding="utf-8"))[0]
        row.update({"execution_mode": "distributed", "storage_policy": placement,
                    "compute_policy": compute,
                    "observed_worker_node_ids": sorted({node for sample in row["samples"]
                                                         for node in sample.get("worker_node_ids", [])}),
                    "registered_node_ids": registered,
                    "authenticated_tls": True})
        return row
    finally:
        for proc in [*nodes, coordinator]:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
        for handle in handles:
            handle.close()
        log.close()


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dimension", type=int, default=256)
    p.add_argument("--tile", type=int, default=128)
    p.add_argument("--repeats", type=int, default=3)
    p.add_argument("--seed", type=int, default=817)
    p.add_argument("--policies", nargs="+", default=["balanced", "ram", "cpu", "latency", "bandwidth"],
                   choices=("balanced", "ram", "cpu", "latency", "bandwidth"))
    p.add_argument("--compute-policies", nargs="+", default=["locality", "round_robin"],
                   choices=("locality", "round_robin"))
    p.add_argument("--output", type=Path, default=Path("results/c4-comparison.json"))
    p.add_argument("--work-root", type=Path, default=Path(".test-tmp/c4-comparison"))
    args = p.parse_args()
    if min(args.dimension, args.tile, args.repeats) <= 0:
        p.error("dimension, tile and repeats must be positive")
    root = (args.work_root / f"run-{time.time_ns()}").resolve()
    root.mkdir(parents=True, exist_ok=True)
    baseline_dir = root / "native"
    baseline_dir.mkdir(exist_ok=True)
    native_file = baseline_dir / "native.json"
    env = os.environ.copy()
    env.update({"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1",
                "MKL_NUM_THREADS": "1", "NUMEXPR_NUM_THREADS": "1"})
    run([PYTHON, str(ROOT / "scripts/benchmark_final.py"), "--mode", "native",
         "--dimensions", str(args.dimension), "--tile", str(args.tile),
         "--repeats", str(args.repeats), "--seed", str(args.seed),
         "--work-dir", str(baseline_dir / "data"), "--output", str(native_file)],
        cwd=ROOT, env=env, timeout=900)
    native = json.loads(native_file.read_text(encoding="utf-8"))[0]
    native.update({"execution_mode": "native", "storage_policy": "none",
                   "compute_policy": "none", "authenticated_tls": False,
                   "compute_median_s": statistics.median(x["compute_s"] for x in native["samples"]),
                   "end_to_end_median_s": native["median_s"]})
    rows = [native]
    for placement in args.policies:
        for compute in args.compute_policies:
            row = cluster(root, placement, compute, args)
            row["compute_median_s"] = statistics.median(sample["compute_s"] for sample in row["samples"])
            row["end_to_end_median_s"] = row["median_s"]
            row["compute_time_ratio_native_over_distributed"] = native["compute_median_s"] / row["compute_median_s"]
            row["end_to_end_time_ratio_native_over_distributed"] = native["end_to_end_median_s"] / row["end_to_end_median_s"]
            rows.append(row)
    report = {"schema": "c4-comparison-v1", "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "workload": {"kind": "float32 square matrix multiply", "dimension": args.dimension,
                           "tile": args.tile, "seed": args.seed, "repeats": args.repeats,
                           "correctness": "sampled output cells verified by benchmark_final.py"},
              "method": "native and DSM use the same deterministic inputs, dimensions, tile and repetitions; native compute time excludes saving its output, while distributed compute time is scheduler-plus-worker wall time; end-to-end includes output collection/save. Each distributed result uses a fresh authenticated TLS cluster with isolated SQLite/audit state",
              "results": rows}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    shutil.rmtree(root)
    print(f"Wrote {len(rows)} comparison records to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
