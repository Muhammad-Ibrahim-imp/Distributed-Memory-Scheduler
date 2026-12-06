"""Forward the MARS site and keep its runs-on.dev redirect in sync."""

import http.client
import json
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.request import urlopen


# The existing public hostname is provisioned separately.
DOMAIN = "ramz"
HOST = r"[a-z0-9-]+\.app\.lhr\.life"
TUNNEL_READY = re.compile(rf"^({HOST}) tunneled with tls termination, https://\1\s*$")
TUNNEL_REMOVED = re.compile(rf"^tunnel ({HOST}) removed\s*$")


class RedirectError(Exception):
    pass


class RedirectSetupError(RedirectError):
    """A manual change is required before retrying."""


def call_registry(tool, arguments, token):
    payload = json.dumps({
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": tool, "arguments": arguments},
    })
    connection = http.client.HTTPSConnection("runs-on.dev", timeout=10)
    try:
        connection.request("POST", "/.well-known/mcp", body=payload, headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-03-26",
        })
        response = connection.getresponse()
        if response.status in (401, 403):
            raise RedirectSetupError("The token must be valid and have DNS-edit permission.")
        if response.status != 200:
            raise RedirectError(f"Registry returned HTTP {response.status}.")
        body = response.read().decode("utf-8")
        if response.headers.get("Content-Type", "").startswith("text/event-stream"):
            body = next(line[6:] for line in body.splitlines() if line.startswith("data: "))
        result = json.loads(body).get("result", {})
        if not result or result.get("isError"):
            detail = " ".join(item.get("text", "") for item in result.get("content", []))
            if re.search(r"auth_required|invalid_token|revoked_token|insufficient_scope|not_your_name|no_claimed_name", detail):
                raise RedirectSetupError("Use a valid DNS-edit token from the account that owns ramz.runs-on.dev.")
            raise RedirectError("The registry rejected the request.")
        return result.get("structuredContent") or json.loads(result["content"][0]["text"])
    finally:
        connection.close()


def sync_redirect(url, home_page, token):
    expected = home_page.read_bytes()
    with urlopen(url, timeout=10) as response:
        if response.geturl() != url or response.read(len(expected) + 1) != expected:
            raise RedirectError("The new tunnel did not return the MARS homepage.")

    call_registry("whoami", {}, token)
    record = call_registry("get_record", {"name": DOMAIN}, token)
    records = record["records"]
    if set(records) - {"URL"}:
        raise RedirectSetupError("The domain has DNS records. Clear them in the dashboard before using URL redirect mode.")
    if records.get("URL") != url:
        call_registry("update_records", {"name": DOMAIN, "records": {"URL": url}}, token)


def read_tunnel_events(stream, events):
    try:
        for line in stream:
            ready = TUNNEL_READY.fullmatch(line)
            removed = TUNNEL_REMOVED.fullmatch(line)
            if ready or removed:
                events.put((bool(ready), (ready or removed)[1]))
    finally:
        events.put(None)


def watch_tunnel(stream, home_page, token):
    events = queue.Queue()
    threading.Thread(target=read_tunnel_events, args=(stream, events), daemon=True).start()
    active = published = None
    retry_at = 0
    while True:
        timeout = max(0, retry_at - time.monotonic()) if token and active and active != published else None
        try:
            event = events.get(timeout=timeout)
        except queue.Empty:
            try:
                sync_redirect(f"https://{active}/", home_page, token)
            except RedirectSetupError as error:
                print(f"Automatic redirect paused: {error}", flush=True)
                print("Run start-website.bat -ConfigureRedirect to replace the token.", flush=True)
                token = ""
            except (RedirectError, OSError, ValueError, KeyError, IndexError, StopIteration, http.client.HTTPException):
                print("Redirect update pending. Retrying in 30 seconds.", flush=True)
                retry_at = time.monotonic() + 30
            else:
                published = active
                print(f"https://{DOMAIN}.runs-on.dev/ now points to https://{published}/", flush=True)
            continue

        if event is None:
            return
        ready, host = event
        if ready:
            active = host
            retry_at = 0
            print(f"Public tunnel: https://{host}/", flush=True)
        elif active == host:
            active = None


def main():
    home_page = Path(sys.argv[1])
    token = sys.stdin.readline().strip()
    if not token:
        print("Automatic redirect is off. Run start-website.bat -ConfigureRedirect to enable it.", flush=True)
    known_hosts = (Path(tempfile.gettempdir()) / "placeholder-website-known-hosts").as_posix()
    command = [
        "ssh.exe", "-nT", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "IdentityFile=none",
        "-o", "StrictHostKeyChecking=accept-new", "-o", f'UserKnownHostsFile="{known_hosts}"',
        "-o", "ConnectTimeout=25", "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=30",
        "-R", "80:127.0.0.1:8766", "nokey@localhost.run",
    ]
    try:
        while True:
            with subprocess.Popen(command, stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace") as ssh:
                try:
                    watch_tunnel(ssh.stdout, home_page, token)
                finally:
                    if ssh.poll() is None:
                        ssh.terminate()
            print("Tunnel disconnected. Reconnecting in 10 seconds.", flush=True)
            time.sleep(10)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
