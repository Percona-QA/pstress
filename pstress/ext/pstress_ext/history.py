"""History replay (tier 2 of "reproduce a failure"): put back the statements
that led to a failure, from the trial's logs, in their original order, timing
and concurrency, on a copy of the data the trial started from.

Where the statements come from:
  pstress-ps thread logs   <trial>/*_thread-N.sql; with --log-query-duration
                           each line has its start as microseconds after
                           pstress started, and the header line
                           "- Query start offsets count from T microseconds
                           since the epoch" gives that moment (older logs:
                           estimated from the lines' wall-clock seconds).
                           Fed lines are split into their steps.
  the runner's logs        <trial>/features/thread-N.sql, setup.sql, trim-*.sql;
                           each statement ends with "-- t=<microseconds since
                           the epoch>" (older logs: one "# time" line a second,
                           the statements of a second spread over it).
Only statements that succeeded are kept, and of those the ones that name the
failing table, the transaction statements of the threads that do, and
SET GLOBAL. Each original thread gets one connection; every statement is
sent to its thread's connection at its original time.
"""

import glob
import os
import queue
import re
import threading
import time

import pymysql

from . import db as _db   # noqa: F401  (VECTOR as bytes)

HEADER_RE = re.compile(r"^- Query start offsets count from (\d+) microseconds since the epoch")
PSTRESS_LINE_RE = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d) (\d+)=>\d+ms\s+([SF]) (.*?)(?: rows:-?\d+)?$")
RUNNER_T_RE = re.compile(r"^(.*); -- t=(\d+)$")
STEP_RE = re.compile(r"\s*/\*fx:(step|try)\*/\s*")
# the tag feed.py puts on a fed line (pstress logs each step as its own line)
FED_TAG_RE = re.compile(r"\s*/\* fx:[A-Za-z0-9_\-]+:\d+(?::\d+/\d+(?::try)?)? \*/\s*")
TXN_RE = re.compile(r"^(START TRANSACTION|BEGIN|COMMIT|ROLLBACK|SAVEPOINT|RELEASE SAVEPOINT|XA )", re.I)
# the error line of a statement that was running when the server went away
LOST_RE = re.compile(r"^Error (Lost connection to MySQL server|MySQL server has gone away)")
SET_GLOBAL_RE = re.compile(r"^SET\s+(GLOBAL|@@GLOBAL)", re.I)
# session statements that belong to the thread's other statements
THREAD_STMT_RE = re.compile(r"^(SET |USE )", re.I)
PREPARE_RE = re.compile(r"^(PREPARE)\s+(\w+)", re.I)
# an EXECUTE or DEALLOCATE goes with the thread's last PREPARE of that name
EXECUTE_RE = re.compile(r"^(EXECUTE|DEALLOCATE PREPARE|DROP PREPARE)\s+(\w+)", re.I)


class Stmt:
    __slots__ = ("t", "thread", "sql", "may_fail")

    def __init__(self, t, thread, sql, may_fail=False):
        self.t, self.thread, self.sql, self.may_fail = t, thread, sql, may_fail


def _epoch_us(iso):
    return int(time.mktime(time.strptime(iso, "%Y-%m-%dT%H:%M:%S"))) * 1_000_000


