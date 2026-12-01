import os
from dataclasses import replace

import numpy as np
import pytest

from application.image_processing.chunker import extract_tile, plan_tiles, reassemble


@pytest.mark.parametrize("shape,dtype", [((37, 29), np.uint8), ((33, 27, 3), np.float32), ((17, 21, 2), np.int16)])
def test_python_reassembly_is_deterministic(shape, dtype):
    image = np.arange(np.prod(shape), dtype=dtype).reshape(shape)
    specs = plan_tiles(shape[0], shape[1], 8, 7, halo=2)
    tiles = [extract_tile(image, spec) for spec in specs]
    np.testing.assert_array_equal(reassemble(tiles, specs, shape, dtype, use_native=False), image)


def test_python_fallback_handles_noncontiguous_tiles():
    image = np.arange(31 * 23 * 3, dtype=np.uint8).reshape(31, 23, 3)
    specs = plan_tiles(31, 23, 8, 6, halo=1)
    tiles = [np.asfortranarray(extract_tile(image, spec)) for spec in specs]
    np.testing.assert_array_equal(reassemble(tiles, specs, image.shape, image.dtype), image)


def test_native_bridge_declines_dtype_and_malformed_specs(monkeypatch):
    from application.image_processing import native_reassemble

    def must_not_call_native(*_args):
        raise AssertionError("unsafe input reached native code")

    monkeypatch.setattr(native_reassemble, "_load_copy_tiles", lambda: (object(), must_not_call_native))
    image = np.arange(12, dtype=np.uint8).reshape(3, 4)
    specs = plan_tiles(3, 4, 3, 4)
    tiles = [extract_tile(image, specs[0])]
    assert not native_reassemble.copy_core_tiles(np.zeros(image.shape, dtype=np.float64), tiles, specs)
    expected = reassemble(tiles, specs, image.shape, np.float64, use_native=False)
    actual = reassemble(tiles, specs, image.shape, np.float64, use_native=True)
    np.testing.assert_array_equal(actual, expected)
    bad_spec = replace(specs[0], py0=-1, py1=2)
    assert not native_reassemble.copy_core_tiles(np.zeros(image.shape, dtype=image.dtype), tiles, [bad_spec])


@pytest.mark.parametrize("shape,dtype", [((37, 29), np.uint8), ((33, 27, 3), np.float32), ((17, 21, 2), np.int16)])
def test_compiled_reassembly_matches_python(shape, dtype):
    library = os.getenv("DSM_NATIVE_IMAGE_LIBRARY")
    if not library:
        pytest.skip("set DSM_NATIVE_IMAGE_LIBRARY to a built helper to test compiled path")
    from application.image_processing import native_reassemble

    native_reassemble._load_copy_tiles.cache_clear()
    assert native_reassemble.native_available()
    image = np.arange(np.prod(shape), dtype=dtype).reshape(shape)
    specs = plan_tiles(shape[0], shape[1], 8, 7, halo=2)
    tiles = [extract_tile(image, spec) for spec in specs]
    expected = reassemble(tiles, specs, shape, dtype, use_native=False)
    actual = reassemble(tiles, specs, shape, dtype, use_native=True)
    np.testing.assert_array_equal(actual, expected)
