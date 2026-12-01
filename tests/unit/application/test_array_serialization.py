import struct

import numpy as np
import pytest

from application.framework.errors import InvalidInputError
from application.framework.serialization import pack_array, unpack_array


def _old_pack_array(arr):
    dtype = arr.dtype.str.encode("ascii")
    head = b"DSMA" + struct.pack("<BB", 1, len(dtype)) + dtype
    head += struct.pack("<B", arr.ndim) + struct.pack(f"<{arr.ndim}Q", *arr.shape)
    return head + np.ascontiguousarray(arr).tobytes()


@pytest.mark.parametrize("arr", [
    np.arange(24, dtype=np.uint16).reshape(4, 6),
    np.arange(20, dtype=np.float32).reshape(4, 5)[:, ::2],
    np.array(42, dtype=np.int64),
    np.empty((0, 3), dtype=np.float64),
    np.array(["2025-01-01", "NaT"], dtype="datetime64[D]"),
    np.array([1, 2, 3], dtype=">i4"),
])
def test_pack_array_preserves_wire_format_and_round_trips(arr):
    payload = pack_array(arr)
    assert payload == _old_pack_array(arr)
    np.testing.assert_array_equal(unpack_array(payload), arr)


def test_pack_array_rejects_object_dtype():
    with pytest.raises(InvalidInputError, match="unsupported dtype"):
        pack_array(np.array([object()], dtype=object))