def _estimate_start(cands):
    """pstress's start from older logs: each line's wall-clock second minus its
    offset puts the start in [c, c + 1 s). Some lines carry a wrong wall-clock
    time (pstress formats it with std::localtime(), which is not thread-safe,
    and a concurrent call can leave another thread's time zone or time in it),
    so only the lines within 1.5 s of the median count."""
    cands = sorted(cands)
    med = cands[len(cands) // 2]
    good = [c for c in cands if abs(c - med) < 1_500_000]
    lo, hi = max(good), min(c + 1_000_000 for c in good)
    return (lo + hi) // 2 if lo <= hi else med + 500_000


def pstress_statements(trial):
    """Successful statements of pstress's thread logs, with absolute start times."""
    out = []
    for path in sorted(glob.glob(os.path.join(trial, "*_thread-*.sql"))):
        thread = "pstress-" + path.rsplit("thread-", 1)[1][:-4]
        base, cands, lines = None, [], []
        with open(path, errors="replace") as f:
            for line in f:
                line = line.rstrip("\n")
                m = HEADER_RE.match(line)
                if m:
                    base = int(m.group(1))
                    continue
                if lines and lines[-1][1] == "F" and LOST_RE.search(line):
                    lines[-1] = (lines[-1][0], "S", lines[-1][2])   # in flight when the server died
                    continue
                m = PSTRESS_LINE_RE.match(line)
                if not m:
                    continue
                iso, off, status, sql = m.group(1), int(m.group(2)), m.group(3), m.group(4)
                if base is None:   # older log: start lies in [second - off, second + 1 s - off]
                    cands.append(_epoch_us(iso) - off)
                lines.append((off, status, sql))
        if base is None:
            if not cands:
                continue
            base = _estimate_start(cands)
        for off, status, sql in lines:
            if status != "S":
                continue
            sql = FED_TAG_RE.sub(" ", sql).strip()
            parts = STEP_RE.split(sql)
            # parts: stmt, kind, stmt, kind, stmt ...; a step after "try" may fail
            out.append(Stmt(base + off, thread, parts[0].strip()))
            for i in range(1, len(parts) - 1, 2):
                out.append(Stmt(base + off, thread, parts[i + 1].strip(), parts[i] == "try"))
    return out


def _steps(sql):
    """A logged pstress line as its statements (fed tags dropped, steps split)."""
    parts = STEP_RE.split(FED_TAG_RE.sub(" ", sql).strip())
    return [parts[0].strip()] + [parts[i + 1].strip() for i in range(1, len(parts) - 1, 2)]


def inflight(trial):
    """The statements that were running when the server went away: pstress
    lines followed by "Lost connection"/"gone away", and runner statements
    followed by "# ERROR 2013/2006". One list per original thread."""
    out = {}
    for path in sorted(glob.glob(os.path.join(trial, "*_thread-*.sql"))):
        thread = "pstress-" + path.rsplit("thread-", 1)[1][:-4]
        last = None
        with open(path, errors="replace") as f:
            for line in f:
                line = line.rstrip("\n")
                m = PSTRESS_LINE_RE.match(line)
                if m:
                    last = m
                elif last and last.group(3) == "F" and LOST_RE.search(line):
                    out.setdefault(thread, []).extend(s for s in _steps(last.group(4)) if s)
                    last = None
    feat = os.path.join(trial, "features")
    for path in sorted(glob.glob(os.path.join(feat, "*.sql"))):
        thread = "runner-" + os.path.basename(path)[:-4]
        prev = None
        with open(path, errors="replace") as f:
            for line in f:
                line = line.rstrip("\n")
                if re.match(r"# ERROR (2013|2006):", line) and prev:
                    m = RUNNER_T_RE.match(prev)
                    out.setdefault(thread, []).append(m.group(1) if m else prev.rstrip(";"))
                if line and not line.startswith("#"):
                    prev = line
    return out


def hammer(socket, database, inflight_stmts, seconds, lock_wait=5, alive=None):
    """Run each original thread's in-flight statements in a loop on its own
    connection for `seconds`, to retry the overlap that crashed the server.
    Returns {"rounds": n, "ok": n, "errors": {code: n}, "lost": bool}."""
    result = {"rounds": 0, "ok": 0, "errors": {}, "lost": False}
    lock, stop = threading.Lock(), time.monotonic() + seconds

    def worker(stmts):
        try:
            conn = pymysql.connect(unix_socket=socket, user="root", database=database,
                                   autocommit=True, charset="utf8mb4")
            with conn.cursor() as cur:
                cur.execute(f"SET SESSION lock_wait_timeout = {lock_wait}")
                cur.execute(f"SET SESSION innodb_lock_wait_timeout = {lock_wait}")
        except pymysql.err.MySQLError:
            with lock:
                result["lost"] = True
            return
        while time.monotonic() < stop and not result["lost"]:
            for sql in stmts:
                try:
                    with conn.cursor() as cur:
                        cur.execute(sql)
                        cur.fetchall()
                    with lock:
                        result["ok"] += 1
                except pymysql.err.OperationalError as e:
                    code = e.args[0] if e.args and isinstance(e.args[0], int) else 0
                    with lock:
                        result["errors"][code] = result["errors"].get(code, 0) + 1
                        if code in (2006, 2013):
                            result["lost"] = True
                    if code in (2006, 2013):
                        return
                except pymysql.err.MySQLError as e:
                    code = e.args[0] if e.args and isinstance(e.args[0], int) else 0
                    with lock:
                        result["errors"][code] = result["errors"].get(code, 0) + 1
            with lock:
                result["rounds"] += 1
        conn.close()

    workers = [threading.Thread(target=worker, args=(s,), daemon=True) for s in inflight_stmts.values() if s]
    for w in workers:
        w.start()
    for w in workers:
        w.join(seconds + 3 * lock_wait + 10)
    return result


def _trial_date(trial):
    for path in glob.glob(os.path.join(trial, "*_thread-*.sql")):
        with open(path, errors="replace") as f:
            for line in f:
                m = PSTRESS_LINE_RE.match(line)
                if m:
                    return m.group(1)[:10]
    return time.strftime("%Y-%m-%d")


def runner_statements(trial):
    """Successful statements of the runner's logs (not the checks: they only read)."""
    feat = os.path.join(trial, "features")
    paths = (sorted(glob.glob(os.path.join(feat, "thread-*.sql"))) + [os.path.join(feat, "setup.sql")]
             + sorted(glob.glob(os.path.join(feat, "trim-*.sql"))))
    date = _trial_date(trial)
    out = []
    for path in paths:
        if not os.path.exists(path):
            continue
        thread = "runner-" + os.path.basename(path)[:-4]
        second, pending = None, []      # older logs: statements of the current second

        def flush():
            n = len(pending)
            for i, st in enumerate(pending):
                st.t = second + (i + 1) * 1_000_000 // (n + 1)
                out.append(st)
            pending.clear()

        with open(path, errors="replace") as f:
            for line in f:
                line = line.rstrip("\n")
                if line.startswith("# time "):
                    if pending:
                        flush()
                    second = _epoch_us(f"{date}T{line[7:15]}")
                    continue
                if re.match(r"# ERROR (2013|2006):", line):
                    continue            # in flight when the server died: keep it
                if line.startswith("# ERROR") or line.startswith("# RUNNER ERROR"):
                    if pending:
                        pending.pop()
                    elif out and out[-1].thread == thread:
                        out.pop()
                    continue
                if not line or line.startswith("#"):
                    continue
                m = RUNNER_T_RE.match(line)
                if m:
                    out.append(Stmt(int(m.group(2)), thread, m.group(1)))
                elif second is not None:
                    pending.append(Stmt(0, thread, line.rstrip(";")))
        if pending:
            flush()
    return out


def select(stmts, table, until_us):
    """Statements up to `until_us` that matter for `table` (see the docstring)."""
    stmts = sorted((s for s in stmts if s.t <= until_us), key=lambda s: s.t)
    if table is None:           # a crash: every statement up to it
        return stmts
    name = re.compile(rf"(?<![\w`]){re.escape(table)}(?![\w`])", re.I)
    touching = {s.thread for s in stmts if name.search(s.sql)}
    out, prepared = [], {}      # (thread, statement name) -> its PREPARE was kept
    for s in stmts:
        m = PREPARE_RE.match(s.sql)
        if m:
            prepared[(s.thread, m.group(2).lower())] = bool(name.search(s.sql))
        m = EXECUTE_RE.match(s.sql)
        if m:
            if prepared.get((s.thread, m.group(2).lower())):
                out.append(s)
            continue
        if (name.search(s.sql) or SET_GLOBAL_RE.match(s.sql)
                or (s.thread in touching and (TXN_RE.match(s.sql) or THREAD_STMT_RE.match(s.sql)))):
            out.append(s)
    return out


def replay(socket, database, stmts, speed=1.0, lock_wait=5, log=None):
    """Run `stmts` with one connection per original thread, each statement at
    its original time (gaps divided by `speed`). Returns {"ok": n, "errors":
    {code: n}}; a statement that waits for a lock gives up after `lock_wait` s."""
    if not stmts:
        return {"ok": 0, "errors": {}}
    queues, workers, lock = {}, [], threading.Lock()
    result = {"ok": 0, "errors": {}, "samples": {}}   # samples: code -> (statement, message)

    def worker(q):
        conn = pymysql.connect(unix_socket=socket, user="root", database=database,
                               autocommit=True, charset="utf8mb4")
        with conn.cursor() as cur:
            cur.execute(f"SET SESSION lock_wait_timeout = {lock_wait}")
            cur.execute(f"SET SESSION innodb_lock_wait_timeout = {lock_wait}")
        while True:
            st = q.get()
            if st is None:
                break
            try:
                with conn.cursor() as cur:
                    cur.execute(st.sql)
                    cur.fetchall()
                with lock:
                    result["ok"] += 1
            except pymysql.err.MySQLError as e:
                code = e.args[0] if e.args and isinstance(e.args[0], int) else 0
                with lock:
                    result["errors"][code] = result["errors"].get(code, 0) + 1
                    result["samples"].setdefault(code, (st.sql[:200], str(e.args[-1])[:150]))
                if log:
                    log.write(f"# {st.thread} ERROR {code}: {st.sql[:150]}\n")
        conn.close()

    for th in sorted({s.thread for s in stmts}):
        q = queue.Queue()
        queues[th] = q
        w = threading.Thread(target=worker, args=(q,), daemon=True)
        w.start()
        workers.append(w)
    t0, start = stmts[0].t, time.monotonic()
    for st in stmts:
        wait = (st.t - t0) / 1e6 / speed - (time.monotonic() - start)
        if wait > 0:
            time.sleep(wait)
        if log:
            log.write(f"{st.thread}\t{st.t}\t{st.sql}\n")
        queues[st.thread].put(st)
    for q in queues.values():
        q.put(None)
    for w in workers:
        w.join()
    return result
