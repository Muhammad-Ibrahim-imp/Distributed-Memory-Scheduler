"""Console entry point for the Windows DSM matrix application."""

import asyncio
import atexit
from shutil import get_terminal_size
from textwrap import wrap
import ipaddress
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter, sleep


ROOT = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
MIB = 1024**2
PORT = 8443
MIN_CAP = 512 * MIB
BASE_MEMORY = 128 * MIB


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
    USE_COLOR = False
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
                USE_COLOR = True
        else:
            USE_COLOR = True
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
    show("Wait for a coordinator invitation.", "muted", indent=3)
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


def ask_worker_ips():
    def parse(raw):
        if not raw or raw.lower() == "local":
            return []
        addresses = []
        for value in raw.replace(",", " ").split():
            address = ipaddress.IPv4Address(value)
            if address.is_loopback or address.is_unspecified or address.is_multicast or address.is_reserved:
                raise ValueError("Enter LAN IPv4 addresses.")
            if str(address) in addresses:
                raise ValueError("Each worker address must be unique.")
            addresses.append(str(address))
        return addresses

    return ask("Enter worker LAN IPv4 addresses separated by commas. Leave blank for this computer only.", parse)


def session_ram_limit():
    import psutil

    available = psutil.virtual_memory().available // MIB
    requested = os.environ.get("MARS_RAM_MIB")
    if requested is not None:
        try:
            limit = int(requested)
        except ValueError:
            raise ValueError("MARS_RAM_MIB must be an integer in MiB.") from None
        if not MIN_CAP // MIB <= limit <= available:
            raise ValueError(f"MARS_RAM_MIB must be between {MIN_CAP // MIB} and {available}.")
    else:
        if available < MIN_CAP // MIB:
            raise ValueError("At least 512 MiB of available RAM is required.")
        limit = min(1536, max(MIN_CAP // MIB, available * 3 // 4))
    return limit * MIB


def coordinator_lan_address(worker):
    import socket

    # UDP connect selects the local route without sending application data.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
        route.connect((worker, 1))
        address = ipaddress.IPv4Address(route.getsockname()[0])
    if address.is_loopback or address.is_unspecified:
        raise ValueError("Could not determine the coordinator's LAN address.")
    return str(address)


def automatic_tile(rows, inner, columns, nodes, limit):
    requested = os.environ.get("MARS_TILE_SIZE")
    if requested is not None:
        candidates = [int(requested)]
    else:
        candidates = [512, 256, 1024, 128, 2048, 64, 4096, 8192]
    for tile in candidates:
        if tile < 1:
            raise ValueError("MARS_TILE_SIZE must be positive.")
        try:
            return tile, distributed_plan(rows, inner, columns, nodes, limit, tile)
        except ValueError:
            if requested is not None:
                raise
    raise ValueError("No automatic tile size fits the RAM budget. Increase MARS_RAM_MIB or set MARS_TILE_SIZE.")


def confirm_pairing(code):
    show(f"Pairing code  /  {code}", "lime")
    show("Compare this code with the worker terminal. Approve only if both codes match.", "muted")
    return ask_yes_no("Do the codes match and do you trust this worker?")


def ask_yes_no(prompt):
    while True:
        answer = read_line(paint(f"{prompt} [Y/N] ", "lime")).lower()
        if answer in ("y", "n"):
            return answer == "y"


def matrix_file(label):
    import numpy as np

    while True:
        path = file_path(f"Enter the path to matrix {label} (.npy).")
        try:
            if path.suffix.lower() != ".npy":
                raise ValueError("Choose a .npy file.")
            matrix = np.load(path, mmap_mode="r", allow_pickle=False)
            if not isinstance(matrix, np.ndarray) or matrix.ndim != 2 or min(matrix.shape) < 1:
                raise ValueError("Choose a nonempty two-dimensional matrix.")
            if matrix.dtype.kind != "f" or matrix.dtype.itemsize != 8:
                raise ValueError("Choose a float64 matrix.")
            shape = matrix.shape
            del matrix
            show(f"Matrix {label}  /  {shape[0]} x {shape[1]}", "lime")
            return path, shape
        except (OSError, ValueError, EOFError) as exc:
            show(f"! {exc}", "lime")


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


def apply_windows_process_memory_limit(limit_bytes: int):
    import win32api
    import win32job

    # pywin32 expects an empty name string here; None raises a TypeError.
    job = win32job.CreateJobObject(None, "")
    info = win32job.QueryInformationJobObject(
        job, win32job.JobObjectExtendedLimitInformation
    )
    info["BasicLimitInformation"]["LimitFlags"] |= (
        win32job.JOB_OBJECT_LIMIT_PROCESS_MEMORY
    )
    info["ProcessMemoryLimit"] = limit_bytes
    win32job.SetInformationJobObject(
        job, win32job.JobObjectExtendedLimitInformation, info
    )

    try:
        win32job.AssignProcessToJobObject(job, win32api.GetCurrentProcess())
    except Exception:
        win32api.CloseHandle(job)
        raise

    # Keep the Job Object handle alive until process exit.
    return job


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


def distributed_plan(rows, inner, columns, nodes, limit, tile):
    from network.serialization.framing import MAX_FRAME_SIZE

    reserve = session_reserve(limit)
    buffers = reserve - BASE_MEMORY
    height, depth, width = (min(dimension, tile) for dimension in (rows, inner, columns))
    largest_input = 8 * max(height * depth, depth * width)
    product = 8 * height * width
    peak_tile = max(largest_input, product)
    if peak_tile > min(MAX_FRAME_SIZE - MIB, buffers // 24):
        raise ValueError("Tile size exceeds the transfer or memory limit. Enter a smaller tile.")
    inputs = 8 * (rows * inner + inner * columns)
    quota = (limit - reserve) * 9 // 10
    result_space = quota - (inputs + nodes - 1) // nodes
    if nodes > 1:
        result_space -= largest_input  # Leave room for uneven tile placement.
    tasks = (((rows + tile - 1) // tile) * ((inner + tile - 1) // tile)
             * ((columns + tile - 1) // tile))
    if tasks > 10_000:
        raise ValueError("This tile size creates more than 10,000 tasks. Enter a larger tile.")
    # Each worker has one compute slot. Reserve space for every in-flight result.
    slots = min(nodes, tasks, buffers // (12 * peak_tile), result_space // product)
    if slots < 1:
        raise ValueError("The inputs and result tiles exceed the RAM budget. Adjust tile size, RAM or workers.")
    return slots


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


def session_command(directory, role, limit, host, node_id, secret, *arguments, port=PORT):
    prefix = [sys.executable]
    if not getattr(sys, "frozen", False):
        prefix.append(str(Path(__file__).resolve()))
    env = {
        name: value for name, value in os.environ.items()
        if not name.upper().startswith(("DSM_", "NODE_", "SECURITY_"))
    }
    env.update(
        SECURITY_HOST=host,
        SECURITY_PORT=str(port),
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
    if role in ("coordinator", "coordinator-wait"):
        import yaml

        # This private session has one authenticated client issuing bounded requests.
        config = yaml.safe_load(Path(env["DSM_SECURITY_CONFIG"]).read_text(encoding="utf-8"))
        config["rate_limit"]["connection_level"].update(bucket_capacity=64, refill_per_second=40)
        session_config = directory / "security.yaml"
        session_config.write_text(yaml.safe_dump(config), encoding="utf-8")
        env["DSM_SECURITY_CONFIG"] = str(session_config)
        env["DSM_CLIENT_ENROLLMENT_SECRET"] = secrets.token_hex(32)
    return [*prefix, "--matrix-session", role, str(limit), *map(str, arguments)], env


def start_session(directory, role, limit, host, node_id, secret, *arguments, port=PORT):
    command, env = session_command(directory, role, limit, host, node_id, secret, *arguments, port=port)
    sys.stdout.flush()
    completed = subprocess.run(command, cwd=directory, env=env)
    if completed.returncode:
        raise RuntimeError("The matrix session ended with an error.")


def coordinator(directory):
    from scripts import gen_certs, mars_pairing

    print()
    show("COORDINATOR  /  CONNECT WORKERS", "lime")
    addresses = ask_worker_ips()
    limit = session_ram_limit()
    show(f"RAM cap per computer  /  {limit // MIB} MiB", "muted")
    import socket

    host = "127.0.0.1"
    with socket.socket() as listener:
        listener.bind((host, 0))
        port = listener.getsockname()[1]
    if addresses:
        try:
            host = coordinator_lan_address(addresses[0])
        except (OSError, ValueError):
            host = ask_ip("Enter this coordinator's LAN IPv4 address.")
        show(f"Coordinator address  /  {host}", "muted")
        port = PORT
        with socket.socket() as listener:
            listener.bind((host, port))
        if host in addresses:
            raise ValueError("The worker list must exclude the coordinator's IP.")

    gen_certs.OUT = directory / "certs"
    gen_certs.initialize()
    ca_cert, ca_key = gen_certs.load_ca()
    secret = secrets.token_hex(32)
    count = len(addresses) + 1
    job_file = directory / "job.json"
    ready_file = directory / "ready"
    command, env = session_command(directory, "coordinator-wait", limit, host, "node-1",
                                   secret, count, job_file, port=port)
    sys.stdout.flush()
    process = subprocess.Popen(command, cwd=directory, env=env)
    try:
        for number, address in enumerate(addresses, start=2):
            node_id = f"node-{number}"
            while True:
                show(f"Inviting {address} as {node_id}...", "lime")
                try:
                    accepted = mars_pairing.invite_worker(
                        address, node_id, limit, secret, ca_cert, ca_key, confirm_pairing,
                        display_code=lambda code: show(f"Pairing code  /  {code}", "lime"))
                except (OSError, ValueError, KeyError) as exc:
                    show(f"Pairing failed ({type(exc).__name__}). Check the worker and LAN access.", "lime")
                    accepted = False
                if accepted:
                    break
                if not ask_yes_no("Retry this worker?"):
                    raise CancelSetup
        show("Waiting for authenticated workers...", "muted")
        deadline = perf_counter() + 180
        while not ready_file.exists():
            if process.poll() is not None:
                raise RuntimeError("The coordinator stopped before workers connected.")
            if perf_counter() > deadline:
                raise RuntimeError("Timed out waiting for authenticated workers.")
            sleep(0.2)
        show(f"Connected and authenticated  /  {count} computer(s), including coordinator", "lime")
        show("COORDINATOR  /  START A JOB", "lime")
        a_path, (rows, inner) = matrix_file("A")
        while True:
            b_path, (b_rows, columns) = matrix_file("B")
            if inner == b_rows:
                break
            show(f"Matrix B must have {inner} rows to multiply by matrix A.", "lime")

        block, slots = automatic_tile(rows, inner, columns, count, limit)
        show(f"Tile size  /  {block} elements", "muted")
        default_output = a_path.with_name(a_path.stem + "-result.npy")
        index = 2
        while default_output.exists():
            default_output = a_path.with_name(f"{a_path.stem}-result-{index}.npy")
            index += 1
        while True:
            output = ask(f"Result path (Enter for {default_output}).",
                         lambda raw: Path(raw.strip('"')).expanduser().resolve() if raw else default_output)
            if output.suffix.lower() == ".npy" and not output.exists() and output.parent.is_dir():
                break
            show("Choose an unused .npy filename in a folder that already exists.", "lime")
        if not ask_yes_no(f"Start multiplying {rows} x {inner} by {b_rows} x {columns}?"):
            raise CancelSetup
        if process.poll() is not None:
            raise RuntimeError("The coordinator stopped before the job started.")
        temporary = job_file.with_suffix(".tmp")
        temporary.write_text(json.dumps([block, slots, str(a_path), str(b_path), str(output)]),
                             encoding="utf-8")
        temporary.replace(job_file)
        if process.wait():
            raise RuntimeError("The matrix session ended with an error.")
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait()


def node(directory):
    import psutil
    from scripts import mars_pairing

    show("WORKER  /  WAIT FOR AN INVITATION", "lime")
    show(f"Listening on TCP {mars_pairing.PAIR_PORT}. Keep this terminal open.", "muted")

    def approve(peer, node_id, limit, code):
        show(f"Coordinator with IP {peer} wants to connect to you as {node_id}.", "lime")
        show(f"Requested RAM limit  /  {limit // MIB} MiB", "muted")
        show(f"Pairing code  /  {code}", "lime")
        show("Compare with the coordinator terminal before accepting.", "muted")
        if limit > psutil.virtual_memory().available:
            show("The requested RAM limit exceeds currently available memory.", "lime")
            return False
        return ask_yes_no("Connect?")

    host, node_id, limit, secret = mars_pairing.accept_worker(directory, approve)
    show("Enrollment credentials received. Connecting to the coordinator...", "muted")
    start_session(directory, "node", limit, host, node_id, secret)


async def multiply(nodes, block=None, slots=None, a=None, b=None, output=None, *, job_file=None):
    from application.matrix_multiplication.matrix_adapter import MatrixMultiplicationAdapter
    from compute import NetworkComputeAPI
    from network.tcp.dsmapi_stub import RemoteDSMAPI
    from scripts import coordinator_main, node_main

    host = os.environ["SECURITY_HOST"]
    port = int(os.environ.get("SECURITY_PORT", PORT))
    async with asyncio.TaskGroup() as tasks:
        server = tasks.create_task(coordinator_main.main())
        worker = tasks.create_task(node_main.main())
        api = RemoteDSMAPI(host, port, "matrix-app", os.environ["DSM_CLIENT_ENROLLMENT_SECRET"],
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
            if job_file is not None:
                job_file = Path(job_file)
                (job_file.parent / "ready").touch()
                while not job_file.exists():
                    await asyncio.sleep(0.2)
                block, slots, a, b, output = json.loads(job_file.read_text(encoding="utf-8"))
                stats = await api.get_cluster_stats()
                if len(stats) != nodes or not all(item.compute_slots for item in stats):
                    raise RuntimeError("A worker disconnected during setup. Start a new session.")
            print("Multiplying matrices...", flush=True)
            started = perf_counter()
            compute = NetworkComputeAPI(api, max_pending=slots, poll_interval=0.05,
                                        direct_local_reads=True)
            adapter = MatrixMultiplicationAdapter(
                api, block, compute, io_concurrency=1,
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


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--matrix-session":
        role, limit, *arguments = sys.argv[2:]
        try:
            # Keep the Windows Job Object handle alive for the session.
            job = apply_windows_process_memory_limit(int(limit))
            cap_working_set(int(limit))
            if role in ("coordinator", "coordinator-wait"):
                from common.types.errors import DSMTimeoutError, ObjectUnavailableError

                try:
                    if role == "coordinator-wait":
                        nodes, job_file = arguments
                        asyncio.run(multiply(int(nodes), job_file=job_file))
                    else:
                        nodes, block, slots, *paths = arguments
                        asyncio.run(multiply(int(nodes), int(block), int(slots), *paths))
                except* DSMTimeoutError:
                    print("A matrix transfer timed out. Check that both MARS windows are open "
                          "and the computers can still reach each other on the LAN.", flush=True)
                    raise SystemExit(1) from None
                except* (ObjectUnavailableError, ConnectionError) as failures:
                    print(f"Matrix job stopped: {failures.exceptions[0]}", flush=True)
                    print("Check the worker terminal for its last error, then start a new job.", flush=True)
                    raise SystemExit(1) from None
                except* (OSError, ValueError, RuntimeError) as failures:
                    print(f"Matrix job stopped: {failures.exceptions[0]}", flush=True)
                    raise SystemExit(1) from None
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
        except (OSError, ValueError, RuntimeError) as exc:
            print(f"MARS could not complete the session: {exc}", flush=True)
            raise SystemExit(1) from None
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
