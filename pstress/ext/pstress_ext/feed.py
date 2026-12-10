"""Statement feed: features with `run_in: pstress` do not run their statements
on the runner's own sessions. The runner fills their queries.sql blanks from
the live schema as usual, writes the concrete statements to a feed file every
few seconds, and pstress-ps (--grammar-file <feed> --grammar-file-reload 1)
runs them in its own threads, inside the transactions those threads have open,
with pstress's logging and replay.

Every fed statement carries a tag comment, /* fx:<feature>:<line> */, so its
result can be found again in pstress's thread logs and counted in summary.txt
like any other statement of the feature.

A line with several statements (SET @v ...; PREPARE ...; EXECUTE ...) needs
one session for all of them. It is written as one feed line with the steps
joined by STEP_MARKER; pstress-ps runs the steps in order on one connection
and stops at the first failure, except after a /*try*/ step, which is followed
by TRY_MARKER instead and may fail. Each step is tagged
/* fx:<feature>:<line>:<i>/<n> */ (a try step: <i>/<n>:try): every step counts
as a statement, and the line counts once, as OK when its last step succeeded.
"""

import glob
import os
import random
import re
import subprocess

from .schema import PSTRESS_PREFIX
from .template import split_statements, steps

TAG_RE = re.compile(r"/\* fx:([A-Za-z0-9_\-]+):(\d+)(?::(\d+)/(\d+)(:try)?)? \*/")
# pstress-ps --log-query-duration puts "<time> <start>=><duration>ms " (both
# in microseconds) before each logged statement
DURATION_RE = re.compile(r"^\S+ \d+=>\d+ms ")
# pstress-ps (grammar action) splits a line on this and runs the parts in order
STEP_MARKER = " /*fx:step*/ "
# ... and goes on to the next step even if the one before this marker failed
TRY_MARKER = " /*fx:try*/ "
# pstress's grammar action rewrites T1, T2, ... (table placeholders) anywhere in
# a line, so a fed statement must not contain them
PLACEHOLDER_RE = re.compile(r"T\d")
# statements that change a table's schema, and the table they change
SCHEMA_CHANGE_RES = [re.compile(p, re.I) for p in (
    r"^ALTER\s+TABLE\s+(\S+)",
    r"^CREATE\s+(?:\w+\s+)*INDEX\s+\S+\s+ON\s+(\S+)",
    r"^DROP\s+INDEX\s+\S+\s+ON\s+(\S+)",
    r"^(?:OPTIMIZE|TRUNCATE)\s+(?:NO_WRITE_TO_BINLOG\s+|LOCAL\s+)?TABLE\s+(\S+)",
    r"^RENAME\s+TABLE\s+(\S+)")]


def schema_change_tables(sql):
    """Tables whose schema the statement (each step of a multi-step line)
    changes: ALTER TABLE, CREATE/DROP INDEX, OPTIMIZE, TRUNCATE, RENAME."""
    out = set()
    for step, _ in steps(sql):
        for rx in SCHEMA_CHANGE_RES:
            m = rx.match(step.strip())
            if m:
                out.add(m.group(1).strip("`").lower())
                break
    return out


# automatic feed size: start here, stay within these bounds
FEED_START, FEED_MIN, FEED_MAX = 400, 100, 2000


class FedCounter:
    """Counts the fed lines pstress has run, by reading only what its thread
    logs gained since the last call (a line counts once, on its last step)."""

    def __init__(self, logdir):
        self.logdir = logdir
        self.offsets = {}

    def new_lines(self):
        n = 0
        for path in glob.glob(os.path.join(self.logdir, "*_thread-*.sql")):
            try:
                with open(path, "rb") as f:
                    f.seek(self.offsets.get(path, 0))
                    data = f.read()
            except OSError:
                continue
            end = data.rfind(b"\n") + 1          # only whole lines
            self.offsets[path] = self.offsets.get(path, 0) + end
            for line in data[:end].decode(errors="replace").splitlines():
                line = DURATION_RE.sub("", line, count=1)
                if not line.startswith((" S ", " F ")):
                    continue
                m = TAG_RE.search(line)
                if m and (m.group(3) is None or m.group(3) == m.group(4)):
                    n += 1
        return n


def next_size(current, ran):
    """Size of the next feed file from how many fed lines pstress ran while the
    last one was current: about that many, so pstress reaches most of a file
    before it is replaced (half-way smoothing, within FEED_MIN..FEED_MAX)."""
    if ran <= 0:
        return current
    return max(FEED_MIN, min(FEED_MAX, round((current + ran) / 2)))


