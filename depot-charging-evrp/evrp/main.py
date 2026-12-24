"""Runs the complete study."""

import collections
import json
import os
import platform
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path

from .benchmarks import benchmarks
from .experiments import Experiments
from .paper_outputs import PaperOutputs
from .parameters import SCEN, VERSION, plan_of_runs
from .reporting import Reporting
from .runner import Runner, clock_text


def performance_cores():
    """Number of cores to use. On Apple computers only performance cores are counted."""
    try:
        if sys.platform == "darwin":
            r = subprocess.run(
                ["sysctl", "-n", "hw.perflevel0.physicalcpu"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            return max(1, int(r.stdout))
    except Exception:
        pass
    return max(1, os.cpu_count() or 1)


def study_main(a):
    """Run or continue the study and write the results."""
    out = Path(a["out"])
    test = a["test"]
    out.mkdir(parents=True, exist_ok=True)
    logf = open(out / "log.txt", "a", encoding="utf-8")

    def log(t):
        """Write a line to the log file."""
        logf.write(time.strftime("%Y-%m-%d %H:%M:%S  ") + t + "\n")
        logf.flush()

    def say(t):
        """Print a line and write it to the log file."""
        if sys.stdout.isatty():
            sys.stdout.write("\r" + " " * (shutil.get_terminal_size((100, 20)).columns - 1) + "\r")
        print(t, flush=True)
        log(t)

    lock = open(out / ".lock", "w")
    try:
        import fcntl

        fcntl.flock(
            lock, fcntl.LOCK_EX | fcntl.LOCK_NB
        )  # released by the system when the program ends
    except ImportError:
        pass
    except OSError:
        say(
            "The program is already running for this results folder, probably in another "
            "Terminal window."
        )
        return 1
    plan = plan_of_runs(test)
    plan["speed"] = float(os.environ.get("EVRP_DEV_SPEED", 0))
    workers = a["workers"] or performance_cores()
    log(f"start version {VERSION}, {platform.platform()}, {workers} workers, test={test}")
    eng = Runner(out, workers, log)
    st = Experiments(eng, plan)
    keep = None
    if sys.platform == "darwin" and shutil.which("caffeinate"):
        keep = subprocess.Popen(
            ["caffeinate", "-i", "-w", str(os.getpid())]
        )  # no sleep while running
    try:
        say(f"Results folder: {out}")
        say(
            f"Using {workers} cores. Press Control and C to stop. The same command continues later."
        )
        if not a["report"]:
            eng.stage = "preparing the solver (first time: 1 to 4 minutes)"
            eng.future_work = lambda: 1e6
            eng.preparing = True
            stamp = out / "runs" / "warm.json"
            stamp.unlink(missing_ok=True)
            eng.submit("warm", "warm", 60)
            eng.run()
            if "warm" in eng.failed:
                raise RuntimeError("the solver could not be prepared:\n" + eng.failed["warm"])
            eng.done_work = 0.0
            eng.shown = 0.0
            eng.preparing = False
            eng.future_work = st.expected
        eng.stage = "testing and solving"
        for s in SCEN:
            eng.submit(
                f"compare_cost_functions__{s}",
                "compare_cost_functions",
                10,
                scenario=s,
                fast=300 if test else 2000,
                dp=20 if test else 150,
            )
        for i in range(plan["exact"]):
            for s in SCEN:
                sec = plan["speed"] or (1.0 if test else 6.0)
                eng.submit(
                    f"exact__{i + 1}__{s}", "exact", 2 * sec + 3, case=i, scenario=s, seconds=sec
                )
        names = list(benchmarks())[: plan["bench"]]
        for nm in ["day750", "day688"] + names:
            n = 171 if nm.startswith("day") else len(benchmarks()[nm]["demand"])
            for sd in range(1, plan["bench_seeds"] + 1):
                sec = plan["speed"] or round(max(n * plan["bench_sec"], 2.0), 1)
                eng.submit(
                    f"bench__{nm}__seed{sd}", "bench", sec, instance=nm, seed=sd, seconds=sec
                )
        st.start()

        def advance():
            """Queue follow-up runs and update the progress text."""
            st.advance()
            n = len(eng.results) + len(eng.failed)
            eng.stage = f"{n} of about {n + len(eng.queue) + len(eng.running)} runs"

        if a["report"]:
            st.advance()
            if eng.queue:
                raise SystemExit(
                    f"\n{len(eng.queue)} runs are still missing. Start the program without "
                    f"--report to finish them."
                )
        eng.run(advance)
        st.collect()
        for _ in range(3):
            if not st.reopen():
                break
            if a["report"]:
                st.advance()
            eng.run(advance)
            st.collect()
        eng.stage = "lower bounds"
        st.send_bounds()
        eng.run()
        eng.close()
        eng.stage = "tables and figures"
        eng.shown = max(eng.shown, 99.0)
        eng.show(True)
        rep = Reporting(st, out, test, log)
        ok = rep.run_checks()
        flag = out / "CHECKS_FAILED.txt"
        flag.unlink(missing_ok=True)
        if not ok:
            flag.write_text(
                "These required checks failed.\n"
                + "\n".join(
                    f"{g['group']}. {g['check']} ({g['detail']})"
                    for g in rep.checks
                    if g["result"] == "FAIL"
                ),
                encoding="utf-8",
            )
        rep.write_check_log()
        rep.write_data()
        L = rep.write_summary(ok)
        PaperOutputs(out / "data", out / "paper").all()
        if sys.stdout.isatty():
            sys.stdout.write("\r")
        say(f"[{'#' * 25}] 100.0% | finished in {clock_text(time.time() - eng.t0)}")
        print("\n" + "\n".join(L[:12]))
        n = collections.Counter(g["result"] for g in rep.checks)
        say(
            f"\nQuality checks {n['PASS']} passed, {n['WARNING']} warnings, {n['FAIL']} failed "
            f"(see quality_checks.csv)"
        )
        say(f"All files are in: {out}")
        if sys.platform == "darwin" and not a["quiet"]:
            subprocess.run(["open", str(out)], check=False)
        return 0 if ok else 2
    except KeyboardInterrupt:
        say("\nStopped. Finished runs are saved. Give the same command again to continue.")
        return 130
    except SystemExit as x:
        say(str(x))
        return 1
    except Exception:
        t = traceback.format_exc()
        log(t)
        say(
            "\nThe program stopped because of a problem. Finished runs are saved.\nDetails are "
            "in log.txt in the results folder.\n\n" + t.strip().split("\n")[-1]
        )
        return 1
    finally:
        eng.close()
        lock.close()
        if keep:
            keep.terminate()


if __name__ == "__main__":
    sys.exit(study_main(json.loads(sys.argv[1])))
