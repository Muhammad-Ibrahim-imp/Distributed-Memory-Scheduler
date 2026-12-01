"""Optional Zarr input support for matrix file-backed benchmarks."""
from __future__ import annotations

import os
from time import perf_counter

import numpy as np

from application.matrix_multiplication.matrix_adapter import MatrixMultiplicationAdapter
from common.interfaces.application_adapter import PreparedWorkload
from common.types.errors import InvalidRequestError


class ZarrMatrixMultiplicationAdapter(MatrixMultiplicationAdapter):
    async def prepare_from_zarr(
        self, a_path: str | os.PathLike, b_path: str | os.PathLike
    ) -> PreparedWorkload:
        """Upload bounded tiles from two Zarr arrays without loading them whole."""
        try:
            import zarr
        except ImportError as exc:
            raise InvalidRequestError("zarr is required for Zarr matrix inputs") from exc
        try:
            a = zarr.open_array(str(a_path), mode="r")
            b = zarr.open_array(str(b_path), mode="r")
        except Exception as exc:
            raise InvalidRequestError(f"cannot open Zarr matrix input: {exc}") from exc
        if (a.ndim != 2 or b.ndim != 2 or 0 in a.shape or 0 in b.shape
                or a.shape[1] != b.shape[0]
                or not np.issubdtype(a.dtype, np.number)
                or not np.issubdtype(b.dtype, np.number)):
            raise InvalidRequestError(f"invalid Zarr matrix shapes/dtypes: {a.shape}/{a.dtype}, {b.shape}/{b.dtype}")
        dtype = np.result_type(a.dtype, b.dtype)
        if not np.issubdtype(dtype, np.floating):
            dtype = np.dtype(np.float64)
        workload = PreparedWorkload(object_ids=[])
        started = perf_counter()
        try:
            await self._store_blocks(a, "A", workload, dtype)
            await self._store_blocks(b, "B", workload, dtype)
        except BaseException:
            await self.cleanup(workload)
            raise
        self.timings["chunking"] = perf_counter() - started
        return workload
