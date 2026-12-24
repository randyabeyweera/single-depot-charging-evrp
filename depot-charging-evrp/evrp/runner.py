"""Parallel execution of runs with saved results and a progress line."""

import collections
import concurrent.futures as cf
import hashlib
import json
import multiprocessing as mp
import os
import shutil
import signal
import sys
import threading
import time
import traceback
from pathlib import Path

import numpy as np

from .benchmarks import benchmark_run
from .exact_solutions import exact_case
from .hybrid_genetic_search import solve, solve_distance
from .lower_bounds import fewest_trips, least_energy, lower_bound
from .parameters import BASE, CASES
from .problems import DATA, DAY_FILES, base_day, make_problem
from .verification import compare_cost_functions


def _quiet():
    """Prepare a worker process.

    Interrupts are handled by the main process.
    """
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    parent = os.getppid()

    def watch():
        """End the worker when the main process has ended."""
        while True:
            time.sleep(3)
            if os.getppid() != parent:
                os._exit(0)

    threading.Thread(target=watch, daemon=True).start()


def plain(o):
    """Convert NumPy values to standard Python types."""
    if isinstance(o, dict):
        return {str(k): plain(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [plain(v) for v in o]
    if isinstance(o, np.ndarray):
        return plain(o.tolist())
    if isinstance(o, (np.floating, np.integer, np.bool_)):
        return o.item()
    return o


def work(job):
    """Execute one run in a worker process. Errors are returned as text."""
    try:
        k, a = job["kind"], job["args"]
        if k == "solve":
            r = solve(
                make_problem(a["problem"]),
                a["scenario"],
                a["extra"],
                a["kmax"],
                a["seed"],
                a["seconds"],
            )
        elif k == "bound":
            r = lower_bound(
                make_problem(a["problem"]),
                a["scenario"],
                a["extra"],
                a["upper"],
                a["kmax"],
                [[0] + list(t) + [0] for t in a["routes"]],
                a["limit"],
            )
        elif k == "trips":
            r = dict(trips=fewest_trips(make_problem(a["problem"]), a["scenario"], a["extra"]))
        elif k == "energy":
            r = least_energy(make_problem(a["problem"]))
        elif k == "exact":
            r = exact_case(a["case"], a["scenario"], a["seconds"])
        elif k == "bench":
            r = benchmark_run(a["instance"], a["seed"], a["seconds"])
        elif k == "compare_cost_functions":
            r = compare_cost_functions(a["scenario"], a["fast"], a["dp"])
        elif k == "warm":
            r = dict(ok=warm_up())
        return plain(dict(ok=True, result=r))
    except Exception:
        return dict(ok=False, error=traceback.format_exc())


def warm_up():
    """Compile the search before the timed runs start."""
    pr = make_problem("v25_g1_d8")
    for s in ("S1", "S4"):
        solve(pr, s, 0, 99, 1, 0.2, max_iter=120)
    b = base_day()
    solve_distance(b["D"][:12, :12], b["q"][:12], 750.0, 1, 0.1)
    return True


def clock_text(sec):
    """Format a duration."""
    sec = int(max(sec, 0))
    h, m = sec // 3600, sec % 3600 // 60
    return f"{h} h {m:02d} min" if h else (f"{m} min {sec % 60:02d} s" if m else f"{sec} s")


def model_fingerprint():
    """Hash of the model code and data.

    Saved results are used again only if the hash is unchanged.
    """
    here = Path(__file__).resolve().parent
    files = [
        here / f"{m}.py"
        for m in (
            "parameters",
            "problems",
            "scenarios",
            "solution_check",
            "hybrid_genetic_search",
            "lower_bounds",
            "exact_solutions",
            "benchmarks",
        )
    ]
    files += [DATA / f for f in DAY_FILES if (DATA / f).is_file()]
    return hashlib.sha256(b"".join(f.read_bytes() for f in files)).hexdigest()


class Runner:
    """Runs jobs in parallel and saves each result when it is ready."""

    def __init__(self, out, workers, log):
        self.out, self.workers, self.log = out, workers, log
        (out / "runs").mkdir(parents=True, exist_ok=True)
        self.results, self.failed, self.queue, self.running, self.known = (
            {},
            {},
            collections.deque(),
            {},
            set(),
        )
        self.done_work = 0.0
        self.future_work = lambda: 0.0
        self.shown = 0.0
        self.t0 = time.time()
        self.stage, self.pool, self.preparing = "starting", None, False
        self.tty = sys.stdout.isatty()
        self.last_print = 0.0
        self.param_sig = hashlib.sha256(
            json.dumps(
                [model_fingerprint(), BASE, {k: dict(v) for k, v in CASES.items()}], sort_keys=True
            ).encode()
        ).hexdigest()[:12]

    def signature(self, job):
        """Identifies the model code and the settings of a run."""
        return (
            self.param_sig
            + hashlib.sha256(json.dumps(job["args"], sort_keys=True).encode()).hexdigest()[:12]
        )

    def submit(self, jid, kind, est, front=False, **args):
        """Queue a run, or load its saved result."""
        if jid in self.known:
            return
        self.known.add(jid)
        job = dict(id=jid, kind=kind, args=plain(args), est=float(est), tries=0)
        f = self.out / "runs" / f"{jid}.json"
        if f.exists():
            try:
                x = json.loads(f.read_text())
                if x.get("signature") == self.signature(job):
                    self.results[jid] = x["result"]
                    self.done_work += job["est"]
                    return
            except (ValueError, KeyError, OSError):
                pass
        (self.queue.appendleft if front else self.queue.append)(job)

    def _pool(self):
        """Return the worker processes."""
        if self.pool is None:
            self.pool = cf.ProcessPoolExecutor(
                self.workers, mp_context=mp.get_context("spawn"), initializer=_quiet
            )
        return self.pool

    def _store(self, job, r):
        """Save the result of a run."""
        self.results[job["id"]] = r
        f = self.out / "runs" / f"{job['id']}.json"
        t = f.with_suffix(".tmp")
        t.write_text(
            json.dumps(
                dict(id=job["id"], signature=self.signature(job), args=job["args"], result=r)
            )
        )
        os.replace(t, f)

    def show(self, force=False):
        """Update the progress line."""
        now = time.time()
        if not force and now - self.last_print < (1.0 if self.tty else 30.0):
            return
        self.last_print = now
        part = sum(min(now - s, 0.95 * j["est"]) for j, s in self.running.values())
        left = (
            sum(j["est"] for j in self.queue)
            + sum(j["est"] for j, _ in self.running.values())
            - part
            + self.future_work()
        )
        done = self.done_work + part
        pct = min(100 * done / max(done + left, 1e-9), 99.9)
        self.shown = max(self.shown, pct)
        eta = left / self.workers
        n = int(self.shown / 4)
        msg = (
            f"[{'#' * n}{'.' * (25 - n)}] {self.shown:5.1f}% | elapsed {clock_text(now - self.t0)}"
        )
        msg += (
            f" | {self.stage}"
            if self.preparing
            else f" | about {clock_text(eta)} left | {self.stage}"
        )
        if self.tty:
            width = shutil.get_terminal_size((100, 20)).columns - 1
            sys.stdout.write("\r" + msg[:width].ljust(width))
            sys.stdout.flush()
        else:
            print(msg, flush=True)

    def run(self, advance=lambda: None):
        """Execute all queued runs. The function advance may queue more runs after each result."""
        crashes = 0
        advance()
        while self.queue or self.running:
            while self.queue and len(self.running) < self.workers:
                job = self.queue.popleft()
                try:
                    self.running[self._pool().submit(work, job)] = (job, time.time())
                except cf.process.BrokenProcessPool:
                    self.queue.appendleft(job)
                    self.pool = None
                    break
            done, _ = cf.wait(list(self.running), timeout=0.5, return_when=cf.FIRST_COMPLETED)
            for fu in done:
                job, _s = self.running.pop(fu)
                try:
                    r = fu.result()
                except Exception as e:  # a worker process ended unexpectedly
                    self.log(f"worker stopped during {job['id']}: {e!r}")
                    crashes += 1
                    self.pool = None
                    job["crash"] = job.get("crash", 0) + 1
                    if job["crash"] <= 6:
                        self.queue.append(job)
                        continue
                    r = dict(ok=False, error=f"worker stopped: {e!r}")
                    job["tries"] = 3
                if r["ok"]:
                    self._store(job, r["result"])
                    self.done_work += job["est"]
                else:
                    job["tries"] += 1
                    self.log(f"problem in {job['id']} (try {job['tries']}): {r['error']}")
                    if job["tries"] < 3:
                        self.queue.appendleft(job)
                    else:
                        self.failed[job["id"]] = r["error"]
                        self.done_work += job["est"]
            if crashes > 30:
                raise RuntimeError("the worker processes keep stopping, see log.txt")
            if done:
                advance()
            self.show()

    def close(self):
        """Stop all worker processes."""
        if self.pool is not None:
            for p_ in list(getattr(self.pool, "_processes", {}).values()):
                try:
                    p_.terminate()
                except Exception:
                    pass
            self.pool.shutdown(wait=False, cancel_futures=True)
            self.pool = None
