"""Compare tiled reads from .npy memmaps and Zarr matrix inputs."""
from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path
from time import perf_counter

import numpy as np


def _create_inputs(directory: Path, dimension: int, tile: int, seed: int):
    import zarr

    paths = ((directory / "a.npy", directory / "a.zarr"),
             (directory / "b.npy", directory / "b.zarr"))
    rng = np.random.default_rng(seed)
    for npy_path, zarr_path in paths:
        npy = np.lib.format.open_memmap(npy_path, mode="w+", dtype=np.float32,
                                        shape=(dimension, dimension))
        zarray = zarr.open_array(str(zarr_path), mode="w", shape=npy.shape,
                                 chunks=(tile, tile), dtype=np.float32)
        for row in range(0, dimension, tile):
            data = rng.standard_normal((min(tile, dimension - row), dimension), dtype=np.float32)
            npy[row:row + len(data)] = data
            zarray[row:row + len(data)] = data
        npy.flush()
        del npy, zarray
    return paths


def _read_tiled(path: Path, kind: str, tile: int) -> float:
    if kind == "npy":
        matrix = np.load(path, mmap_mode="r", allow_pickle=False)
    else:
        import zarr
        matrix = zarr.open_array(str(path), mode="r")
    checksum = 0.0
    for row in range(0, matrix.shape[0], tile):
        for col in range(0, matrix.shape[1], tile):
            block = np.asarray(matrix[row:row + tile, col:col + tile])
            checksum += float(block.sum(dtype=np.float64))
    return checksum


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dimension", type=int, default=1024)
    parser.add_argument("--tile", type=int, default=256)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--seed", type=int, default=817)
    parser.add_argument("--work-dir", type=Path, default=Path(".zarr-input-benchmark"))
    args = parser.parse_args()
    if min(args.dimension, args.tile, args.repeats) <= 0:
        parser.error("dimension, tile, and repeats must be positive")
    try:
        import zarr  # noqa: F401
    except ImportError:
        parser.error("install the optional zarr package to run this comparison")
    args.work_dir.mkdir(parents=True, exist_ok=True)
    paths = _create_inputs(args.work_dir, args.dimension, args.tile, args.seed)
    # Warm imports and filesystem caches before collecting source-read timings.
    warm_checksums = {
        kind: sum(_read_tiled(pair[index], kind, args.tile) for pair in paths)
        for kind, index in (("npy", 0), ("zarr", 1))
    }
    if not np.isclose(warm_checksums["npy"], warm_checksums["zarr"], rtol=1e-7, atol=1e-5):
        raise AssertionError(f"Zarr checksum differs from NPY: {warm_checksums}")
    results = {}
    checksums = {}
    for kind, index in (("npy", 0), ("zarr", 1)):
        samples = []
        for _ in range(args.repeats):
            started = perf_counter()
            checksum = sum(_read_tiled(pair[index], kind, args.tile) for pair in paths)
            samples.append(perf_counter() - started)
            checksums[kind] = checksum
        results[kind] = {"median_seconds": statistics.median(samples), "samples_seconds": samples}
    if not np.isclose(checksums["npy"], checksums["zarr"], rtol=1e-7, atol=1e-5):
        raise AssertionError(f"Zarr checksum differs from NPY: {checksums}")
    report = {"dimension": args.dimension, "tile": args.tile, "repeats": args.repeats,
              "warmups": 1, "input_bytes": 2 * args.dimension**2 * 4, "checksums": checksums,
              "equivalent": True, "results": results}
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
