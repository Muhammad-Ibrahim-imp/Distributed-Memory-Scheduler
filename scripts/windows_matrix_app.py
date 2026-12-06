"""Console entry point for the Windows DSM matrix application."""

import asyncio
import atexit
from shutil import get_terminal_size
from textwrap import wrap
import ipaddress
from math import isqrt
import os
from pathlib import Path
import secrets
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter


ROOT = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
MIB = 1024**2
GIB = 1024 * MIB
PORT = 8443
MIN_CAP = 512 * MIB
BASE_MEMORY = 128 * MIB
LOCAL_HEADROOM = 384 * MIB


USE_COLOR = False
PALETTE = {"lime": "127;238;100", "text": "227;229;225", "muted": "166;166;166"}
WORDMARK = r"""
 __  __        _        ____        ____
|  \/  |      / \      |  _ \      / ___|
| |\/| |     / _ \     | |_) |     \___ \
| |  | |    / ___ \    |  _ <       ___) |
|_|  |_|   /_/   \_\   |_| \_\     |____/
""".strip("\n").splitlines()
BACKGROUND = "14;18;15"


def enable_theme():
    global USE_COLOR
    green = reset = ""
    if sys.stdout.isatty() and "NO_COLOR" not in os.environ and os.getenv("TERM") != "dumb":
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            kernel = ctypes.WinDLL("kernel32")
            kernel.GetStdHandle.restype = wintypes.HANDLE
            handle = wintypes.HANDLE(kernel.GetStdHandle(-11))
            mode = wintypes.DWORD()
            if kernel.GetConsoleMode(handle, ctypes.byref(mode)) and kernel.SetConsoleMode(
                handle, mode.value | 0x0004
            ):
                atexit.register(kernel.SetConsoleMode, handle, mode.value)
                green, reset = "\033[38;2;127;238;100m", "\033[0m"
        else:
            green, reset = "\033[38;2;127;238;100m", "\033[0m"
    USE_COLOR = bool(green)
    if USE_COLOR:
        # The alternate screen has no scrollback. Keep output in the main buffer.
        print(f"\033[48;2;{BACKGROUND}m\033]12;#7fee64\033\\", end="", flush=True)
        atexit.register(print, "\033[0m\033]112\033\\", end="", flush=True)


