import asyncio
import os

from network.tcp.dsmapi_stub import RemoteDSMAPI


async def main():
    api = RemoteDSMAPI(
        os.environ["DSM_COORDINATOR_HOST"],
        8443,
        "diagnostic-client",
        os.environ["DSM_CLIENT_ENROLLMENT_SECRET"],
        server_hostname="coordinator",
    )

    await api.connect()

    try:
        nodes = await api.get_cluster_stats()

        print("Registered nodes:", len(nodes))

        for node in nodes:
            print("\n--------------------")
            print(node)

    finally:
        await api.close()


asyncio.run(main())