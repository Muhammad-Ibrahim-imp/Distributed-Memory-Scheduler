import numpy as np
import pytest

zarr = pytest.importorskip("zarr")

from application.matrix_multiplication.matrix_adapter import MatrixMultiplicationAdapter
from application.matrix_multiplication.zarr_adapter import ZarrMatrixMultiplicationAdapter
from tests.mocks.mock_dsm_api import MockDSMAPI


@pytest.mark.asyncio
async def test_zarr_and_npy_inputs_upload_identical_matrix_blocks(tmp_path):
    rng = np.random.default_rng(21)
    a = rng.standard_normal((9, 7), dtype=np.float32)
    b = rng.standard_normal((7, 11), dtype=np.float32)
    a_npy, b_npy = tmp_path / "a.npy", tmp_path / "b.npy"
    np.save(a_npy, a)
    np.save(b_npy, b)
    a_zarr, b_zarr = tmp_path / "a.zarr", tmp_path / "b.zarr"
    for path, matrix in ((a_zarr, a), (b_zarr, b)):
        store = zarr.open_array(str(path), mode="w", shape=matrix.shape,
                                chunks=(4, 3), dtype=matrix.dtype)
        store[:] = matrix

    npy_dsm, zarr_dsm = MockDSMAPI(), MockDSMAPI()
    npy_adapter = MatrixMultiplicationAdapter(npy_dsm, block_size=4)
    zarr_adapter = ZarrMatrixMultiplicationAdapter(zarr_dsm, block_size=4)
    npy_work = await npy_adapter.prepare_from_memmaps(a_npy, b_npy)
    zarr_work = await zarr_adapter.prepare_from_zarr(a_zarr, b_zarr)

    def blocks(work, dsm):
        return {
            (meta["matrix"], meta["row"], meta["col"]):
                np.frombuffer(dsm._store[oid], dtype=np.dtype(meta["dtype"])).reshape(meta["shape"])
            for oid, meta in work.layout.items()
        }

    npy_blocks, zarr_blocks = blocks(npy_work, npy_dsm), blocks(zarr_work, zarr_dsm)
    assert npy_blocks.keys() == zarr_blocks.keys()
    for key in npy_blocks:
        np.testing.assert_array_equal(npy_blocks[key], zarr_blocks[key])
