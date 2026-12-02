"""Run a square NumPy matrix multiplication under a Windows process memory cap.

Usage: python matrix_oom_test.py 4000

The 2 GiB Windows Job Object limit applies to this process only. If Windows
does not let this script establish the limit, it exits before importing NumPy
or allocating matrices.
"""

import argparse
import sys


GIB = 1024**3
LIMIT_BYTES = 2 * GIB


def apply_windows_process_memory_limit(limit_bytes: int):
    if sys.platform != "win32":
        raise RuntimeError("This script requires Windows Job Objects.")

    try:
        import win32api
        import win32job
    except ImportError as exc:
        raise RuntimeError(
            "Missing pywin32. Install it with: "
            r"C:\Python315\python.exe -m pip install pywin32"
        ) from exc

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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dimension", type=int, help="square matrix side length")
    args = parser.parse_args()
    n = args.dimension
    if n < 1:
        parser.error("dimension must be a positive integer")

    try:
        job = apply_windows_process_memory_limit(LIMIT_BYTES)
    except Exception as exc:
        print(f"SAFETY SETUP FAILED: {exc}", file=sys.stderr)
        print("No matrices were allocated. Do not rerun without the limit.", file=sys.stderr)
        return 2

    try:
        import numpy as np
    except ImportError:
        print(
            r"NumPy is missing. Install it with: C:\Python315\python.exe -m pip install numpy",
            file=sys.stderr,
        )
        return 2

    matrix_bytes = n * n * np.dtype(np.float64).itemsize
    print(f"Dimension: {n} x {n}", flush=True)
    print(f"Memory cap: {LIMIT_BYTES / GIB:.1f} GiB for this process", flush=True)
    print(f"Three matrix buffers: {3 * matrix_bytes / GIB:.2f} GiB minimum", flush=True)

    try:
        print("Allocating A...", flush=True)
        a = np.ones((n, n), dtype=np.float64)
        print("Allocating B...", flush=True)
        b = np.ones((n, n), dtype=np.float64)
        print("Allocating C...", flush=True)
        c = np.empty((n, n), dtype=np.float64)
        print("Multiplying...", flush=True)
        np.matmul(a, b, out=c)
        print(f"SUCCESS; sample C[0, 0] = {c[0, 0]}", flush=True)
        return 0
    except MemoryError as exc:
        print(f"OUT OF MEMORY: {exc}", file=sys.stderr, flush=True)
        return 1
    finally:
        # Holding this reference keeps the Job Object in effect through cleanup.
        _ = job


if __name__ == "__main__":
    raise SystemExit(main())
