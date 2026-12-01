"""Select the service event loop at startup."""

import asyncio
import os
import sys


def run(main):
    loop = os.environ.get("DSM_EVENT_LOOP", "asyncio")
    if loop == "asyncio":
        asyncio.run(main())
        return
    if loop != "uvloop":
        raise ValueError("DSM_EVENT_LOOP must be asyncio or uvloop")
    if sys.platform == "win32":
        raise RuntimeError("DSM_EVENT_LOOP=uvloop is unavailable on Windows")
    try:
        import uvloop
    except ImportError as exc:
        raise RuntimeError("DSM_EVENT_LOOP=uvloop requires the optional uvloop package") from exc
    uvloop.run(main())
