"""Optional event-loop selection for the coordinator and node entry points."""

import asyncio
import os
import sys


def run(main):
    choice = os.environ.get("DSM_EVENT_LOOP", "asyncio").strip().lower()
    if choice == "asyncio":
        asyncio.run(main())
        return
    if choice != "uvloop":
        raise ValueError("DSM_EVENT_LOOP must be 'asyncio' or 'uvloop'")
    if sys.platform == "win32":
        raise RuntimeError("uvloop is not supported on Windows; use DSM_EVENT_LOOP=asyncio")
    try:
        import uvloop
    except ImportError as exc:
        raise RuntimeError("DSM_EVENT_LOOP=uvloop requires uvloop to be installed") from exc
    uvloop.run(main())
