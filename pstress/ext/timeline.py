#!/usr/bin/env python3
"""What happened around a moment of a trial, from every log, in one list.

    python3 ext/timeline.py runs/896486/3 --failure 1            # before the 1st failed check
    python3 ext/timeline.py runs/896486/3 --failure 1 --writes   # only statements that change something
    python3 ext/timeline.py runs/896486/3 --table fx_vec128 --around 19:12:47 --before 5

Each line: local time (to the microsecond), thread, S/F, duration (pstress's
lines), the statement (long vectors shortened), and the error of a failed one.
Threads: pstress-N (pstress-ps; [fx:feature:line] marks a fed line),
runner-thread-N / setup / trim-<feature> (the framework's workers), and
check-<feature> (the checks). Failed checks show as "── FAILED".
"""
import argparse
import glob
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pstress_ext import history as H  # noqa: E402

WRITE_RE = re.compile(r"^(INSERT|REPLACE|UPDATE|DELETE|ALTER|CREATE|DROP|TRUNCATE|RENAME|OPTIMIZE|"
                      r"START TRANSACTION|BEGIN|COMMIT|ROLLBACK|SET GLOBAL|LOAD|IMPORT)\b", re.I)
VEC_RE = re.compile(r"((?:STRING_TO_|TO_)?VECTOR)\('\[([^\]]*)\]'\)", re.I)
HEX_RE = re.compile(r"x'([0-9a-f]{64,})'", re.I)
FED_TAG_RE = re.compile(r"\s*/\* fx:([A-Za-z0-9_\-]+:\d+)(?::\d+/\d+(?::try)?)? \*/\s*")


class Entry:
    __slots__ = ("t", "thread", "status", "dur", "sql", "error", "note")

    def __init__(self, t, thread, status, sql, dur=None, error="", note=""):
        self.t, self.thread, self.status, self.sql = t, thread, status, sql
        self.dur, self.error, self.note = dur, error, note


def pstress_entries(trial):
    out = []
    for path in sorted(glob.glob(os.path.join(trial, "*_thread-*.sql"))):
        thread = "pstress-" + path.rsplit("thread-", 1)[1][:-4]
        base, cands, rows = None, [], []
        with open(path, errors="replace") as f:
            for line in f:
                line = line.rstrip("\n")
                m = H.HEADER_RE.match(line)
                if m:
                    base = int(m.group(1))
                    continue
                if line.startswith("Error ") and rows:
                    rows[-1][4] = line[6:]
                    continue
                m = re.match(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d) (\d+)=>(\d+)ms\s+([SF]) (.*?)(?: rows:-?\d+)?$", line)
                if not m:
                    continue
                iso, off, dur, status, sql = m.groups()
                if base is None:
                    cands.append(H._epoch_us(iso) - int(off))
                rows.append([int(off), int(dur), status, sql, ""])
        if base is None:
            if not cands:
                continue
            base = H._estimate_start(cands)
        for off, dur, status, sql, err in rows:
            note = ""
            m = FED_TAG_RE.search(sql)
            if m:
                note, sql = f"[fx:{m.group(1)}]", FED_TAG_RE.sub(" ", sql).strip()
            out.append(Entry(base + off, thread, status, sql, dur, err, note))
    return out


def runner_entries(trial):
    feat = os.path.join(trial, "features")
    paths = (sorted(glob.glob(os.path.join(feat, "thread-*.sql"))) + [os.path.join(feat, "setup.sql")]
             + sorted(glob.glob(os.path.join(feat, "trim-*.sql"))) + sorted(glob.glob(os.path.join(feat, "checks-*.sql"))))
    date = H._trial_date(trial)
    out = []
    for path in paths:
        if not os.path.exists(path):
            continue
        name = os.path.basename(path)[:-4]
        thread = ("check-" + name[7:]) if name.startswith("checks-") else ("runner-" + name if name.startswith("thread-") else name)
        second, pending, last = None, [], None

        def flush():
            for i, e in enumerate(pending):
                e.t = second + (i + 1) * 1_000_000 // (len(pending) + 1)
                out.append(e)
            pending.clear()

        with open(path, errors="replace") as f:
            for line in f:
                line = line.rstrip("\n")
                if line.startswith("# time "):
                    if pending:
                        flush()
                    second = H._epoch_us(f"{date}T{line[7:15]}")
                elif line.startswith("# ERROR") or line.startswith("# RUNNER ERROR"):
                    if last is not None:
                        last.status, last.error = "F", line[2:].split(" ", 1)[1]
                elif line and not line.startswith("#"):
                    m = H.RUNNER_T_RE.match(line)
                    if m:
                        last = Entry(int(m.group(2)), thread, "S", m.group(1))
                        out.append(last)
                    elif second is not None:
                        last = Entry(0, thread, "S", line.rstrip(";"))
                        pending.append(last)
        if pending:
            flush()
    return out


