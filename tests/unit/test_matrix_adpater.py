import asyncio
import sys
import types

import numpy as np
import pytest

from application.matrix_multiplication.matrix_adapter import MatrixMultiplicationAdapter
from common.types.errors import DSMTimeoutError, InvalidRequestError
from application.matrix_multiplication.compute_handlers import register_matrix_handlers
from compute import ComputeAPI, ComputeWorker, HandlerRegistry, TaskStatus
from tests.mocks.mock_dsm_api import MockDSMAPI


@pytest.mark.asyncio
async def test_memmap_matrix_inputs_and_file_backed_output(tmp_path):
    adapter = MatrixMultiplicationAdapter(MockDSMAPI(), block_size=4)
    a_path, b_path, c_path = (tmp_path / "a.npy", tmp_path / "b.npy", tmp_path / "c.npy")
    a_map = adapter.generate_memmap_matrix(a_path, (9, 7), seed=11, rows_per_chunk=3)
    b_map = adapter.generate_memmap_matrix(b_path, (7, 11), seed=12, rows_per_chunk=2)
    expected = np.asarray(a_map) @ np.asarray(b_map)
    del a_map, b_map

    result = await adapter.run_memmaps(a_path, b_path, c_path)

    assert isinstance(result, np.memmap)
    assert result.shape == (9, 11)
    np.testing.assert_allclose(result, expected, rtol=1e-5, atol=1e-5)
    assert np.load(c_path, mmap_mode="r").shape == (9, 11)


def rand(m, n, dtype=np.float64, seed=0):
    return np.random.default_rng(seed).standard_normal((m, n)).astype(dtype)


def test_decode_returns_read_only_zero_copy_view():
    data = np.arange(6, dtype=np.float32).tobytes()
    block = MatrixMultiplicationAdapter._decode(
        data, {"dtype": "float32", "shape": (2, 3)}
    )
    assert not block.flags.writeable
    np.testing.assert_array_equal(block, np.arange(6, dtype=np.float32).reshape(2, 3))


@pytest.mark.asyncio
async def test_default_upload_keeps_wave_barrier():
    dsm = WaveGateDSM()
    adapter = MatrixMultiplicationAdapter(dsm, block_size=2, io_concurrency=2)
    prepare = asyncio.create_task(adapter.prepare((rand(4, 4), rand(4, 4))))
    await asyncio.wait_for(dsm.second_finished.wait(), timeout=2)
    assert not dsm.third_started.is_set()
    dsm.first_release.set()
    workload = await prepare
    assert dsm.peak_active == 2
    assert workload.object_ids == dsm.allocated
    await adapter.cleanup(workload)


@pytest.mark.asyncio
async def test_opt_in_rolling_upload_releases_wave_barrier_with_bounded_writes():
    dsm = WaveGateDSM()
    adapter = MatrixMultiplicationAdapter(
        dsm, block_size=2, io_concurrency=2, rolling_upload=True
    )
    prepare = asyncio.create_task(adapter.prepare((rand(4, 4), rand(4, 4))))
    await asyncio.wait_for(dsm.second_finished.wait(), timeout=2)
    await asyncio.wait_for(dsm.third_started.wait(), timeout=2)
    assert not dsm.first_release.is_set()
    assert dsm.peak_active <= 2
    dsm.first_release.set()
    workload = await prepare
    assert workload.object_ids == dsm.allocated
    assert [(workload.layout[oid]["matrix"], workload.layout[oid]["row"],
             workload.layout[oid]["col"]) for oid in workload.object_ids] == [
        (name, row, col) for name in ("A", "B")
        for row in range(2) for col in range(2)
    ]
    await adapter.cleanup(workload)


@pytest.mark.asyncio
async def test_rolling_upload_drains_failed_write_before_cleanup():
    dsm = WaveGateDSM(fail_at=1)
    adapter = MatrixMultiplicationAdapter(
        dsm, block_size=2, io_concurrency=2, rolling_upload=True
    )
    prepare = asyncio.create_task(adapter.prepare((rand(4, 4), rand(4, 4))))
    await asyncio.wait_for(dsm.failed.wait(), timeout=2)
    assert not prepare.done()
    assert dsm.live_ids == set(dsm.allocated)
    dsm.first_release.set()
    with pytest.raises(DSMTimeoutError):
        await prepare
    assert dsm.live_ids == set()


