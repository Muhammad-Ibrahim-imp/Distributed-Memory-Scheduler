"""Build the optional standalone C image reassembly library with GCC."""
from __future__ import annotations

import argparse
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    suffix = ".dll" if sys.platform == "win32" else ".dylib" if sys.platform == "darwin" else ".so"
    parser.add_argument("--output", type=Path,
                        default=root / "build" / f"native_image_reassemble{suffix}")
    parser.add_argument("--zig", type=Path, help="explicit path to the Zig executable (runs `zig cc`)")
    parser.add_argument("--target", help="Zig target triple; defaults to the Windows x64 GNU ABI on Windows")
    args = parser.parse_args()
    if args.zig:
        command = [str(args.zig), "cc"]
        target = args.target or ("x86_64-windows-gnu" if sys.platform == "win32" else None)
        if target:
            command.extend(["-target", target])
        if struct.calcsize("P") == 8 and target and not target.startswith("x86_64"):
            parser.error(f"Zig target {target!r} cannot build a library for this 64-bit Python")
    else:
        compiler = shutil.which("gcc")
        if not compiler:
            parser.error("GCC is required unless --zig is provided; Python fallback remains available")
        command = [compiler]
        target = subprocess.check_output([compiler, "-dumpmachine"], text=True).strip()
        if os.name == "nt" and struct.calcsize("P") == 8 and not target.startswith("x86_64"):
            parser.error(f"GCC target {target!r} cannot build a library for this 64-bit Python; Python fallback remains available")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    source = root / "application" / "image_processing" / "native" / "image_reassemble.c"
    flags = ["-O3", "-shared"] if sys.platform == "win32" else ["-O3", "-dynamiclib"] if sys.platform == "darwin" else ["-O3", "-shared", "-fPIC"]
    result = subprocess.run([*command, *flags, "-o", str(args.output), str(source)],
                            capture_output=True, text=True)
    if result.returncode:
        parser.error(result.stderr.strip() or f"compiler exited with status {result.returncode}")
    print(f"Built optional helper: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
