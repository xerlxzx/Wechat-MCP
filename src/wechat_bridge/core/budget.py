"""Per-call wall-time budget shared by every source read of one tool call.

A tool call opens a budget; the source reader bounds each statement by the earlier of its own deadline
and the call deadline, and raises call_timeout when the call deadline is the one that fires. Loops that
run in Python between statements ask soft_expired() to stop early and return a partial page.
Outside a budget nothing is bounded here, so CLI commands keep their per-statement deadline only.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import time

from .errors import BridgeError

CALL_SECONDS = 10.0
# A scan stops at this many seconds before the call deadline, leaving time to decode and return a page.
SOFT_MARGIN = 2.5
_deadline: ContextVar = ContextVar("wechat_bridge_call_deadline", default=None)


def now() -> float:
    """Monotonic seconds; the one clock the budget and the reader use."""
    return time.monotonic()


@contextmanager
def call_budget(seconds: float = CALL_SECONDS):
    """Bound the enclosed work to `seconds` of wall time; an enclosing budget that ends sooner still wins."""
    deadline = now() + seconds
    outer = _deadline.get()
    token = _deadline.set(deadline if outer is None else min(outer, deadline))
    try:
        yield
    finally:
        _deadline.reset(token)


def deadline() -> float | None:
    """The current call deadline, or None outside a budget."""
    return _deadline.get()


def remaining() -> float:
    """Seconds left in the current call; infinite outside a budget."""
    value = _deadline.get()
    return float("inf") if value is None else value - now()


def soft_expired() -> bool:
    """True when a scan should stop now to leave SOFT_MARGIN seconds for the rest of the call."""
    return remaining() < SOFT_MARGIN


def check() -> None:
    """Raise call_timeout once the call deadline has passed."""
    if remaining() <= 0:
        raise BridgeError("call_timeout")


# A CLI command repeats a call that ended with index_building, in the same process, so the build it kept
# moves forward; a new process would start the build again. Both bounds end the loop, whichever comes first.
REPEAT_SECONDS = 60.0
REPEAT_ROUNDS = 30


def repeat_while_building(call, *, own_budget: bool = True, seconds: float | None = None, rounds: int | None = None):
    """Return call(), repeated while it raises index_building; raise the last error once a bound is reached.

    call must read through one repository that it keeps between rounds. With own_budget each round runs in
    a new call budget; without it, call opens its own budgets (ToolService does). Only index_building
    repeats: every other error, and the last index_building, goes to the caller.
    """
    rounds = REPEAT_ROUNDS if rounds is None else rounds
    end = now() + (REPEAT_SECONDS if seconds is None else seconds)
    for round_number in range(1, rounds + 1):
        try:
            if not own_budget:
                return call()
            with call_budget():
                return call()
        except BridgeError as error:
            if error.code != "index_building" or round_number == rounds or now() >= end:
                raise
