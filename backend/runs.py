"""Per-session run ownership and bounded processing for one server process.

Session isolation, not authentication. Each browser page sends a random session id (a UUID) with run and cancel
requests. Knowing a session id lets a client cancel or supersede that session's runs, so the id is treated as a bearer
identifier: it is never logged and never returned in responses. There are no accounts and no access control.

Per session and step (step1, step2) the server keeps the token of the current run. A new run in a session supersedes
only that session's previous run of the same step; a cancel only stops the run whose token it names, and only within
the requesting session. Step 2 may only build on Step 1 run ids issued to the same session.

Limits bound *concurrency*, not measured memory: at most HEAVY_RUNNING Step 1/Step 2 calculations at a time with at
most HEAVY_WAITING queued, and at most OVERLAY_RUNNING layer overlays at a time with at most OVERLAY_WAITING queued.
Beyond that, requests are refused with Busy. Per-request size limits (selection size, NAIP area) still apply.
For measured memory per calculation see README, Hosting.

Sessions idle for SESSION_TTL_S with no running or queued work are dropped. Sessions with running or queued work are
never dropped; if MAX_SESSIONS is reached and no idle session can be removed, new sessions are refused (Busy).
"""
from __future__ import annotations

import os
import re
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field

# Direct (non-HTTP) callers such as tests use this session. It is deliberately not a valid UUID, so the HTTP layer
# can never select it (validate_session rejects it): it is not an API bypass.
DIRECT = "direct-call"

_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_TOKEN = re.compile(r"^[0-9A-Za-z-]{8,64}$")

SESSION_TTL_S = float(os.environ.get("GI_PLACE_SESSION_TTL_S", "7200"))
MAX_SESSIONS = int(os.environ.get("GI_PLACE_MAX_SESSIONS", "500"))
HEAVY_RUNNING = int(os.environ.get("GI_PLACE_MAX_RUNS", "1"))
HEAVY_WAITING = int(os.environ.get("GI_PLACE_MAX_QUEUED", "4"))
OVERLAY_RUNNING = int(os.environ.get("GI_PLACE_MAX_OVERLAYS", "2"))
OVERLAY_WAITING = int(os.environ.get("GI_PLACE_MAX_OVERLAYS_QUEUED", "6"))
STEP1_IDS_KEPT = 8


class InvalidSession(Exception):
    """Missing or malformed session id or run token (HTTP 400)."""


class Busy(Exception):
    """Queue or session capacity reached (HTTP 503)."""


class Superseded(Exception):
    """A newer run of the same session and step, or that session's cancel request, replaced this run."""


def validate_session(value) -> str:
    if not isinstance(value, str) or not _UUID.match(value.strip().lower()):
        raise InvalidSession("A valid session id (X-GI-Session header) is required.")
    return value.strip().lower()


def validate_token(value) -> str:
    if not isinstance(value, str) or not _TOKEN.match(value):
        raise InvalidSession("A valid run token is required.")
    return value


@dataclass
class _Session:
    last_seen: float
    current: dict = field(default_factory=dict)          # step -> token of the current run (None after cancel)
    active: int = 0                                      # running or queued runs of this session
    step1_ids: deque = field(default_factory=lambda: deque(maxlen=STEP1_IDS_KEPT))


