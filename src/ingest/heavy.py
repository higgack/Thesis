"""Pure-Python CPU work (web page text, PDF tables) in a child process.

trafilatura and PyMuPDF's find_tables() hold the GIL for as long as they
run. Inside the bot that starved the event loop: on 2026-12-31 a burst of
~35 links froze it 10-13s several times and the CPU watchdog restarted it
twice (09:21, 12:54 KST). Six of the seven complete stall dumps of that day
name one of the two. A child has its own GIL and a lower priority, so the
bot keeps answering while a page or a PDF is being read.

run(kind, name, *args) calls loaders.<name> in a child of that kind and
returns its (JSON) result. `python -m src.ingest.heavy` is the child: it
reads length-prefixed JSON on stdin and answers on stdout. Not
multiprocessing: its spawn would import src.bot again in the child.

* Child cannot start        → the call runs in this process, as before.
* The function raised       → JobError here, as if it had raised.
* Child died or ran too long → Died. NOT re-run here: a file that crashes
  PyMuPDF would take the bot down with it (2026-10-22: 14 restarts).
"""
from __future__ import annotations

import json
import logging
import os
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

# Children per kind. "pdf" keeps the old PDF_EXTRACT_CONCURRENCY meaning; the
# second one only starts while the first is busy.
_SIZE = {"html": 1,
         "pdf": max(1, int(os.getenv("PDF_EXTRACT_CONCURRENCY", "2")))}
_TIMEOUT = {"html": 120, "pdf": 1200}   # an ingest gives up at 1500s
_MAX_JOBS = {"html": 300, "pdf": 20}    # then a fresh child: returns its RAM
_IDLE_SEC = 600                         # an unused child leaves by itself
_START_SEC = 120
_NICE = 10

# What a child may be asked to run.
_JOBS = {"_parse_html", "_extract_content_links", "_extract_dom_body",
         "_parse_preview_meta", "_pdf_pages", "_pypdf_text", "_pdf_signals"}


class JobError(RuntimeError):
    """The function itself raised."""


class Died(RuntimeError):
    """The child crashed or was stopped for taking too long."""


class _NoStart(RuntimeError):
    pass


def _send(f, obj) -> None:
    b = json.dumps(obj).encode("ascii")
    f.write(struct.pack(">I", len(b)))
    f.write(b)
    f.flush()


def _recv(f):
    """The next message, or None when the other side is gone."""
    head = f.read(4)
    if len(head) < 4:
        return None
    n = struct.unpack(">I", head)[0]
    b = f.read(n)
    return json.loads(b) if len(b) == n else None


class _Child:
    def __init__(self) -> None:
        self.p: subprocess.Popen | None = None
        self.jobs = 0

    def _start(self) -> None:
        self.stop()
        try:
            self.p = subprocess.Popen(
                [sys.executable, "-m", "src.ingest.heavy"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                cwd=str(Path(__file__).resolve().parents[2]))
        except OSError as e:
            raise _NoStart(str(e)) from e
        self.jobs = 0
        if self._answer(_START_SEC) != {"ready": 1}:
            self.stop()
            raise _NoStart("no answer from the child")

    def _answer(self, limit: float):
        """One message; the child is killed when it takes longer."""
        t = threading.Timer(limit, self.p.kill)
        t.daemon = True
        t.start()
        try:
            return _recv(self.p.stdout)
        except (OSError, ValueError):
            return None
        finally:
            t.cancel()

    def stop(self) -> None:
        p, self.p = self.p, None
        if p is None:
            return
        for f in (p.stdin, p.stdout):
            try:
                f.close()
            except OSError:
                pass
        p.kill()
        p.wait()

    def call(self, name: str, args: tuple, kind: str):
        for attempt in (1, 2):
            fresh = (self.p is None or self.p.poll() is not None
                     or self.jobs >= _MAX_JOBS[kind])
            if fresh:
                self._start()
            self.jobs += 1
            t0 = time.monotonic()
            try:
                _send(self.p.stdin, [name, args])
                got = self._answer(_TIMEOUT[kind])
            except OSError:            # broken pipe
                got = None
            if got is not None:
                if "err" in got:
                    raise JobError(got["err"])
                return got["ok"]
            took = time.monotonic() - t0
            try:
                rc = self.p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                rc = None
            self.stop()
            # It left for being idle just as we wrote to it: ask a new one.
            if rc == 0 and not fresh and attempt == 1:
                continue
            raise Died(f"{name}: child gone after {took:.0f}s (exit {rc})")


class _Pool:
    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.slots = threading.BoundedSemaphore(_SIZE[kind])
        self.lock = threading.Lock()
        self.free = [_Child() for _ in range(_SIZE[kind])]

    def call(self, name: str, args: tuple):
        with self.slots:
            with self.lock:
                child = self.free.pop()      # the one used last: still warm
            try:
                return child.call(name, args, self.kind)
            finally:
                with self.lock:
                    self.free.append(child)


_POOLS = {k: _Pool(k) for k in _SIZE}


def run(kind: str, name: str, *args):
    """loaders.<name>(*args) in a child. Blocks: call it from a thread."""
    try:
        return _POOLS[kind].call(name, args)
    except _NoStart as e:
        log.warning("heavy: %s child did not start (%s), running %s here",
                    kind, e, name)
        from . import loaders
        return getattr(loaders, name)(*args)


def _serve() -> None:
    import select
    # Libraries print to stdout; keep the pipe for the answers alone.
    out = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    try:
        os.nice(_NICE)
    except OSError:
        pass
    from . import loaders
    _send(out, {"ready": 1})
    inp = sys.stdin.buffer
    while select.select([inp], [], [], _IDLE_SEC)[0]:
        msg = _recv(inp)
        if msg is None:
            return
        name, args = msg
        try:
            if name not in _JOBS:
                raise ValueError(f"unknown job {name}")
            ans = {"ok": getattr(loaders, name)(*args)}
        except Exception as e:
            ans = {"err": f"{type(e).__name__}: {e}"[:500]}
        _send(out, ans)


if __name__ == "__main__":
    try:
        _serve()
    except (BrokenPipeError, KeyboardInterrupt):
        pass
