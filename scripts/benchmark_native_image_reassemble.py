"""Compare the Python and optional native image-core copy loops."""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np

from application.image_processing.chunker import extract_tile, plan_tiles, reassemble
from application.image_processing.native_reassemble import native_available


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--height", type=int, default=2048)
    parser.add_argument("--width", type=int, default=2048)
    parser.add_argument("--channels", type=int, default=3)
    parser.add_argument("--tile", type=int, default=64)
    parser.add_argument("--halo", type=int, default=2)
    parser.add_argument("--repeats", type=int, default=7)
    args = parser.parse_args()
    if min(args.height, args.width, args.channels, args.tile, args.repeats) <= 0 or args.halo < 0:
        parser.error("dimensions, channels, tile, and repeats must be positive; halo cannot be negative")
    if not native_available():
        parser.error("compiled helper unavailable; run scripts/build_native_image_reassemble.py first")
    shape = (args.height, args.width, args.channels)
    image = np.random.default_rng(817).integers(0, 256, shape, dtype=np.uint8)
    specs = plan_tiles(args.height, args.width, args.tile, args.tile, args.halo)
    tiles = [extract_tile(image, spec) for spec in specs]
    output = {}
    for use_native, name in ((False, "python"), (True, "native")):
        fn = lambda: reassemble(tiles, specs, shape, image.dtype, use_native=use_native)
        expected = fn()
        np.testing.assert_array_equal(expected, image)
        for _ in range(2):
            fn()
        samples = []
        for _ in range(args.repeats):
            started = perf_counter()
            actual = fn()
            samples.append(perf_counter() - started)
            if not np.array_equal(actual, image):
                raise AssertionError(f"{name} reassembly differs from source image")
        output[name] = {"median_seconds": statistics.median(samples), "samples_seconds": samples}
    result = {"shape": shape, "dtype": "uint8", "tile": args.tile, "halo": args.halo,
              "tile_count": len(specs), "repeats": args.repeats, "equivalent": True,
              "results": output,
              "speedup": output["python"]["median_seconds"] / output["native"]["median_seconds"]}
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
