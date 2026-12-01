
import asyncio
import os
import cv2
import numpy as np

from compute import NetworkComputeAPI
from network.tcp.dsmapi_stub import RemoteDSMAPI
from application.image_processing.image_adapter import (
    ImageProcessingAdapter,
    apply_operation,
)


async def main():

    dsm = RemoteDSMAPI(
        os.environ["DSM_COORDINATOR_HOST"],
        int(os.environ["DSM_COORDINATOR_PORT"]),
        "image-demo",
        os.environ["DSM_CLIENT_ENROLLMENT_SECRET"],
        server_hostname="coordinator",
    )

    await dsm.connect()

    try:
        image = cv2.imread("input.jpg")

        if image is None:
            raise RuntimeError("Cannot load input.jpg")

        # Keep the initial demonstration small.
        image = cv2.resize(image, (256, 256))

        cv2.imwrite("results/original.png", image)

        for operation in ["invert", "grayscale", "blur"]:

            compute = NetworkComputeAPI(
                dsm,
                max_pending=1,
                poll_interval=0.5,
                direct_local_reads=True,
            )

            adapter = ImageProcessingAdapter(
                dsm,
                operation=operation,
                tile_height=128,
                tile_width=128,
                halo=2 if operation == "blur" else 0,
                compute_api=compute,
            )

            result = await adapter.run(image)

            expected = apply_operation(
                image, operation
            )

            np.testing.assert_array_equal(
                result, expected
            )

            output = f"results/{operation}.png"

            adapter.save(output, result)

            print(f"\nOperation: {operation}")
            print("Correctness: PASSED")
            print("Output:", output)

            workers = set()

            for task in compute._results.values():
                workers.add(task.node_id)

                print(
                    "Task:", task.task_id,
                    "Node:", task.node_id,
                    "Metrics:", task.metrics,
                )

            print("Workers used:", workers)

    finally:
        await dsm.close()


asyncio.run(main())
