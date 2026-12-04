"""Deadline helpers for blocking I/O."""
import io
import threading
import time

STOP_POLL_SECONDS = 0.25


def remaining(deadline, clock=time.monotonic):
    seconds = deadline - clock()
    if seconds <= 0:
        raise TimeoutError("deadline expired")
    return seconds


class DeadlineReader(io.RawIOBase):
    """Apply the deadline on every socket read, including buffered readline."""

    def __init__(self, sock, deadline, clock=time.monotonic):
        super().__init__()
        self.sock, self.deadline, self.clock = sock, deadline, clock
        self.raw = sock.makefile("rb", buffering=0)

    def readable(self):
        return True

    def readinto(self, buffer):
        self.sock.settimeout(remaining(self.deadline, self.clock))
        count = self.raw.readinto(buffer)
        remaining(self.deadline, self.clock)
        return count

    def close(self):
        try:
            self.raw.close()
        finally:
            super().close()


def run_with_timeout(function, timeout, slots, name, *, stop=None, poll=STOP_POLL_SECONDS):
    """Bound uncancellable blocking work without keeping the process alive.

    ``stop`` is checked every ``poll`` seconds; when it returns true the wait ends
    with ``InterruptedError`` (the caller stops the work itself)."""
    if timeout <= 0 or not slots.acquire(blocking=False):
        raise TimeoutError("no time or worker available")
    result = {}

    def run():
        try:
            result["value"] = function()
        except BaseException as exc:
            result["error"] = exc
        finally:
            slots.release()

    worker = threading.Thread(target=run, name=name, daemon=True)
    try:
        worker.start()
    except BaseException:
        slots.release()
        raise
    deadline = time.monotonic() + timeout
    while True:
        left = deadline - time.monotonic()
        worker.join(max(0.0, min(left, poll)) if stop is not None else max(0.0, left))
        if not worker.is_alive():
            break
        if stop is not None and stop():
            raise InterruptedError("stopped")
        if time.monotonic() >= deadline:
            raise TimeoutError("deadline expired")
    if "error" in result:
        raise result["error"]
    return result["value"]