class SessionRuns:
    def __init__(self, ttl_s=SESSION_TTL_S, max_sessions=MAX_SESSIONS, clock=time.monotonic):
        self._lock = threading.Lock()
        self._sessions: dict[str, _Session] = {}
        self.ttl_s, self.max_sessions, self._clock = ttl_s, max_sessions, clock

    # -- housekeeping
    def _prune(self, now):
        idle = [k for k, s in self._sessions.items() if s.active == 0 and now - s.last_seen > self.ttl_s]
        for k in idle:
            del self._sessions[k]

    def _session(self, sid, create=True) -> _Session | None:
        now = self._clock()
        self._prune(now)
        s = self._sessions.get(sid)
        if s is None and create:
            if len(self._sessions) >= self.max_sessions:
                # Drop the longest-idle session without work; never one with running or queued work.
                idle = sorted((v.last_seen, k) for k, v in self._sessions.items() if v.active == 0)
                if not idle:
                    raise Busy("The server is serving its maximum number of sessions; try again shortly.")
                del self._sessions[idle[0][1]]
            s = self._sessions[sid] = _Session(last_seen=now)
        if s is not None:
            s.last_seen = now
        return s

    # -- runs
    def start(self, sid, step, token):
        """Register a new run; it becomes the session's current run of this step (superseding the previous one)."""
        with self._lock:
            s = self._session(sid)
            s.current[step] = token
            s.active += 1

    def finish(self, sid, step, token):
        with self._lock:
            s = self._sessions.get(sid)
            if s is not None:
                s.active = max(0, s.active - 1)
                s.last_seen = self._clock()

    def is_current(self, sid, step, token) -> bool:
        with self._lock:
            s = self._sessions.get(sid)
            return s is not None and s.current.get(step) == token

    def check(self, sid, step, token):
        if not self.is_current(sid, step, token):
            raise Superseded()

    def cancel(self, sid, step, token) -> bool:
        """Cancel the named run if it is this session's current run of this step. Returns whether it did."""
        with self._lock:
            s = self._session(sid, create=False)
            if s is None or s.current.get(step) != token:
                return False
            s.current[step] = None
            return True

    # -- Step 1 ownership
    def register_step1(self, sid, run_id):
        with self._lock:
            s = self._session(sid)
            if run_id not in s.step1_ids:
                s.step1_ids.append(run_id)

    def owns_step1(self, sid, run_id) -> bool:
        with self._lock:
            s = self._sessions.get(sid)
            return s is not None and run_id in s.step1_ids

    def stats(self) -> dict:
        with self._lock:
            return {"sessions": len(self._sessions), "active": sum(s.active for s in self._sessions.values())}


class Limiter:
    """At most `running` holders at a time and at most `waiting` queued; queued callers poll `check` (which may
    raise) so cancelled or superseded runs leave the queue promptly."""

    def __init__(self, running, waiting, poll_s=0.1):
        self.running, self.waiting, self.poll_s = running, waiting, poll_s
        self._cond = threading.Condition()
        self._active = 0
        self._queued = 0
        self.peak_active = 0  # for tests and diagnostics

    def acquire(self, check=None):
        with self._cond:
            if self._active < self.running and self._queued == 0:
                self._active += 1
                self.peak_active = max(self.peak_active, self._active)
                return
            if self._queued >= self.waiting:
                raise Busy("The server is busy; try again in a moment.")
            self._queued += 1
            try:
                while True:
                    if check is not None:
                        check()  # raises Superseded: the finally below leaves the queue
                    if self._active < self.running:
                        self._active += 1
                        self.peak_active = max(self.peak_active, self._active)
                        return
                    self._cond.wait(self.poll_s)
            finally:
                self._queued -= 1

    def release(self):
        with self._cond:
            self._active -= 1
            self._cond.notify_all()

    def stats(self) -> dict:
        with self._cond:
            return {"active": self._active, "queued": self._queued, "running_limit": self.running,
                    "waiting_limit": self.waiting}


SESSIONS = SessionRuns()
HEAVY = Limiter(HEAVY_RUNNING, HEAVY_WAITING)       # Step 1 and Step 2 calculations, shared
OVERLAYS = Limiter(OVERLAY_RUNNING, OVERLAY_WAITING)  # layer overlay preparation


@contextmanager
def heavy_slot(check=None):
    """Hold one heavy-calculation slot. Acquire it before allocating large arrays. Not re-entrant: code running
    inside a slot (e.g. Step 2's internal Step 1 calculation via step1.compute) must not acquire it again."""
    HEAVY.acquire(check)
    try:
        yield
    finally:
        HEAVY.release()


@contextmanager
def overlay_slot():
    OVERLAYS.acquire()
    try:
        yield
    finally:
        OVERLAYS.release()
