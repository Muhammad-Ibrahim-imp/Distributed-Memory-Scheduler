import asyncio
from unittest.mock import AsyncMock

from common.protocol import dsm_pb2
from compute.task import TaskStatus
from network.tcp.coordinator import CoordinatorServer


async def test_completion_wait_returns_terminal_status_without_polling():
    server = CoordinatorServer.__new__(CoordinatorServer)
    future = asyncio.get_running_loop().create_future()
    entry = {"owner": "owner", "future": future, "status": TaskStatus.RUNNING,
             "result": None, "node_id": "node"}
    server._compute_tasks = {"task": entry}
    server._send_compute_response = AsyncMock()
    server._send_error = AsyncMock()
    request = dsm_pb2.Envelope(identity="owner")
    request.compute_status.request_id = "request"
    request.compute_status.task_id = "task"
    request.compute_status.wait_ms = 5000

    waiter = asyncio.create_task(server._compute_status(request, None))
    await asyncio.sleep(0)
    assert not waiter.done()
    request.identity = "another-owner"
    await server._compute_status(request, None)
    server._send_error.assert_awaited_once()
    request.identity = "owner"

    entry["status"] = TaskStatus.COMPLETED
    future.set_result(None)
    await waiter
    server._send_compute_response.assert_awaited_once_with(
        None, "request", "task", TaskStatus.COMPLETED, None, "node"
    )


async def test_completion_wait_timeout_leaves_compute_running():
    server = CoordinatorServer.__new__(CoordinatorServer)
    future = asyncio.get_running_loop().create_future()
    server._compute_tasks = {"task": {"owner": "owner", "future": future,
                                     "status": TaskStatus.RUNNING, "result": None,
                                     "node_id": "node"}}
    server._send_compute_response = AsyncMock()
    request = dsm_pb2.Envelope(identity="owner")
    request.compute_status.request_id = "request"
    request.compute_status.task_id = "task"
    request.compute_status.wait_ms = 1
    await server._compute_status(request, None)
    assert not future.done()
    server._send_compute_response.assert_awaited_once_with(
        None, "request", "task", TaskStatus.RUNNING, None, "node"
    )
    future.cancel()
