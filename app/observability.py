"""Content-free operation timings, correlated within one request or durable job."""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps

logger = logging.getLogger("app.timing")


@dataclass(frozen=True)
class Trace:
    id: str
    started: float


_trace: ContextVar[Trace | None] = ContextVar("operation_trace", default=None)
_FIELDS = {"attempt", "reason", "validation_codes", "mode", "model", "operation",
           "status_code", "route", "queue_wait_ms", "count"}


def configure_timing_logging(level: str) -> None:
    logger.setLevel(level.upper())
    if not logger.hasHandlers():
        # Configure a sink without turning on verbose third-party HTTP logging.
        logging.basicConfig()


@contextmanager
def timed_stage(stage: str, *, new_trace: bool = False, start_trace: bool = True, **fields):
    """Only pass static labels/codes and numeric metadata; never caller content."""
    trace = _trace.get()
    if trace is None and not start_trace and not new_trace:
        yield {}
        return
    started = time.monotonic()
    token = None
    if new_trace or trace is None:
        trace = Trace(uuid.uuid4().hex, started)
        token = _trace.set(trace)
    outcome = "success"
    try:
        yield fields
        outcome = fields.pop("outcome", outcome)
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    except BaseException:
        outcome = fields.pop("outcome", "error")
        raise
    finally:
        try:
            event = {"trace_id": trace.id, "stage": stage,
                     "start_ms": round((started - trace.started) * 1000),
                     "elapsed_ms": round((time.monotonic() - started) * 1000),
                     "outcome": outcome}
            event.update({key: value for key, value in fields.items() if key in _FIELDS})
            logger.info("Timing %s", json.dumps(event, separators=(",", ":")))
        finally:
            if token is not None:
                _trace.reset(token)


def timed(stage: str, *, require_trace: bool = False, new_trace: bool = False):
    """Time a sync or async domain operation without recording its arguments."""
    def decorate(function):
        if inspect.iscoroutinefunction(function):
            @wraps(function)
            async def async_wrapper(*args, **kwargs):
                with timed_stage(stage, start_trace=not require_trace, new_trace=new_trace):
                    return await function(*args, **kwargs)
            return async_wrapper

        @wraps(function)
        def wrapper(*args, **kwargs):
            with timed_stage(stage, start_trace=not require_trace, new_trace=new_trace):
                return function(*args, **kwargs)
        return wrapper
    return decorate
