"""Exercise the TUI handoff with real TLS, registration and matrix workers."""

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from scripts import gen_certs, mars_pairing, windows_matrix_app


def test_authenticated_workers_before_matrix_job(tmp_path, monkeypatch):
    coordinator = tmp_path / "coordinator"
    worker = tmp_path / "worker"
    coordinator.mkdir()
    (worker / "certs/nodes").mkdir(parents=True)
    monkeypatch.setattr(gen_certs, "OUT", coordinator / "certs")
    gen_certs.initialize()
    ca, ca_key = gen_certs.load_ca()
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    csr = (x509.CertificateSigningRequestBuilder()
           .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "node-2")]))
           .sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM).decode())
    cert = mars_pairing.sign_worker_request(csr, "node-2", ca, ca_key)
    (worker / "certs/ca.pem").write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    (worker / "certs/nodes/node-2.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (worker / "certs/nodes/node-2.key").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption()))
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    secret = "a" * 64
    job = coordinator / "job.json"
    limit = 512 * windows_matrix_app.MIB
    # This test exercises networking on every OS. Windows Job Object enforcement
    # is covered by the production entry point and requires a Windows desktop.
    harness = ("import scripts.windows_matrix_app as app; "
               "app.apply_windows_process_memory_limit=lambda _: None; "
               "app.cap_working_set=lambda _: None; app.main()")
    processes = []
    logs = []
    try:
        for directory, role, node_id, arguments in (
            (coordinator, "coordinator-wait", "node-1", (2, job)),
            (worker, "node", "node-2", ()),
        ):
            _, env = windows_matrix_app.session_command(
                directory, role, limit, "127.0.0.1", node_id, secret, *arguments, port=port)
            env["PYTHONPATH"] = str(windows_matrix_app.ROOT)
            log = (directory / "process.log").open("w", encoding="utf-8")
            logs.append(log)
            processes.append(subprocess.Popen(
                [sys.executable, "-c", harness, "--matrix-session", role, str(limit), *map(str, arguments)],
                cwd=directory, env=env, stdout=log, stderr=subprocess.STDOUT))
        deadline = time.monotonic() + 60
        while not (coordinator / "ready").exists():
            if any(process.poll() is not None for process in processes) or time.monotonic() > deadline:
                raise AssertionError("Cluster did not become ready: " + " / ".join(
                    (directory / "process.log").read_text(encoding="utf-8", errors="replace")
                    for directory in (coordinator, worker)))
            time.sleep(0.1)
        a = np.arange(12, dtype=np.float64).reshape(4, 3)
        b = np.arange(6, dtype=np.float64).reshape(3, 2)
        a_path, b_path, out = (coordinator / name for name in ("a.npy", "b.npy", "out.npy"))
        np.save(a_path, a)
        np.save(b_path, b)
        temporary = job.with_suffix(".tmp")
        temporary.write_text(json.dumps([2, 2, str(a_path), str(b_path), str(out)]), encoding="utf-8")
        temporary.replace(job)
        assert processes[0].wait(timeout=60) == 0, (coordinator / "process.log").read_text(
            encoding="utf-8", errors="replace")
        np.testing.assert_allclose(np.load(out), a @ b)
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=15)
        for log in logs:
            log.close()