def layout():
    columns = get_terminal_size((80, 24)).columns
    width = max(1, min(70, columns - 2))
    return " " * ((columns - width) // 2), width


def paint(text, color):
    if not USE_COLOR:
        return text
    return f"\033[38;2;{PALETTE[color]}m{text}\033[39m"


def show(text, color="text", *, center=False, indent=0):
    margin, width = layout()
    indent = min(indent, width // 4)
    for row in wrap(text, width=width - indent):
        print(margin + " " * indent + paint(row.center(width) if center else row, color))


def read_line(prompt):
    lime = f"\033[38;2;{PALETTE['lime']}m" if USE_COLOR else ""
    try:
        return input(layout()[0] + prompt + lime).strip()
    finally:
        if USE_COLOR:
            print("\033[39m", end="", flush=True)


def entry(label, keys):
    show(label)
    print()
    show(keys, "muted")
    return read_line(paint("> ", "lime"))


def show_home():
    print()
    margin, width = layout()
    if width >= max(map(len, WORDMARK)):
        for row in WORDMARK:
            print(margin + paint(row.ljust(max(map(len, WORDMARK))).center(width), "lime"))
    else:
        show("MARS", "lime", center=True)
    print()
    show("1. Coordinator", "lime")
    show("Start a job using your matrix files.", "muted", indent=3)
    print()
    show("2. Worker node", "lime")
    show("Join a job using the coordinator's connection details.", "muted", indent=3)
    print()
    show("3. Exit", "lime")
    print()


class CancelSetup(Exception):
    pass


class PreviousStep(Exception):
    pass


def ask(prompt, parser=str.strip):
    while True:
        raw = entry(prompt, "Enter Continue  /  B Back  /  Q Cancel")
        if raw.lower() == "q":
            raise CancelSetup
        if raw.lower() == "b":
            raise PreviousStep
        try:
            return parser(raw)
        except (ValueError, OSError) as exc:
            show(f"! {exc} Try again.", "lime")


def ask_positive(prompt):
    def parse(raw):
        value = int(raw)
        if value <= 0:
            raise ValueError("enter a number greater than zero.")
        return value
    return ask(prompt, parse)


def ask_ip(prompt):
    def parse(raw):
        address = ipaddress.IPv4Address(raw)
        if address.is_loopback or address.is_unspecified or address.is_multicast:
            raise ValueError("enter a LAN IPv4 address.")
        return str(address)
    return ask(prompt, parse)


def collect_steps(steps):
    answers = []
    while len(answers) < len(steps):
        try:
            print()
            show(f"SETUP  /  STEP {len(answers) + 1} OF {len(steps)}", "lime")
            print()
            answers.append(steps[len(answers)](answers))
        except PreviousStep:
            if answers:
                answers.pop()
            else:
                print("This is the first step. Enter a value or type q to cancel.")
    return answers


def ask_ram(prompt):
    import psutil

    while True:
        limit = ask_positive(prompt) * MIB
        available = psutil.virtual_memory().available // MIB
        if MIN_CAP <= limit <= available * MIB:
            return limit
        print(f"Use at least {MIN_CAP // MIB} MiB. Available now: {available} MiB.")


def cap_working_set(limit):
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    setter = kernel.SetProcessWorkingSetSizeEx
    setter.argtypes = [wintypes.HANDLE, ctypes.c_size_t, ctypes.c_size_t, wintypes.DWORD]
    setter.restype = wintypes.BOOL
    hard_maximum = 0x04  # QUOTA_LIMITS_HARDWS_MAX_ENABLE
    if not setter(kernel.GetCurrentProcess(), 50 * 4096, limit, hard_maximum):
        raise ctypes.WinError(ctypes.get_last_error())


def session_reserve(limit):
    return max(384 * MIB, 3 * limit // 8)


def local_workspace(rows, inner, columns):
    return LOCAL_HEADROOM + 8 * (rows * inner + inner * columns + rows * columns)


def distributed_plan(rows, inner, columns, nodes, limit):
    from network.serialization.framing import MAX_FRAME_SIZE

    reserve = session_reserve(limit)
    buffers = reserve - BASE_MEMORY
    # Allow room for copies in TLS, protobuf, the worker, and the coordinator.
    side_limit = isqrt(min((MAX_FRAME_SIZE - MIB) // 8, buffers // (24 * 8)))
    side = min(max(rows, inner, columns), side_limit)
    if side >= 128 and side < max(rows, inner, columns):
        side = side // 128 * 128

    inputs = 8 * (rows * inner + inner * columns)
    quota = (limit - reserve) * 9 // 10
    while side:
        largest_input = 8 * max(min(rows, side) * min(inner, side),
                                min(inner, side) * min(columns, side))
        product = 8 * min(rows, side) * min(columns, side)
        # Leave one input tile for placement imbalance, plus space for results in flight.
        result_space = quota - (inputs + nodes - 1) // nodes - largest_input
        tasks = ((rows + side - 1) // side * ((inner + side - 1) // side)
                 * ((columns + side - 1) // side))
        slots = min(nodes, tasks, buffers // (12 * side**2 * 8), result_space // product)
        if slots > 0 and tasks <= 10_000:
            return side, slots
        side = max(1, (side - 1) // 128 * 128) if side > 1 else 0
    raise ValueError("The selected RAM cannot fit the distributed inputs and a batch of tiles. "
                     "Increase the allocation or choose smaller matrices.")


def file_path(prompt):
    return ask(prompt, lambda value: Path(value.strip('"')).expanduser().resolve())


def read_pem(label, path):
    show(f"Paste the {label}, including the BEGIN and END lines.")
    print()
    show("B Back  /  Q Cancel", "muted")
    while True:
        lines = []
        for _ in range(128):
            line = read_line(paint("> ", "lime"))
            if line.lower() == "q":
                raise CancelSetup
            if line.lower() == "b":
                raise PreviousStep
            lines.append(line)
            if line.startswith("-----END "):
                path.write_text("\n".join(lines) + "\n", encoding="ascii")
                return
        print(f"The {label} did not include an END line. Paste it again, or press q to cancel.")


def start_session(directory, role, limit, host, node_id, secret, *arguments):
    prefix = [sys.executable]
    if not getattr(sys, "frozen", False):
        prefix.append(str(Path(__file__).resolve()))
    env = {
        name: value for name, value in os.environ.items()
        if not name.upper().startswith(("DSM_", "NODE_", "SECURITY_"))
    }
    env.update(
        SECURITY_HOST=host,
        SECURITY_PORT=str(PORT),
        DSM_TLS_SERVER_NAME="coordinator",
        DSM_SECURITY_CONFIG=str(ROOT / "configs" / "security.yaml"),
        DSM_SCHEDULER_CONFIG=str(ROOT / "configs" / "scheduler.json"),
        DSM_NODE_ENROLLMENT_SECRET=secret,
        NODE_ID=node_id,
        NODE_CAPACITY_BYTES=str(limit - session_reserve(limit)),
        NODE_HEADROOM_FRACTION="0",
        NODE_HEADROOM_MIN_BYTES="0",
        NODE_COMPUTE_SLOTS="1",
        NODE_HEARTBEAT_INTERVAL="1",
        DSM_NODE_OPERATION_TIMEOUT="120",
        NODE_COMPUTE_MEMORY_BYTES=str(9 * (session_reserve(limit) - BASE_MEMORY) // 24),
        DSM_WORKER_TILE_CACHE_BYTES="0",
        OPENBLAS_NUM_THREADS="4",
        OMP_NUM_THREADS="4",
        MKL_NUM_THREADS="4",
    )
    if role == "coordinator":
        import yaml

        # This private session has one authenticated client issuing bounded requests.
        config = yaml.safe_load(Path(env["DSM_SECURITY_CONFIG"]).read_text(encoding="utf-8"))
        config["rate_limit"]["connection_level"].update(bucket_capacity=64, refill_per_second=40)
        session_config = directory / "security.yaml"
        session_config.write_text(yaml.safe_dump(config), encoding="utf-8")
        env["DSM_SECURITY_CONFIG"] = str(session_config)
        env["DSM_CLIENT_ENROLLMENT_SECRET"] = secrets.token_hex(32)
    sys.stdout.flush()
    completed = subprocess.run(
        [*prefix, "--matrix-session", role, str(limit), *map(str, arguments)],
        cwd=directory, env=env,
    )
    if completed.returncode:
        raise RuntimeError("The matrix session ended with an error.")


def coordinator(directory):
    import numpy as np
    import socket
    from scripts import gen_certs

    def matrix_path(label, shape):
        while True:
            path = file_path(f"Paste the path to matrix {label} (a float64 .npy file shaped {shape}).")
            if path.suffix.lower() == ".npy":
                try:
                    matrix = np.load(path, mmap_mode="r", allow_pickle=False)
                    if isinstance(matrix, np.ndarray) and matrix.shape == shape and matrix.dtype.kind == "f" and matrix.dtype.itemsize == 8:
                        return path
                except (OSError, ValueError, EOFError):
                    pass
            print(f"Choose a readable float64 .npy file with shape {shape}.")

    def b_rows(answers):
        while True:
            rows = ask_positive(f"Matrix B rows must match the {answers[3]} columns in matrix A.")
            if rows == answers[3]:
                return rows
            print("Enter the matching number, or type b to change matrix A's columns.")

    def run_plan(answers):
        nodes, limit, rows, inner, _, columns, *_ = answers
        estimate = local_workspace(rows, inner, columns)
        print(f"Estimated RAM to run on this computer alone: {estimate / GIB:.2f} GiB.")
        if nodes == 1 or estimate <= limit:
            print("MARS will run on this computer.")
            return None
        try:
            block, slots = distributed_plan(rows, inner, columns, nodes, limit)
        except ValueError as exc:
            print(exc)
            print("Go back to adjust the setup, or type q to cancel.")
            raise PreviousStep from exc
        print(f"MARS will split the job across {nodes} computers using {block} x {block} tiles.")
        return block, slots

    def output_path():
        while True:
            output = file_path("Where should MARS save the result? Enter a new .npy path.")
            if output.suffix.lower() == ".npy" and not output.exists() and output.parent.is_dir():
                return output
            print("Choose an unused .npy filename in a folder that already exists.")

    def connection(answers):
        if answers[8][0] is None:
            return None
        while True:
            host = ask_ip("Enter this computer's LAN IPv4 address so workers can connect.")
            try:
                with socket.socket() as listener:
                    listener.bind((host, PORT))
                return host
            except OSError:
                print(f"MARS could not listen on {host}:{PORT}. Check the address and whether MARS is already running.")

    print()
    show("COORDINATOR  /  START A JOB", "lime")
    show("Have both matrix files ready.", "muted")
    nodes, limit, _, _, _, _, a_path, b_path, (plan, output), host = collect_steps([
        lambda _: ask_positive("How many computers will take part? Include this computer. Enter 1 to run locally."),
        lambda _: ask_ram("How much RAM may MARS use on each computer (MiB)?"),
        lambda _: ask_positive("How many rows does matrix A have?"),
        lambda _: ask_positive("How many columns does matrix A have?"),
        b_rows,
        lambda _: ask_positive("How many columns does matrix B have?"),
        lambda a: matrix_path("A", (a[2], a[3])),
        lambda a: matrix_path("B", (a[4], a[5])),
        lambda a: (run_plan(a), output_path()),
        connection,
    ])
    if plan is None:
        start_session(directory, "local", limit, "127.0.0.1", "node-1", "", a_path, b_path, output)
        return
    block, slots = plan

    gen_certs.OUT = directory / "certs"
    gen_certs.initialize()
    ca = gen_certs.load_ca()
    secret = secrets.token_hex(32)
    for number in range(1, nodes + 1):
        node_id = f"node-{number}"
        if number > 1:
            gen_certs.issue_node(node_id, *ca)
        print(f"\n{node_id}{' (coordinator worker)' if number == 1 else ''}")
        print(f"Coordinator IP: {host}\nRAM (MiB): {limit // 1024**2}")
        print(f"Enrollment secret: {secret}")
        for name in (f"nodes/{node_id}.key", f"nodes/{node_id}.pem", "ca.pem"):
            print(f"{name}\n{(gen_certs.OUT / name).read_text(encoding='ascii')}", end="")
    start_session(directory, "coordinator", limit, host, "node-1", secret,
                  nodes, block, slots, a_path, b_path, output)


def node(directory):
    import re
    def match(pattern, message):
        def parse(value):
            if not re.fullmatch(pattern, value):
                raise ValueError(message)
            return value
        return parse

    certs = directory / "certs"
    (certs / "nodes").mkdir(parents=True)
    print()
    show("WORKER  /  JOIN A JOB", "lime")
    show("Keep the coordinator open and use the details for this worker.", "muted")
    host, node_id, limit, secret, *_ = collect_steps([
        lambda _: ask_ip("Enter the coordinator's LAN IPv4 address."),
        lambda _: ask("Enter the node ID shown for this computer.", match(r"node-[1-9][0-9]*", "Use the node-N format.")),
        lambda _: ask_ram("Enter the same RAM limit (MiB) shown by the coordinator."),
        lambda _: ask("Paste the enrollment secret.", match(r"[0-9a-f]{64}", "Use the 64-character secret.")),
        lambda a: read_pem("node key", certs / "nodes" / f"{a[1]}.key"),
        lambda a: read_pem("node certificate", certs / "nodes" / f"{a[1]}.pem"),
        lambda _: read_pem("CA certificate", certs / "ca.pem"),
    ])
    start_session(directory, "node", limit, host, node_id, secret)


async def multiply(nodes, block, slots, a, b, output):
    from application.matrix_multiplication.matrix_adapter import MatrixMultiplicationAdapter
    from compute import NetworkComputeAPI
    from network.tcp.dsmapi_stub import RemoteDSMAPI
    from scripts import coordinator_main, node_main

    host = os.environ["SECURITY_HOST"]
    async with asyncio.TaskGroup() as tasks:
        server = tasks.create_task(coordinator_main.main())
        worker = tasks.create_task(node_main.main())
        api = RemoteDSMAPI(host, PORT, "matrix-app", os.environ["DSM_CLIENT_ENROLLMENT_SECRET"],
                           server_hostname="coordinator", request_timeout=480)
        try:
            for attempt in range(20):
                try:
                    await api.connect()
                    break
                except ConnectionRefusedError:
                    if attempt == 19:
                        raise
                    await asyncio.sleep(0.25)
            print(f"Waiting for {nodes} node(s). Press Ctrl+C to cancel.")
            while True:
                stats = await api.get_cluster_stats()
                if len(stats) == nodes and all(item.compute_slots for item in stats):
                    if any(item.total_memory != int(os.environ["NODE_CAPACITY_BYTES"]) for item in stats):
                        raise ValueError("A joined node has the wrong RAM allocation. Restart and use the same cap.")
                    break
                await asyncio.sleep(1)
            print("Multiplying matrices...", flush=True)
            started = perf_counter()
            adapter = MatrixMultiplicationAdapter(
                api, block, NetworkComputeAPI(api, max_pending=slots), io_concurrency=1,
                task_concurrency=slots, fused_upload=True,
            )
            output = Path(output)
            with TemporaryDirectory(dir=output.parent) as temporary:
                partial = Path(temporary) / "result.npy"
                await adapter.run_memmaps_streamed(a, b, partial)
                # On Windows rename fails if another process has already created the output.
                os.rename(partial, output)
            print(f"Result saved to {output} ({perf_counter() - started:.1f} seconds)")
        finally:
            server.cancel()
            worker.cancel()
            await api.close()


def multiply_local(a_path, b_path, output, limit):
    import numpy as np

    a = np.load(a_path, mmap_mode="r", allow_pickle=False)
    b = np.load(b_path, mmap_mode="r", allow_pickle=False)
    output = Path(output)
    print("Multiplying on this computer...", flush=True)
    started = perf_counter()
    with TemporaryDirectory(dir=output.parent) as temporary:
        partial = Path(temporary) / "result.npy"
        result = np.lib.format.open_memmap(partial, mode="w+", dtype=np.float64,
                                              shape=(a.shape[0], b.shape[1]))
        try:
            available = max(0, limit - LOCAL_HEADROOM - b.nbytes)
            rows_per_batch = max(1, min(a.shape[0], available // (8 * (a.shape[1] + b.shape[1]))))
            for start in range(0, a.shape[0], rows_per_batch):
                stop = start + rows_per_batch
                np.matmul(a[start:stop], b, out=result[start:stop])
            result.flush()
        finally:
            del result
        os.rename(partial, output)
    print(f"Result saved to {output} ({perf_counter() - started:.1f} seconds)")


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--matrix-session":
        from matrix_oom_test import apply_windows_process_memory_limit

        role, limit, *arguments = sys.argv[2:]
        job = apply_windows_process_memory_limit(int(limit))
        try:
            cap_working_set(int(limit))
            if role == "coordinator":
                nodes, block, slots, *paths = arguments
                from common.types.errors import DSMTimeoutError, ObjectUnavailableError

                try:
                    asyncio.run(multiply(int(nodes), int(block), int(slots), *paths))
                except* DSMTimeoutError:
                    print("A matrix transfer timed out. Check that both MARS windows are open "
                          "and the computers can still reach each other on the LAN.", flush=True)
                    raise SystemExit(1) from None
                except* (ObjectUnavailableError, ConnectionError) as failures:
                    print(f"Matrix job stopped: {failures.exceptions[0]}", flush=True)
                    print("Check the worker terminal for its last error, then start a new job.", flush=True)
                    raise SystemExit(1) from None
            elif role == "local":
                multiply_local(*arguments, int(limit))
            else:
                from scripts.node_main import main as run_node
                from network.security.tls import client_context

                node_id = os.environ["NODE_ID"]
                client_context(f"certs/nodes/{node_id}.pem", f"certs/nodes/{node_id}.key")
                asyncio.run(run_node(stop_after_disconnect=True))
        except KeyboardInterrupt:
            return
        except MemoryError:
            print("MARS ran out of memory under the selected RAM cap.", flush=True)
            raise SystemExit(1) from None
        finally:
            # Keep the Job Object handle alive through session cleanup.
            _ = job
        return

    enable_theme()
    while True:
        try:
            show_home()
            choice = read_line(paint("Choose a role: ", "text")).lower()
            if choice in ("3", "q"):
                return
            if choice in ("1", "2"):
                role = "Coordinator" if choice == "1" else "Worker node"
                try:
                    with TemporaryDirectory(prefix="dsm-matrix-") as directory:
                        (coordinator if choice == "1" else node)(Path(directory))
                except CancelSetup:
                    print(f"\n{role} setup cancelled. Your entered details were discarded.")
                except (OSError, ValueError, RuntimeError) as exc:
                    print(f"\nMARS could not continue: {exc}")
                    print("Your setup has returned to the role menu. Please try again.\n")
            else:
                print("Please enter 1, 2, or 3 so MARS knows how to continue.")
        except (EOFError, KeyboardInterrupt):
            return


if __name__ == "__main__":
    main()
