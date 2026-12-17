#!/usr/bin/env python3
"""Replay the history behind a failed check (tier 2), for failures whose repro
file does not reproduce from a snapshot of the table.

    python3 ext/history.py runs/530454/2 --repro runs/530454/2/features/repro/vector_hnsw.index_returns_all_rows.1.sql \\
        --basedir /path/to/mysql/build

For each attempt: copy the data the trial started from (the previous trial's
datadir, or the run's data.template for trial 1), start a scratch mysqld on it,
replay the statements that touched the failing table up to the failure, with
one connection per original thread at the original times (pstress_ext/history.py),
then run the repro file's query and expect. Writes <repro>.history.tsv (the
statements replayed: thread, microseconds, SQL) with the verdict on top.
"""
import argparse
import json
import re
import os
import resource
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pstress_ext import history, repro  # noqa: E402


KEYRING_FILES = ("mysqld.my", "component_keyring_file.cnf")


def add_keyring_files(datadir, trial):
    """Give a scratch datadir the trial's keyring setup when it lacks one.

    pstress-run writes mysqld.my and component_keyring_file.cnf into each
    trial's datadir after copying data.template, so a replay that starts from
    the template has no keyring: encrypted tablespaces and tables then fail
    and the replay is not faithful. Copy both files from a datadir of the run
    that has them (the trial's own first), or write them when the trial's
    error log shows component_keyring_file. The keyring itself starts empty,
    as at the start of a trial. Returns what was done, or None."""
    import glob
    if os.path.exists(os.path.join(datadir, KEYRING_FILES[0])):
        return None
    run_dir = os.path.dirname(trial)
    for d in [os.path.join(trial, "data")] + sorted(glob.glob(os.path.join(run_dir, "*", "data"))):
        if all(os.path.exists(os.path.join(d, k)) for k in KEYRING_FILES):
            for k in KEYRING_FILES:
                shutil.copy(os.path.join(d, k), os.path.join(datadir, k))
            return f"keyring files copied from {d}"
    err = os.path.join(trial, "log", "master.err")
    if os.path.exists(err) and "component_keyring_file" in open(err, errors="replace").read():
        with open(os.path.join(datadir, "mysqld.my"), "w") as f:
            f.write('{\n "components": "file://component_keyring_file"\n}\n')
        with open(os.path.join(datadir, "component_keyring_file.cnf"), "w") as f:
            f.write('{\n "path": "%s",\n "read_only": false\n}\n'
                    % os.path.join(datadir, "component_keyring_file"))
        return "keyring files written (component_keyring_file, from the trial's error log)"
    return None


def start_server(basedir, datadir, work, opts=()):
    cnf = os.path.join(datadir, "component_keyring_file.cnf")
    if os.path.exists(cnf):     # the keyring file moved with the datadir
        import re
        text = open(cnf).read()
        open(cnf, "w").write(re.sub(r'"path": "[^"]*"',
                                    f'"path": "{os.path.join(datadir, "component_keyring_file")}"', text))
    sock = os.path.join(work, "s.sock")
    os.makedirs(os.path.join(work, "tmp"), exist_ok=True)
    proc = subprocess.Popen(
        [os.path.join(basedir, "bin", "mysqld"), f"--basedir={basedir}", f"--datadir={datadir}",
         f"--tmpdir={work}/tmp", "--port=0", "--mysqlx=0", f"--socket={sock}",
         f"--pid-file={work}/pid", f"--log-error={work}/err.log", *opts],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_CORE, (0, 0)))
    for _ in range(120):
        if os.path.exists(sock) or proc.poll() is not None:
            break
        time.sleep(1)
    if not os.path.exists(sock):
        proc.kill()
        raise RuntimeError(f"mysqld did not start, see {work}/err.log")
    return proc, sock


CRASH_RE = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)\.(\d{6})Z .*(Assertion failure: \S+|got signal \d+)")


