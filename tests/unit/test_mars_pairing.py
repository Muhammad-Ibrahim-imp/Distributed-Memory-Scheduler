import socket
import struct
import threading
import time

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from scripts import gen_certs, mars_pairing


def test_pairing_rejects_then_issues_for_local_key(tmp_path, monkeypatch):
    monkeypatch.setattr(gen_certs, "OUT", tmp_path / "authority")
    gen_certs.initialize()
    ca, ca_key = gen_certs.load_ca()
    worker_dir = tmp_path / "worker"
    worker_dir.mkdir()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    codes, results, errors = [], [], []

    def approve(peer, node_id, limit, code):
        codes.append(code)
        return len(codes) > 1

    def worker():
        try:
            results.append(mars_pairing.accept_worker(worker_dir, approve, port))
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    secret = "a" * 64
    for attempt in range(50):
        try:
            # The worker declines the first invitation.
            assert not mars_pairing.invite_worker(
                "127.0.0.1", "node-2", 512 * 1024**2, secret, ca, ca_key,
                lambda code: pytest.fail("A declined worker must not be confirmed"), port)
            break
        except ConnectionRefusedError:
            if attempt == 49:
                raise
            time.sleep(0.02)
    assert not (worker_dir / "certs").exists()
    # The coordinator can also reject the matching-code check.
    assert not mars_pairing.invite_worker(
        "127.0.0.1", "node-2", 512 * 1024**2, secret, ca, ca_key,
        lambda code: False, port)
    assert not (worker_dir / "certs").exists()

    def confirm(code):
        assert code == codes[-1]
        return True

    assert mars_pairing.invite_worker("127.0.0.1", "node-2", 512 * 1024**2,
                                     secret, ca, ca_key, confirm, port)
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert not errors
    assert results == [("127.0.0.1", "node-2", 512 * 1024**2, secret)]
    cert = x509.load_pem_x509_certificate((worker_dir / "certs/nodes/node-2.pem").read_bytes())
    key = serialization.load_pem_private_key(
        (worker_dir / "certs/nodes/node-2.key").read_bytes(), password=None)
    cert.verify_directly_issued_by(ca)
    assert cert.public_key().public_numbers() == key.public_key().public_numbers()
    assert not (worker_dir / "certs/ca.key").exists()


def test_signing_rejects_invalid_label_and_weak_key(tmp_path, monkeypatch):
    monkeypatch.setattr(gen_certs, "OUT", tmp_path)
    gen_certs.initialize()
    ca, ca_key = gen_certs.load_ca()
    key = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    csr = (x509.CertificateSigningRequestBuilder()
           .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test")]))
           .sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM).decode())
    with pytest.raises(ValueError, match="label"):
        mars_pairing.sign_worker_request(csr, "../escape", ca, ca_key)
    with pytest.raises(ValueError, match="certificate request"):
        mars_pairing.sign_worker_request(csr, "node-2", ca, ca_key)


def test_message_size_is_bounded():
    left, right = socket.socketpair()
    with left, right:
        left.sendall(struct.pack("!I", mars_pairing.MAX_MESSAGE + 1))
        with pytest.raises(ValueError, match="size"):
            mars_pairing.receive_message(right)
