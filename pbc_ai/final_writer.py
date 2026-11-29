"""Serialize Final writes across runner processes and worktrees on the designated host."""
from contextlib import contextmanager
import fcntl
import os
from functools import wraps
from pathlib import Path
from threading import local

_LOCK_PATH = Path.home() / ".audit-clue-final.lock"
_owner = local()


@contextmanager
def final_writer():
    """Acquire one per-user kernel lock, allowing nested client calls on this thread."""
    if getattr(_owner, "pid", None) == os.getpid():
        yield
        return
    with _LOCK_PATH.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("Another Final writer is active on this host") from exc
        _owner.pid = os.getpid()
        try:
            yield
        finally:
            _owner.pid = None


def serialized_final(function):
    """Hold the Final lock from baseline or state read through receipt persistence."""
    @wraps(function)
    def wrapped(*args, **kwargs):
        owner = args[0] if args else kwargs["cfg"]
        if owner.dataset == "final" and not kwargs.get("dry_run"):
            with final_writer():
                return function(*args, **kwargs)
        return function(*args, **kwargs)
    return wrapped


def team_units(client):
    """Reject absent or malformed usage instead of assuming an unused budget."""
    usage = client.get_usage()
    units = usage.get("metered_units")
    if type(units) is not int or units < 0:
        raise ValueError("Missing or invalid team metered_units")
    return units