@pytest.mark.asyncio
async def test_rolling_upload_drains_cancelled_writes_before_cleanup():
    dsm = WaveGateDSM()
    adapter = MatrixMultiplicationAdapter(
        dsm, block_size=2, io_concurrency=2, rolling_upload=True
    )
    prepare = asyncio.create_task(adapter.prepare((rand(4, 4), rand(4, 4))))
    await asyncio.wait_for(dsm.second_finished.wait(), timeout=2)
    prepare.cancel()
    await asyncio.sleep(0)
    assert not prepare.done()
    dsm.first_release.set()
    with pytest.raises(asyncio.CancelledError):
        await prepare
    assert dsm.live_ids == set()


class FailAfterWrites(MockDSMAPI):
    def __init__(self, ok_writes: int):
        super().__init__()
        self.left = ok_writes

    async def write(self, object_id, data):
        if self.left == 0:
            raise DSMTimeoutError("injected")
        self.left -= 1
        await super().write(object_id, data)


async def test_pipelined_upload_overlaps_worker_compute_with_rectangular_edges():
    dsm = MockDSMAPI()
    registry = HandlerRegistry()
    register_matrix_handlers(registry)
    worker = ComputeWorker("worker-1", registry, lambda _auth, _task: dsm, max_workers=2)
    api = ComputeAPI([worker], security_context=object(), max_pending=3)
    compute_started = asyncio.Event()
    upload_finished = asyncio.Event()

    class ObservedAdapter(MatrixMultiplicationAdapter):
        async def _store_blocks(self, matrix, name, workload, dtype=None):
            time = await super()._store_blocks(matrix, name, workload, dtype)
            if name == "A" and compute_started.is_set():
                upload_finished.set()
            return time

        async def execute(self, workload):
            if not compute_started.is_set():
                compute_started.set()
                await asyncio.wait_for(upload_finished.wait(), timeout=5)
            return await super().execute(workload)

    left, right = rand(13, 17, seed=19), rand(17, 11, seed=20)
    try:
        result = await ObservedAdapter(dsm, 5, compute_api=api).run_pipelined((left, right))
        np.testing.assert_allclose(result, left @ right, rtol=1e-10, atol=1e-10)
        assert dsm.live_ids == set()
    finally:
        worker.close()


async def test_pipelined_failed_prefetch_is_reclaimed():
    dsm = FailAfterWrites(ok_writes=7)

    class FailedAdapter(MatrixMultiplicationAdapter):
        async def execute(self, workload):
            await asyncio.sleep(0)
            raise DSMTimeoutError("worker failed")

    adapter = FailedAdapter(dsm, 2, compute_api=object())
    with pytest.raises(DSMTimeoutError, match="worker failed"):
        await adapter.run_pipelined((rand(6, 4), rand(4, 4)))
    assert not dsm.live_ids


class ReadTrackingDSM(MockDSMAPI):
    def __init__(self):
        super().__init__()
        self.reads = []

    async def read(self, object_id):
        self.reads.append(object_id)
        return await super().read(object_id)


class SlowWriteDSM(MockDSMAPI):
    def __init__(self):
        super().__init__()
        self.active_writes = self.max_active_writes = 0

    async def write(self, object_id, data):
        self.active_writes += 1
        self.max_active_writes = max(self.max_active_writes, self.active_writes)
        try:
            await asyncio.sleep(0.002)
            await super().write(object_id, data)
        finally:
            self.active_writes -= 1


async def test_upload_pipeline_is_continuously_bounded():
    dsm = SlowWriteDSM()
    adapter = MatrixMultiplicationAdapter(dsm, block_size=2, io_concurrency=3)
    workload = await adapter.prepare((np.ones((10, 10)), np.ones((10, 10))))
    assert 1 < dsm.max_active_writes <= 3
    await adapter.cleanup(workload)


async def test_zarr_inputs_are_read_by_tiles_and_multiply(tmp_path, monkeypatch):
    class Array:
        def __init__(self, value):
            self.value = value
            self.shape, self.dtype = value.shape, value.dtype
            self.slices = []

        def __getitem__(self, key):
            self.slices.append(key)
            return self.value[key]

    a, b = Array(rand(7, 5, seed=51)), Array(rand(5, 9, seed=52))
    monkeypatch.setitem(sys.modules, "zarr", types.SimpleNamespace(
        open=lambda path, mode: {"a": a, "b": b}[str(path)]
    ))
    adapter = MatrixMultiplicationAdapter(MockDSMAPI(), block_size=3, io_concurrency=2)
    inputs = await adapter.prepare_from_zarr("a", "b")
    outputs = await adapter.execute(inputs)
    np.testing.assert_allclose(await adapter.collect_result(outputs), a.value @ b.value)
    assert len(a.slices) == 6 and len(b.slices) == 6
    await adapter.cleanup(inputs, outputs)
