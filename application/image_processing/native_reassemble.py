"""Optional ctypes bridge for the compiled image tile copy helper."""
from __future__ import annotations

import ctypes
import os
import sys
from functools import lru_cache
from pathlib import Path
from typing import Sequence

import numpy as np

from application.image_processing.chunker import TileSpec


class _Tile(ctypes.Structure):
    _fields_ = [("data", ctypes.c_void_p), ("row_stride", ctypes.c_size_t),
                ("col_stride", ctypes.c_size_t), ("y", ctypes.c_size_t),
                ("x", ctypes.c_size_t), ("source_y", ctypes.c_size_t),
                ("source_x", ctypes.c_size_t), ("height", ctypes.c_size_t),
                ("width", ctypes.c_size_t)]


@lru_cache(maxsize=1)
def _load_copy_tiles():
    configured = os.getenv("DSM_NATIVE_IMAGE_LIBRARY")
    suffix = ".dll" if os.name == "nt" else ".dylib" if sys.platform == "darwin" else ".so"
    default = Path(__file__).resolve().parents[2] / "build" / f"native_image_reassemble{suffix}"
    path = Path(configured) if configured else default
    try:
        library = ctypes.CDLL(str(path))
        function = library.copy_image_cores
        function.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t,
                            ctypes.POINTER(_Tile), ctypes.c_size_t)
        function.restype = ctypes.c_int
        return library, function
    except (AttributeError, OSError):
        return None


def native_available() -> bool:
    return _load_copy_tiles() is not None


def copy_core_tiles(output: np.ndarray, tiles: Sequence[np.ndarray],
                    specs: Sequence[TileSpec]) -> bool:
    """Copy validated C-contiguous image cores; return False to use Python fallback."""
    loaded = _load_copy_tiles()
    if (loaded is None or output.ndim < 2 or output.dtype.hasobject
            or not output.flags.writeable or not output.flags.c_contiguous or len(tiles) != len(specs)):
        return False
    height, width = output.shape[:2]
    for tile, spec in zip(tiles, specs):
        if (tile.dtype != output.dtype or not tile.flags.c_contiguous or tile.ndim != output.ndim
                or tile.shape[2:] != output.shape[2:]
                or tile.shape[:2] != spec.padded_shape):
            return False
        if not (0 <= spec.py0 <= spec.y0 <= spec.y1 <= spec.py1 <= height
                and 0 <= spec.px0 <= spec.x0 <= spec.x1 <= spec.px1 <= width):
            return False
        source_y, source_x = spec.y0 - spec.py0, spec.x0 - spec.px0
        core_h, core_w = spec.core_shape
        if (source_y < 0 or source_x < 0 or source_y + core_h > tile.shape[0]
                or source_x + core_w > tile.shape[1]):
            return False
    pixel_bytes = int(np.prod(output.shape[2:], dtype=object)) * output.dtype.itemsize if output.ndim > 2 else output.dtype.itemsize
    descriptors = (_Tile * len(tiles))(*(
        _Tile(tile.ctypes.data, tile.strides[0], tile.strides[1], spec.y0, spec.x0,
              spec.y0 - spec.py0, spec.x0 - spec.px0, *spec.core_shape)
        for tile, spec in zip(tiles, specs)
    ))
    _, function = loaded
    try:
        return function(output.ctypes.data, output.strides[0], pixel_bytes,
                        descriptors, len(descriptors)) == 0
    except (OSError, TypeError, ValueError):
        return False
