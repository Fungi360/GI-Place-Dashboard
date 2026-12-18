"""Per-session run ownership and bounded processing (backend/runs.py), with two independent sessions.

Session isolation only: no accounts or access control are tested or implied. Reads the real Inputs for the
integration tests; never writes to them (results saving is disabled here).
"""
import asyncio
import json
import logging
import os
import threading
import time
import unittest
import uuid

os.environ["GI_PLACE_RESULTS_DIR"] = ""

from starlette.requests import Request  # noqa: E402

from backend import app as app_module, config, runs, step1, step2  # noqa: E402

config.RESULTS_DIR = None

BIG = (-81.85, 26.45, -81.72, 26.57)          # ~8 x 8 mi: a Step 1 run of several seconds
DRAIN = (-81.700, 26.575, -81.685, 26.590)
ROOF = "03_roof_bioretention_rain_garden"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def sid():
    return str(uuid.uuid4())


# ================================================================ unit tests (no data)
class SessionOwnership(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.s = runs.SessionRuns(ttl_s=60, max_sessions=3, clock=self.clock)

    def test_supersede_is_per_session_and_step(self):
        a, b = sid(), sid()
        self.s.start(a, "step1", "a1")
        self.s.start(b, "step1", "b1")
        self.s.start(a, "step2", "a2")
        self.s.start(a, "step1", "a1-newer")
        with self.assertRaises(runs.Superseded):
            self.s.check(a, "step1", "a1")
        self.s.check(a, "step1", "a1-newer")
        self.s.check(b, "step1", "b1")      # B unaffected by A's newer run
        self.s.check(a, "step2", "a2")      # A's Step 2 unaffected by A's newer Step 1

    def test_cancel_names_a_run_of_the_requesting_session(self):
        a, b = sid(), sid()
        self.s.start(a, "step1", "a1")
        self.s.start(a, "step1", "a2")
        self.s.start(b, "step1", "b1")
        self.assertFalse(self.s.cancel(b, "step1", "a2"))   # another session's token: no effect
        self.assertFalse(self.s.cancel(a, "step1", "a1"))   # late cancel for an older run: no effect
        self.s.check(a, "step1", "a2")
        self.assertTrue(self.s.cancel(a, "step1", "a2"))
        with self.assertRaises(runs.Superseded):
            self.s.check(a, "step1", "a2")
        self.s.check(b, "step1", "b1")
        self.assertFalse(self.s.cancel(sid(), "step1", "x"))  # unknown session: nothing created, nothing cancelled

    def test_step1_ownership_is_per_session_and_bounded(self):
        a, b = sid(), sid()
        for i in range(10):
            self.s.register_step1(a, f"run-{i}")
        self.assertTrue(self.s.owns_step1(a, "run-9"))
        self.assertFalse(self.s.owns_step1(a, "run-0"))    # only the last 8 are kept
        self.assertFalse(self.s.owns_step1(b, "run-9"))

    def test_idle_sessions_expire_but_busy_ones_never(self):
        idle, busy = sid(), sid()
        self.s.start(idle, "step1", "i")
        self.s.finish(idle, "step1", "i")
        self.s.start(busy, "step1", "b")                    # still running
        self.clock.t += 61
        self.s.register_step1(sid(), "r")                   # any request prunes
        self.assertFalse(self.s.owns_step1(idle, "anything") or self.s.is_current(idle, "step1", "i"))
        self.assertTrue(self.s.is_current(busy, "step1", "b"))

    def test_cap_evicts_idle_sessions_only_and_rejects_cleanly(self):
        a, b, c = sid(), sid(), sid()
        for x in (a, b, c):
            self.s.start(x, "step1", "t")                   # three sessions with work: cap reached
        with self.assertRaises(runs.Busy):
            self.s.start(sid(), "step1", "t")
        self.s.finish(a, "step1", "t")                      # a becomes idle
        self.clock.t += 1
        d = sid()
        self.s.start(d, "step1", "t")                       # admitted by evicting idle a
        self.assertFalse(self.s.is_current(a, "step1", "t"))
        for x in (b, c, d):
            self.assertTrue(self.s.is_current(x, "step1", "t"))


class Validation(unittest.TestCase):
    def test_session_and_token_formats(self):
        good = sid()
        self.assertEqual(runs.validate_session(good.upper()), good)
        for bad in (None, "", runs.DIRECT, "not-a-uuid", good + "x", 123):
            with self.assertRaises(runs.InvalidSession):
                runs.validate_session(bad)
        for bad in (None, "", "short", "x" * 65, "has space here"):
            with self.assertRaises(runs.InvalidSession):
                runs.validate_token(bad)
        token = uuid.uuid4().hex
        self.assertEqual(runs.validate_token(token), token)


class LimiterBounds(unittest.TestCase):
    def test_running_and_waiting_are_bounded_and_cancelled_waiters_leave(self):
        lim = runs.Limiter(running=1, waiting=2, poll_s=0.02)
        lim.acquire()
        stop = {"w1": False, "w2": False}
        out = {}

        def waiter(name):
            def check():
                if stop[name]:
                    raise runs.Superseded()
            try:
                lim.acquire(check)
                out[name] = "acquired"
                lim.release()
            except runs.Superseded:
                out[name] = "left queue"

        ts = [threading.Thread(target=waiter, args=(n,)) for n in ("w1", "w2")]
        for t in ts:
            t.start()
        time.sleep(0.1)
        self.assertEqual(lim.stats()["queued"], 2)
        with self.assertRaises(runs.Busy):
            lim.acquire()                                   # queue full: refused, not queued
        stop["w1"] = True                                   # w1 is cancelled while waiting
        time.sleep(0.1)
        self.assertEqual(out.get("w1"), "left queue")
        self.assertEqual(lim.stats()["queued"], 1)
        lim.release()
        for t in ts:
            t.join(2)
        self.assertEqual(out.get("w2"), "acquired")
        self.assertEqual(lim.peak_active, 1)

    def test_concurrency_never_exceeds_the_limit(self):
        lim = runs.Limiter(running=2, waiting=20, poll_s=0.01)
        active, peak, lock = [0], [0], threading.Lock()

        def work():
            lim.acquire()
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            time.sleep(0.05)
            with lock:
                active[0] -= 1
            lim.release()

        ts = [threading.Thread(target=work) for _ in range(12)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(5)
        self.assertLessEqual(peak[0], 2)
        self.assertEqual(lim.peak_active, 2)


# ================================================================ two sessions, real calculations
class TwoSessions(unittest.TestCase):
    def run_in_thread(self, fn, *args):
        box = {}

        def go():
            try:
                box["r"] = fn(*args)
            except Exception as exc:  # noqa: BLE001
                box["e"] = exc

        t = threading.Thread(target=go)
        t.start()
        return t, box

    def test_other_sessions_neither_supersede_nor_cancel_a_run(self):
        a, b = sid(), sid()
        runs.HEAVY.peak_active = 0
        ta, box_a = self.run_in_thread(step1.run, *BIG, step1.Step1Settings(riparian_buffer_ft=121.0), a, "token-a-001")
        time.sleep(0.3)
        tb, box_b = self.run_in_thread(step1.run, *DRAIN, step1.Step1Settings(riparian_buffer_ft=122.0), b, "token-b-001")
        time.sleep(0.2)
        self.assertFalse(step1.cancel(b, "token-a-001"))     # B cannot cancel A's run, even with A's token
        self.assertFalse(step2.cancel(b, "token-a-001"))
        ta.join(180)
        tb.join(180)
        self.assertNotIn("e", box_a, box_a.get("e"))
        self.assertNotIn("e", box_b, box_b.get("e"))
        self.assertLessEqual(runs.HEAVY.peak_active, 1)        # B queued behind A instead of running alongside

    def test_newer_run_in_the_same_session_supersedes_only_that_session(self):
        a = sid()
        ta, box_old = self.run_in_thread(step1.run, *BIG, step1.Step1Settings(riparian_buffer_ft=124.0), a, "token-a-old")
        time.sleep(0.3)
        new = step1.run(*DRAIN, step1.Step1Settings(riparian_buffer_ft=125.0), a, "token-a-new")
        ta.join(180)
        self.assertIsInstance(box_old.get("e"), runs.Superseded)
        self.assertGreater(new["layers"][0]["cells"] + 1, 0)

    def test_step2_requires_a_step1_run_of_the_same_session(self):
        a, b = sid(), sid()
        s1 = step1.Step1Settings()
        ra = step1.run(*DRAIN, s1, a, "token-a-s1")
        s2 = step2.Step2Settings(**step2.BMPS[ROOF]["defaults"])
        with self.assertRaises(step2.Step1Mismatch):
            step2.run(*DRAIN, ROOF, s2, s1, ra["run_id"], b, "token-b-s2")   # A's run id in session B
        rb = step1.run(*DRAIN, s1, b, "token-b-s1")       # same inputs: shared cache, now owned by B as well
        self.assertTrue(rb["cached"])
        self.assertEqual(rb["run_id"], ra["run_id"])
        out = step2.run(*DRAIN, ROOF, s2, s1, rb["run_id"], b, "token-b-s2b")
        self.assertEqual(out["step1"]["run_id"], ra["run_id"])
        out_a = step2.run(*DRAIN, ROOF, s2, s1, ra["run_id"], a, "token-a-s2")
        self.assertEqual(out_a["feasible"]["cells"], out["feasible"]["cells"])   # identical results for both


# ================================================================ HTTP layer
def queued_waiters(limiter, n):
    """Start n threads waiting on `limiter` until the returned event is set (they then leave the queue)."""
    leave = threading.Event()

    def check():
        if leave.is_set():
            raise runs.Superseded()

    def wait():
        try:
            limiter.acquire(check)
            limiter.release()
        except runs.Superseded:
            pass

    threads = [threading.Thread(target=wait) for _ in range(n)]
    for t in threads:
        t.start()
    return leave, threads


def call(handler, body, headers=(), path_params=None):
    payload = json.dumps(body).encode()

    async def receive():
        return {"type": "http.request", "body": payload, "more_body": False}

    scope = {"type": "http", "method": "POST", "path": "/", "query_string": b"", "path_params": path_params or {},
             "headers": [(b"content-type", b"application/json")] + [(k.encode(), v.encode()) for k, v in headers]}
    resp = asyncio.run(handler(Request(scope, receive)))
    return resp.status_code, json.loads(resp.body)


class Http(unittest.TestCase):
    def body(self, rect=DRAIN, **extra):
        w, s, e, n = rect
        return {"west": w, "south": s, "east": e, "north": n, "run_token": uuid.uuid4().hex, **extra}

    def test_session_header_is_mandatory_without_bypass(self):
        for headers in ((), (("x-gi-session", ""),), (("x-gi-session", runs.DIRECT),), (("x-gi-session", "abc"),)):
            for handler in (app_module.step1_run_api, app_module.step2_run_api,
                            app_module.step1_cancel_api, app_module.step2_cancel_api):
                with self.subTest(handler=handler.__name__, headers=headers):
                    code, body = call(handler, self.body(bmp=ROOF), headers)
                    self.assertEqual(code, 400, body)
        code, body = call(app_module.step1_run_api, {**self.body(), "run_token": "bad token"}, (("x-gi-session", sid()),))
        self.assertEqual(code, 400)

    def test_cancel_only_affects_own_session(self):
        a, b = sid(), sid()
        runs.SESSIONS.start(a, "step1", "token-http-a")
        try:
            code, body = call(app_module.step1_cancel_api, {"run_token": "token-http-a"}, (("x-gi-session", b),))
            self.assertEqual((code, body["cancelled"]), (200, False))
            self.assertTrue(runs.SESSIONS.is_current(a, "step1", "token-http-a"))
            code, body = call(app_module.step1_cancel_api, {"run_token": "token-http-a"}, (("x-gi-session", a),))
            self.assertEqual((code, body["cancelled"]), (200, True))
        finally:
            runs.SESSIONS.finish(a, "step1", "token-http-a")

    def test_full_queue_returns_503_and_session_ids_are_not_logged(self):
        a = sid()
        runs.HEAVY.acquire()                                    # occupy the running slot(s)
        held = [1]
        for _ in range(runs.HEAVY.running - 1):
            runs.HEAVY.acquire()
            held.append(1)
        release, waiters = queued_waiters(runs.HEAVY, runs.HEAVY.waiting)   # and fill the queue
        try:
            time.sleep(0.3)
            self.assertEqual(runs.HEAVY.stats()["queued"], runs.HEAVY.waiting)
            with self.assertLogs(level="DEBUG") as logs:
                logging.getLogger("gi_place").info("marker")
                code, body = call(app_module.step1_run_api,
                                  self.body(settings={"riparian_buffer_ft": 133.0}), (("x-gi-session", a),))
            self.assertEqual(code, 503, body)
            self.assertTrue(body.get("busy"))
            self.assertFalse(any(a in line for line in logs.output))
        finally:
            release.set()
            for t in waiters:
                t.join(2)
            for _ in held:
                runs.HEAVY.release()
        code, body = call(app_module.step1_run_api, self.body(), (("x-gi-session", a),))   # works again
        self.assertEqual(code, 200, body)
        self.assertNotIn(a, json.dumps(body))                   # the session id is never echoed

    def test_overlay_limiter_bounds_running_and_waiting(self):
        self.assertGreaterEqual(runs.OVERLAYS.running, 1)
        self.assertGreaterEqual(runs.OVERLAYS.waiting, 1)
        held = []
        try:
            for _ in range(runs.OVERLAYS.running):
                runs.OVERLAYS.acquire()
                held.append(1)
            stop, ws = queued_waiters(runs.OVERLAYS, runs.OVERLAYS.waiting)
            time.sleep(0.3)
            self.assertEqual(runs.OVERLAYS.stats()["queued"], runs.OVERLAYS.waiting)
            with self.assertRaises(runs.Busy):                   # the next overlay is refused, not queued
                app_module._bounded_overlay("slope", *DRAIN)
            w, s, e, n = DRAIN
            code, body = call(app_module.layer_aoi_api, {"west": w, "south": s, "east": e, "north": n},
                              path_params={"layer_id": "slope"})
            self.assertEqual(code, 503, body)
            self.assertTrue(body.get("busy"))
            stop.set()
            for t in ws:
                t.join(2)
        finally:
            for _ in held:
                runs.OVERLAYS.release()
        self.assertEqual(runs.OVERLAYS.stats()["queued"], 0)


if __name__ == "__main__":
    unittest.main()