def crash_time(trial):
    """(microseconds since the epoch, assertion) of the trial's server crash."""
    import calendar
    for line in open(os.path.join(trial, "log", "master.err"), errors="replace"):
        m = CRASH_RE.match(line)
        if m:
            t = calendar.timegm(time.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S")) * 1_000_000
            return t + int(m.group(2)), m.group(3)
    raise SystemExit(f"no crash in {trial}/log/master.err")


def server_crashed(proc, work):
    """(crashed, what) after a replay: the scratch server died with an
    assertion or a signal."""
    time.sleep(3)
    err = open(os.path.join(work, "err.log"), errors="replace").read() if os.path.exists(os.path.join(work, "err.log")) else ""
    m = re.search(r"(Assertion failure: \S+|got signal \d+)", err)
    if m:
        return True, m.group(1)
    if proc.poll() is not None:
        return True, f"mysqld exited with {proc.returncode}"
    return False, "the server did not crash"


def failure_time(trial, repro_file):
    """Microseconds since the epoch of the failure the repro file belongs to."""
    path = os.path.join(trial, "features", "FAILED")
    for line in open(path):
        r = json.loads(line)
        if r.get("repro") == os.path.basename(repro_file):
            # the moment the check's snapshot began; else the failure; older
            # records only have the second: its start, so nothing after counts
            for key in ("snapshot_us", "time_us"):
                if key in r:
                    return int(r[key])
            return int(time.mktime(time.strptime(r["time"], "%Y-%m-%d %H:%M:%S"))) * 1_000_000
    raise SystemExit(f"no FAILED record names {os.path.basename(repro_file)}")


def fresh_datadir(run_dir):
    """FRESH_DATADIR_PER_TRIAL=1 in the run's config: every trial started from
    data.template, not from the previous trial's datadir."""
    import glob
    for conf in glob.glob(os.path.join(run_dir, "*.conf")):
        with open(conf, errors="replace") as f:
            for line in f:
                line = line.split("#", 1)[0].strip()
                if line.startswith("FRESH_DATADIR_PER_TRIAL="):
                    return line.split("=", 1)[1].strip().strip('"\'') == "1"
    return False


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("trial", help="the trial directory, e.g. runs/530454/2")
    p.add_argument("--repro", help="the trial's repro file of a failed check")
    p.add_argument("--crash", action="store_true",
                   help="replay up to the trial's server crash (log/master.err) instead: every "
                        "table's statements; it reproduces if the replayed server crashes too")
    p.add_argument("--basedir", required=True, help="mysql build/install directory (bin/mysqld)")
    p.add_argument("--database", default="test")
    p.add_argument("--attempts", type=int, default=3)
    p.add_argument("--speed", type=float, default=1.0, help="replay faster than real time (gaps divided by this)")
    p.add_argument("--hammer", type=float, default=0, metavar="SECONDS",
                   help="with --crash: after the replay, run the statements that were in flight at the crash "
                        "in a loop, each original thread on its own connection, for SECONDS")
    p.add_argument("--mysqld-opt", action="append", default=[], metavar="OPT",
                   help="extra mysqld option for the scratch server, e.g. --mysqld-opt=--table-definition-cache=400 "
                        "(repeatable)")
    a = p.parse_args()

    trial = os.path.abspath(a.trial.rstrip("/"))
    if a.repro:
        a.repro = os.path.abspath(a.repro)   # mysqld reads a relative --datadir from its basedir
    run_dir, n = os.path.dirname(trial), int(os.path.basename(trial))
    # the features' mysqld: options this trial ran with; --mysqld-opt comes later and wins
    import mysqld_opts
    trial_opts = mysqld_opts.read_trial(trial)
    if trial_opts:
        print("scratch server gets the trial's mysqld options from features/mysqld.txt: " + " ".join(trial_opts))
    a.mysqld_opt = trial_opts + a.mysqld_opt
    start_data = os.path.join(run_dir, str(n - 1), "data") if n > 1 and not fresh_datadir(run_dir) \
        else os.path.join(run_dir, "data.template")
    if not os.path.isdir(start_data):
        sys.exit(f"the data this trial started from is not there: {start_data}")
    if a.crash == bool(a.repro):
        sys.exit("give --repro FILE (a failed check) or --crash")
    if a.hammer and not a.crash:
        sys.exit("--hammer goes with --crash")
    if a.crash:
        until, crash_line = crash_time(trial)
        parts, table = None, None
        print(f"crash: {crash_line}")
        flying = history.inflight(trial) if a.hammer else {}
        if a.hammer:
            print(f"in flight at the crash: {sum(len(v) for v in flying.values())} statements in "
                  f"{len(flying)} threads; hammered for {a.hammer:g} s after the replay")
    else:
        parts = repro.parse_parts(open(a.repro).read())
        until, table = failure_time(trial, a.repro), parts.table
    stmts = history.select(history.pstress_statements(trial) + history.runner_statements(trial),
                           table, until)
    threads = sorted({s.thread for s in stmts})
    span = (stmts[-1].t - stmts[0].t) / 1e6 if stmts else 0
    print(f"{len(stmts)} statements on {table or 'all tables'} from {len(threads)} threads over "
          f"{span:.0f} s, from {start_data}")

    out = (os.path.join(trial, "crash.history.tsv") if a.crash else a.repro[:-4] + ".history.tsv")
    work = os.path.join(os.path.dirname(out), "history_work")
    reproduced, results = 0, []
    for attempt in range(1, a.attempts + 1):
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work)
        datadir = os.path.join(work, "data")
        shutil.copytree(start_data, datadir, symlinks=True)
        note = add_keyring_files(datadir, trial)
        if note and attempt == 1:
            print(note)
        proc, sock = start_server(a.basedir, datadir, work, a.mysqld_opt)
        if start_data.endswith("data.template"):
            # an empty server: the trial created its database before any statement
            conn = repro.connect(sock, None)
            repro._run(conn, f"CREATE DATABASE IF NOT EXISTS `{a.database}`")
            conn.close()
        try:
            with open(os.path.join(work, "replay.log"), "w") as log:
                res = history.replay(sock, a.database, stmts, a.speed, log=log)
            ham = None
            if a.crash and a.hammer:
                failed, detail = server_crashed(proc, work)
                if not failed:
                    ham = history.hammer(sock, a.database, flying, a.hammer)
            if a.crash:
                failed, detail = server_crashed(proc, work)
                if ham is not None:
                    detail += f"; hammer {ham['rounds']} rounds"
            conn = None if a.crash else repro.connect(sock, a.database)
            try:
                for s in (parts.session if conn else ()):
                    repro._run(conn, s)
                if conn:
                    got, want = repro._run(conn, parts.query), repro._run(conn, parts.expect)
                    failed = not repro.same(got, want)
                    detail = f"query returned {repro._short(got)}, expect returned {repro._short(want)}"
            except Exception as e:
                failed, detail = False, f"could not run the query: {e}"[:200]
            finally:
                if conn:
                    conn.close()
        finally:
            proc.terminate()
            try:
                proc.wait(60)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        reproduced += failed
        if failed and os.path.exists(os.path.join(work, "err.log")):   # keep the scratch server's stack
            shutil.copy(os.path.join(work, "err.log"), f"{out[:-4]}.attempt{attempt}.err.log")
        samples = res.get("samples", {})
        errors = ", ".join(f"{c}: {k}" for c, k in sorted(res["errors"].items(), key=lambda x: -x[1])[:6])
        line = (f"attempt {attempt}: {'REPRODUCES' if failed else 'no'} ({detail}); "
                f"replayed {res['ok']} ok, errors {errors or 'none'}")
        print(line)
        results.append(line)
        for code, (sql, msg) in sorted(samples.items()):
            results.append(f"    e.g. {code}: {msg} <- {sql}")
    shutil.rmtree(work, ignore_errors=True)

    verdict = (f"REPRODUCES by history replay ({reproduced} of {a.attempts} attempts)" if reproduced
               else f"does not reproduce by history replay (0 of {a.attempts} attempts)")
    with open(out, "w") as f:
        f.write(f"# {verdict}\n# trial {trial}, start data {start_data}, table {table or 'all (crash)'}, "
                f"{len(stmts)} statements, {len(threads)} threads, speed {a.speed}\n")
        for line in results:
            f.write(f"# {line}\n")
        f.write("# thread\tmicroseconds since the epoch\tSQL\n")
        for s in stmts:
            f.write(f"{s.thread}\t{s.t}\t{s.sql}\n")
    print(f"{verdict}; statements in {out}")
    sys.exit(1 if reproduced else 0)


if __name__ == "__main__":
    main()
