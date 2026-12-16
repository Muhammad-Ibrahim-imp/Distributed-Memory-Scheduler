"""Interactive, channel-bound provisioning for the MARS LAN TUI.

The bootstrap TLS certificate is ephemeral. Operators must compare the
channel code on both terminals before the coordinator signs a worker CSR.
Runtime connections still use the project's CA and mutual TLS.
"""

import hashlib
import json
import re
import socket
import ssl
import struct
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

PAIR_PORT = 8444
MAX_MESSAGE = 32 * 1024
PAIR_TIMEOUT = 180


def _name(value):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, value)])


def _new_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _key_bytes(key):
    return key.private_bytes(serialization.Encoding.PEM,
                             serialization.PrivateFormat.TraditionalOpenSSL,
                             serialization.NoEncryption())


def _cert_bytes(cert):
    return cert.public_bytes(serialization.Encoding.PEM)


def _bootstrap_context(server, directory=None):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT)
    # tls-unique is defined for TLS 1.2. The code authenticates this handshake.
    context.minimum_version = context.maximum_version = ssl.TLSVersion.TLSv1_2
    context.options |= ssl.OP_NO_TICKET
    if server:
        key = _new_key()
        now = datetime.now(UTC)
        name = _name("MARS temporary pairing")
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(minutes=1))
                .not_valid_after(now + timedelta(hours=1)).sign(key, hashes.SHA256()))
        key_path, cert_path = Path(directory) / "pairing.key", Path(directory) / "pairing.pem"
        key_path.write_bytes(_key_bytes(key))
        cert_path.write_bytes(_cert_bytes(cert))
        try:
            context.load_cert_chain(cert_path, key_path)
        finally:
            key_path.unlink(missing_ok=True)
            cert_path.unlink(missing_ok=True)
    else:
        # The interactive channel-code comparison authenticates this initial
        # connection. No credentials are sent before the operator confirms it.
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return context


def pairing_code(connection):
    binding = connection.get_channel_binding("tls-unique")
    if not binding or connection.version() != "TLSv1.2" or connection.session_reused:
        raise ValueError("A fresh TLS 1.2 pairing connection is required.")
    digest = hashlib.sha256(b"MARS pairing v1\0" + binding).hexdigest()[:24].upper()
    return "-".join(digest[i:i + 4] for i in range(0, len(digest), 4))


def _read_exact(connection, count):
    data = bytearray()
    while len(data) < count:
        part = connection.recv(count - len(data))
        if not part:
            raise ConnectionError("The pairing connection closed.")
        data.extend(part)
    return bytes(data)


def send_message(connection, message):
    data = json.dumps(message, separators=(",", ":")).encode("utf-8")
    if len(data) > MAX_MESSAGE:
        raise ValueError("Pairing message is too large.")
    connection.sendall(struct.pack("!I", len(data)) + data)


def receive_message(connection):
    size = struct.unpack("!I", _read_exact(connection, 4))[0]
    if not 0 < size <= MAX_MESSAGE:
        raise ValueError("Invalid pairing message size.")
    message = json.loads(_read_exact(connection, size).decode("utf-8"))
    if not isinstance(message, dict):
        raise ValueError("Invalid pairing message.")
    return message