class WaveGateDSM(MockDSMAPI):
    def __init__(self, fail_at=None):
        super().__init__()
        self.allocated = []
        self.active = self.peak_active = 0
        self.first_release = asyncio.Event()
        self.second_finished = asyncio.Event()
        self.third_started = asyncio.Event()
        self.failed = asyncio.Event()
        self.fail_at = fail_at

    async def alloc(self, size):
        oid = await super().alloc(size)
        self.allocated.append(oid)
        return oid

    async def write(self, object_id, data):
        ordinal = self.allocated.index(object_id)
        self.active += 1
        self.peak_active = max(self.peak_active, self.active)
        try:
            if ordinal == 0:
                await self.first_release.wait()
            if ordinal == 1:
                self.second_finished.set()
            if ordinal == 2:
                self.third_started.set()
            if ordinal == self.fail_at:
                self.failed.set()
                raise DSMTimeoutError("injected")
            await super().write(object_id, data)
        finally:
            self.active -= 1


@pytest.mark.parametrize(
    "m,k,n,bs",
    [
        (64, 64, 64, 16),        # divisible
        (100, 70, 130, 32),      # nothing divisible
        (5, 5, 5, 512),          # one block
        (1, 9, 1, 4),            # row vector @ column vector
        (33, 17, 41, 8),
    ],
)
async def test_matches_numpy(dsm, m, k, n, bs):
    a, b = rand(m, k, seed=1), rand(k, n, seed=2)
    result = await MatrixMultiplicationAdapter(dsm, block_size=bs).run((a, b))
    assert result.shape == (m, n)
    np.testing.assert_allclose(result, a @ b, rtol=1e-10, atol=1e-10)


async def test_2x2_block_formula(dsm):
    """Spec section 8: C11 = A11B11 + A12B21."""
    a, b = rand(4, 4, seed=3), rand(4, 4, seed=4)
    c = await MatrixMultiplicationAdapter(dsm, block_size=2).run((a, b))
    expected_c11 = a[:2, :2] @ b[:2, :2] + a[:2, 2:] @ b[2:, :2]
    np.testing.assert_allclose(c[:2, :2], expected_c11, rtol=1e-12)


async def test_execute_reads_matrix_blocks_as_pairs():
    dsm = ReadTrackingDSM()
    a, b = rand(8, 16, seed=7), rand(16, 8, seed=8)
    adapter = MatrixMultiplicationAdapter(dsm, block_size=8)
    workload = await adapter.prepare((a, b))
    a_ids = adapter._index(workload, "A")
    b_ids = adapter._index(workload, "B")
    dsm.reads.clear()

    await adapter.execute(workload)

    assert dsm.reads[:4] == [a_ids[(0, 0)], b_ids[(0, 0)], a_ids[(0, 1)], b_ids[(1, 0)]]


async def test_compute_api_multiplies_and_reduces_blocks_on_worker():
    dsm = MockDSMAPI()
    registry = HandlerRegistry()
    register_matrix_handlers(registry)
    worker = ComputeWorker("worker-1", registry, lambda _auth, _task: dsm, max_workers=2)
    api = ComputeAPI([worker], security_context=object(), max_pending=3)
    a, b = rand(13, 17, seed=31), rand(17, 11, seed=32)

    result = await MatrixMultiplicationAdapter(dsm, block_size=5, compute_api=api).run((a, b))

    np.testing.assert_allclose(result, a @ b, rtol=1e-10, atol=1e-10)
    assert api._results and all(r.node_id == "worker-1" and r.status is TaskStatus.COMPLETED
                                for r in api._results.values())
    assert dsm.live_ids == set()
    worker.close()