def feeder(features, schema, stats, stop, feed_file, seed, every=2.0, lines=0, logdir=None):
    """Rewrite feed_file every `every` seconds with statements drawn by the w=
    weights of the features' queries.sql lines: `lines` per file, or, with
    lines=0, as many as pstress ran from the previous file (read from its
    thread logs in `logdir`), so the size follows the machine and the load.

    All lines of one file are filled from the same schema snapshot, so the
    same schema change (ADD INDEX fx_ft1 on tt_5) could appear several times
    and all but the first would fail. A file therefore holds at most one
    schema-changing statement per table; the next file, filled from a fresh
    snapshot, may change that table again. Lines with a /*try*/ step are
    exempt: their author made them work whatever state they find (/*try*/
    DROP x; ADD x), so any number of them may change one table."""
    # seed: "<seed>-<step>", so each trial (step) gets its own feed choices
    rng = random.Random(f"{seed}-feed")
    pool = [(f, t) for f in features for t in f.queries if t.eff > 0]
    if not pool:
        return
    weights = [t.eff for _, t in pool]
    tmp = feed_file + ".tmp"
    auto = not lines
    counter = FedCounter(logdir) if auto and logdir else None
    size = lines or FEED_START
    while not stop.is_set():
        if counter is not None:
            size = next_size(size, counter.new_lines())
        lines = size
        out = []
        changed = set()       # tables with a schema change in this file
        for feature, template in rng.choices(pool, weights, k=lines):
            sql = template.fill(rng, schema.tables(feature.table_prefix), feature.isolated,
                                  schema.tables(PSTRESS_PREFIX) if feature.pstress_tables else ())
            if sql is None:
                stats.skipped(feature.name)
                continue
            if PLACEHOLDER_RE.search(sql) or "\n" in sql:
                if PLACEHOLDER_RE.search(sql):
                    stats.dropped_placeholder(f"{feature.name}:{template.where.rsplit(':', 1)[1]}")
                stats.skipped(feature.name)
                continue
            tables = schema_change_tables(sql)
            if tables & changed and not template.tolerant:
                stats.skipped(feature.name)
                continue
            changed |= tables
            line_no = template.where.rsplit(":", 1)[1]
            if template.multi:
                parts = steps(sql)
                line = ""
                for i, (step, may_fail) in enumerate(parts, 1):
                    line += f"{step} /* fx:{feature.name}:{line_no}:{i}/{len(parts)}{':try' if may_fail else ''} */"
                    if i < len(parts):
                        line += TRY_MARKER if may_fail else STEP_MARKER
                out.append(line)
            else:
                out.append(f"{sql} /* fx:{feature.name}:{line_no} */")
        if out:
            with open(tmp, "w") as f:
                f.write("\n".join(out) + "\n")
            os.replace(tmp, feed_file)   # atomic: pstress never reads half a file
            stats.fed(len(out))
        stop.wait(every)


def error_patterns(codes, perror):
    """{code: compiled regex} matching the server's message for each code,
    built from `perror <code>` (e.g. "Table '%-.192s.%-.192s' doesn't exist")."""
    patterns = {}
    for code in codes:
        try:
            out = subprocess.run([perror, str(code)], capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        m = re.search(r"\): (.*)$", out.strip())
        if not m:
            continue
        parts = re.split(r"%[-.\d*]*l*[sducf]", m.group(1))
        patterns[code] = re.compile("^" + ".*".join(re.escape(p) for p in parts) + "$", re.S)
    return patterns


def count_from_pstress_logs(features, logdir, stats, patterns, folder_of):
    """Read pstress's thread logs and count each tagged statement for its
    feature: OK, expected error (message matches an expected code), or
    unexpected error (keyed by its message). Returns the number found."""
    from .feature import stats_name
    by_name = {f.name: f for f in features}
    # line number -> stats name ("<feature>/isolated" for isolated-table lines)
    line_name = {(f.name, t.where.rsplit(":", 1)[1]): stats_name(f, t) for f in features for t in f.queries}
    found = 0
    for path in glob.glob(os.path.join(logdir, "*_thread-*.sql")):
        pending = None   # (feature, where, sql) of a failed tagged statement
        with open(path, errors="replace") as log:
            for line in log:
                line = DURATION_RE.sub("", line, count=1)
                if pending is not None:
                    feature, where, sql, name, try_step = pending
                    pending = None
                    message = line[6:].strip() if line.startswith("Error ") else "(no message)"
                    code = next((c for c, rx in patterns.get(name, {}).items()
                                 if rx.match(message)), None)
                    if code is not None:
                        stats.expected(name, code)
                    else:
                        stats.unexpected(name, "msg " + re.sub(r"\d+", "#", message)[:50], sql, message)
                    if not try_step:
                        stats.line(name, where, False)
                if not line.startswith((" S ", " F ")):
                    continue
                m = TAG_RE.search(line)
                if not m or m.group(1) not in by_name:
                    continue
                found += 1
                feature = by_name[m.group(1)]
                name = line_name.get((feature.name, m.group(2)), feature.name)
                where = f"{folder_of(feature)}/queries.sql:{m.group(2)}"
                if line[1] == "S":
                    stats.ok(name)
                    if m.group(3) is None or m.group(3) == m.group(4):   # last step
                        stats.line(name, where, True)
                else:
                    # a failed try step that is not the line's last: the line goes on
                    try_step = bool(m.group(5)) and m.group(3) != m.group(4)
                    pending = (feature, where, line[3:].strip(), name, try_step)
        if pending is not None:   # failed statement on the last line
            feature, where, sql, name, try_step = pending
            stats.unexpected(name, "msg (none)", sql, "(no message)")
            if not try_step:
                stats.line(name, where, False)
    return found