def sign_worker_request(pem, node_id, ca_cert, ca_key):
    if not re.fullmatch(r"node-[1-9][0-9]{0,5}", node_id):
        raise ValueError("Invalid worker label.")
    csr = x509.load_pem_x509_csr(pem.encode("ascii"))
    public_key = csr.public_key()
    if not csr.is_signature_valid or not isinstance(public_key, rsa.RSAPublicKey) or public_key.key_size < 2048:
        raise ValueError("Invalid worker certificate request.")
    now = datetime.now(UTC)
    # Use the coordinator's label and extensions. Never copy requested privileges.
    return (x509.CertificateBuilder().subject_name(_name(f"dsm-node-{node_id}"))
            .issuer_name(ca_cert.subject).public_key(public_key)
            .serial_number(x509.random_serial_number()).not_valid_before(now)
            .not_valid_after(min(now + timedelta(days=365), ca_cert.not_valid_after_utc))
            .add_extension(x509.KeyUsage(
                digital_signature=True, content_commitment=False, key_encipherment=True,
                data_encipherment=False, key_agreement=False, key_cert_sign=False,
                crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(public_key), False)
            .sign(ca_key, hashes.SHA256()))


def invite_worker(address, node_id, limit, secret, ca_cert, ca_key, confirm, port=PAIR_PORT,
                  display_code=None):
    context = _bootstrap_context(False)
    with socket.create_connection((address, port), timeout=15) as raw:
        with context.wrap_socket(raw, server_hostname=None) as connection:
            connection.settimeout(PAIR_TIMEOUT)
            code = pairing_code(connection)
            if display_code is not None:
                display_code(code)
            send_message(connection, {"node_id": node_id, "limit": limit})
            response = receive_message(connection)
            if response.get("accepted") is not True:
                return False
            if not confirm(code):
                send_message(connection, {"accepted": False})
                return False
            cert = sign_worker_request(response["csr"], node_id, ca_cert, ca_key)
            send_message(connection, {"accepted": True, "certificate": _cert_bytes(cert).decode("ascii"),
                                      "ca": _cert_bytes(ca_cert).decode("ascii"), "secret": secret})
            return True


def accept_worker(directory, approve, port=PAIR_PORT):
    """Wait for an invitation. Return its coordinator IP, label, limit and secret."""
    directory = Path(directory)
    context = _bootstrap_context(True, directory)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("0.0.0.0", port))
        listener.listen(4)
        while True:
            raw, peer = listener.accept()
            try:
                raw.settimeout(15)
                with context.wrap_socket(raw, server_side=True) as connection:
                    connection.settimeout(15)
                    code = pairing_code(connection)
                    request = receive_message(connection)
                    node_id, limit = request.get("node_id"), request.get("limit")
                    if (not isinstance(node_id, str) or not re.fullmatch(r"node-[1-9][0-9]{0,5}", node_id)
                            or type(limit) is not int or not 512 * 1024**2 <= limit <= 2**63 - 1):
                        raise ValueError("Invalid invitation.")
                    if not approve(peer[0], node_id, limit, code):
                        send_message(connection, {"accepted": False})
                        continue
                    connection.settimeout(PAIR_TIMEOUT)
                    key = _new_key()
                    csr = (x509.CertificateSigningRequestBuilder().subject_name(_name(node_id))
                           .sign(key, hashes.SHA256()))
                    send_message(connection, {"accepted": True, "csr": csr.public_bytes(
                        serialization.Encoding.PEM).decode("ascii")})
                    result = receive_message(connection)
                    if result.get("accepted") is not True:
                        continue
                    ca = x509.load_pem_x509_certificate(result["ca"].encode("ascii"))
                    cert = x509.load_pem_x509_certificate(result["certificate"].encode("ascii"))
                    cert.verify_directly_issued_by(ca)
                    if cert.public_key().public_numbers() != key.public_key().public_numbers():
                        raise ValueError("The issued certificate does not match the local key.")
                    secret = result["secret"]
                    if not isinstance(secret, str) or not re.fullmatch(r"[0-9a-f]{64}", secret):
                        raise ValueError("Invalid enrollment secret.")
                    certs = directory / "certs"
                    nodes = certs / "nodes"
                    nodes.mkdir(parents=True, exist_ok=True)
                    (certs / "ca.pem").write_bytes(_cert_bytes(ca))
                    (nodes / f"{node_id}.pem").write_bytes(_cert_bytes(cert))
                    (nodes / f"{node_id}.key").write_bytes(_key_bytes(key))
                    return peer[0], node_id, limit, secret
            except (OSError, ValueError, KeyError, TypeError, InvalidSignature, UnsupportedAlgorithm) as exc:
                raw.close()
                print(f"Pairing attempt failed ({type(exc).__name__}). Waiting for another request.", flush=True)