async def test_streamed_matrix_accumulates_multiple_products_and_frees_tiles(tmp_path):
    dsm = MockDSMAPI()
    registry = HandlerRegistry()
    register_matrix_handlers(registry)
    worker = ComputeWorker("worker-1", registry, lambda _auth, _task: dsm, max_workers=2)
    api = ComputeAPI([worker], security_context=object(), max_pending=2)
    adapter = MatrixMultiplicationAdapter(dsm, block_size=5, compute_api=api, task_concurrency=2)
    a, b = rand(13, 17, seed=31), rand(17, 11, seed=32)
    left, right, output = (tmp_path / name for name in ("a.npy", "b.npy", "c.npy"))
    np.save(left, a)
    np.save(right, b)

    try:
        await adapter.run_memmaps_streamed(left, right, output)
        np.testing.assert_allclose(np.load(output), a @ b, rtol=1e-10, atol=1e-10)
        assert dsm.live_ids == set()
    finally:
        worker.close()


async def test_identity(dsm):
    a = rand(37, 37, seed=5)
    result = await MatrixMultiplicationAdapter(dsm, block_size=10).run((a, np.eye(37)))
    np.testing.assert_allclose(result, a, atol=1e-12)


async def test_object_count(dsm):
    adapter = MatrixMultiplicationAdapter(dsm, block_size=32)
    workload = await adapter.prepare((rand(100, 70), rand(70, 130)))
    # A: ceil(100/32) * ceil(70/32) = 4*3 ; B: 3 * ceil(130/32)=5  -> 12 + 15
    assert len(workload.object_ids) == 27
    await adapter.cleanup(workload)


async def test_float32_preserved(dsm):
    a, b = rand(20, 20, np.float32), rand(20, 20, np.float32, seed=9)
    result = await MatrixMultiplicationAdapter(dsm, block_size=8).run((a, b))
    assert result.dtype == np.float32
    np.testing.assert_allclose(result, a @ b, rtol=1e-4, atol=1e-4)


async def test_integers_promoted_to_float64(dsm):
    a = np.arange(12).reshape(3, 4)
    b = np.arange(8).reshape(4, 2)
    result = await MatrixMultiplicationAdapter(dsm, block_size=2).run((a, b))
    assert result.dtype == np.float64
    np.testing.assert_allclose(result, a @ b)


@pytest.mark.parametrize(
    "bad",
    [
        (np.zeros((3, 4)), np.zeros((5, 2))),   # inner mismatch
        (np.zeros(4), np.zeros((4, 2))),        # not 2-D
        (np.zeros((0, 4)), np.zeros((4, 2))),   # empty
        "not a pair",
    ],
)
async def test_bad_input_rejected(dsm, bad):
    with pytest.raises(InvalidRequestError):
        await MatrixMultiplicationAdapter(dsm, block_size=4).prepare(bad)


def test_bad_block_size(dsm):
    with pytest.raises(ValueError):
        MatrixMultiplicationAdapter(dsm, block_size=0)


async def test_run_frees_everything(dsm):
    await MatrixMultiplicationAdapter(dsm, block_size=16).run((rand(40, 40), rand(40, 40)))
    assert dsm.live_ids == set()


async def test_prepare_failure_frees_partial_allocations():
    dsm = FailAfterWrites(ok_writes=3)
    with pytest.raises(DSMTimeoutError):
        await MatrixMultiplicationAdapter(dsm, block_size=8).prepare((rand(40, 40), rand(40, 40)))
    assert dsm.live_ids == set()


async def test_execute_failure_frees_partial_outputs():
    a, b = rand(16, 16), rand(16, 16)
    inputs = 4 + 4                                        # 2x2 blocks each at block_size 8
    dsm = FailAfterWrites(ok_writes=inputs + 1)
    adapter = MatrixMultiplicationAdapter(dsm, block_size=8)
    workload = await adapter.prepare((a, b))
    with pytest.raises(DSMTimeoutError):
        await adapter.execute(workload)
    assert dsm.live_ids == set(workload.object_ids)
    await adapter.cleanup(workload)
    assert dsm.live_ids == set()


async def test_timings_and_estimate(dsm):
    a, b = rand(30, 20), rand(20, 10)
    adapter = MatrixMultiplicationAdapter(dsm, block_size=8)
    await adapter.run((a, b))
    assert set(adapter.timings) == {"chunking", "processing", "aggregation"}
    assert adapter.estimate_memory((a, b)) == (30 * 20 + 20 * 10 + 30 * 10) * 8
    assert adapter.estimate_memory("junk") is None
