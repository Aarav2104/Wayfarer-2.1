"""Runs the planner in a separate process. OR-Tools holds Python's global lock while it solves,
so a thread is not enough to keep the server answering other visitors."""
import asyncio, multiprocessing, os
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from . import planner

_pool = None


def _get():
    global _pool
    if _pool is None:
        _pool = ProcessPoolExecutor(int(os.getenv('WAYFARER_SOLVERS', '1')), mp_context=multiprocessing.get_context('spawn'))
    return _pool


def start():
    """Load OR-Tools in the worker ahead of the first request."""
    _get().submit(planner.last_start, 0)


def stop():
    global _pool
    if _pool is not None:
        _pool.shutdown(wait=False, cancel_futures=True)
        _pool = None


async def plan(*args):
    global _pool
    for attempt in (1, 2):
        pool = _get()
        try:
            return await asyncio.get_running_loop().run_in_executor(pool, planner.plan, *args)
        except BrokenProcessPool:  # e.g. the worker ran out of memory: start a new one and retry once
            if _pool is pool:
                _pool = None
            if attempt == 2:
                raise