def failures(trial):
    path = os.path.join(trial, "features", "FAILED")
    if not os.path.exists(path):
        return []
    out = []
    for line in open(path):
        r = json.loads(line)
        t = r.get("snapshot_us") or r.get("time_us") or H._epoch_us(r["time"].replace(" ", "T"))
        out.append((int(t), r))
    return out


def hms(us):
    return time.strftime("%H:%M:%S", time.localtime(us // 1_000_000)) + f".{us % 1_000_000:06d}"


def shorten(sql):
    sql = VEC_RE.sub(lambda m: f"{m.group(1)}('[…{m.group(2).count(',') + 1} values…]')"
                     if len(m.group(2)) > 40 else m.group(0), sql)
    return HEX_RE.sub(lambda m: f"x'…{len(m.group(1)) // 2} bytes…'", sql)


def parse_time(s, trial):
    if re.fullmatch(r"\d\d:\d\d:\d\d(\.\d+)?", s):
        hh, frac = (s.split(".") + [""])[:2]
        return H._epoch_us(f"{H._trial_date(trial)}T{hh}") + int((frac + "000000")[:6])
    raise SystemExit(f"--around: give HH:MM:SS[.ffffff], not {s!r}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("trial")
    p.add_argument("--failure", type=int, help="the Nth line of FAILED: its table, up to its check's snapshot")
    p.add_argument("--around", help="HH:MM:SS[.ffffff] of the trial")
    p.add_argument("--table", help="only statements naming this table (any thread)")
    p.add_argument("--before", type=float, default=2.0, help="seconds before the moment (default 2)")
    p.add_argument("--after", type=float, default=0.0, help="seconds after it (default 0)")
    p.add_argument("--writes", action="store_true", help="only statements that change data or schema, and transactions")
    p.add_argument("--errors", action="store_true", help="only failed statements")
    p.add_argument("--full", action="store_true", help="whole statements, vectors not shortened")
    a = p.parse_args()

    trial = a.trial.rstrip("/")
    fails = failures(trial)
    table, at = a.table, None
    if a.failure:
        if not 1 <= a.failure <= len(fails):
            sys.exit(f"{trial} has {len(fails)} failed check(s)")
        at, rec = fails[a.failure - 1]
        table = table or rec.get("table")
        print(f"FAILED {rec['feature']}.{rec['check']} at {hms(at)} (its snapshot): {rec['message']}")
    if a.around:
        at = parse_time(a.around, trial)
    entries = pstress_entries(trial) + runner_entries(trial)
    if at is None:
        at = max((e.t for e in entries), default=0)
    lo, hi = at - int(a.before * 1e6), at + int(a.after * 1e6)
    name = re.compile(rf"(?<![\w`]){re.escape(table)}(?![\w`])", re.I) if table else None
    shown = [e for e in entries if lo <= e.t <= hi
             and (not name or name.search(e.sql))
             and (not a.writes or WRITE_RE.match(e.sql))
             and (not a.errors or e.status == "F")]
    shown += [_FailMark(t, r) for t, r in fails if lo <= t <= hi]
    shown.sort(key=lambda e: e.t)
    width = 10_000 if a.full else 150
    for e in shown:
        if isinstance(e, _FailMark):
            print(f"{hms(e.t)}  {'check-' + e.r['feature']:<22} ── FAILED {e.r['check']}: {e.r['message'][:90]}")
            continue
        dur = f"{e.dur / 1000:7.1f} ms" if e.dur is not None else " " * 10
        sql = e.sql if a.full else shorten(e.sql)
        thread = f"{e.thread} {e.note}".strip()
        line = f"{hms(e.t)}  {thread:<22} {e.status} {dur}  {sql[:width]}"
        if e.error:
            line += f"   ← {e.error[:100]}"
        print(line)
    print(f"-- {len(shown)} lines, {hms(lo)} to {hms(hi)}" + (f", table {table}" if table else ""))


class _FailMark:
    def __init__(self, t, r):
        self.t, self.r = t, r


if __name__ == "__main__":
    main()
