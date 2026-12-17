"""Repro files for failed checks: a short SQL file that rebuilds the table and
runs the failing query, verified by running it, and shrinkable.

A check asks for one by passing repro= to ctx.fail():

    with ctx.consistent():                       # the check's own snapshot
        ...
        if got != rows:
            ctx.fail("the index returned 179 of 377 rows", table=t.name,
                     repro=dict(table=t.name,
                                query="SELECT COUNT(*) FROM (SELECT ... FORCE INDEX (vk) ...) x",
                                expect=f"SELECT COUNT(*) FROM {t.name}",
                                session=["SET SESSION innodb_hnsw_ef_search = 100000"]))

Inside ctx.consistent() the rows are read in the same snapshot the check
judged; outside it, in a new snapshot just after the failure. `query` and
`expect` must return the same rows on a healthy server (numbers within a small
tolerance). The file is plain SQL for the mysql client:

    -- header: check, trial, failure, verdict, where the rows come from
    CREATE DATABASE IF NOT EXISTS fx_repro; USE fx_repro; DROP TABLE IF EXISTS t;
    CREATE TABLE ...                 (SHOW CREATE TABLE, foreign keys left out)
    INSERT ... VALUES ...            (every row, primary key order, exact bytes)
    SET SESSION ...
    -- query:
    SELECT ...
    -- expect (must return the same):
    SELECT ...

Check a file on any server:   python3 ext/repro.py <file> --socket <socket>
Make it smaller:              python3 ext/repro.py <file> --socket <socket> --shrink
"""

import os
import re
import time

import pymysql
import pymysql.converters

from . import db as _db   # noqa: F401  (registers the VECTOR type as bytes)

REPRO_DB = "fx_repro"
MAX_ROWS = 20000           # a bigger table is not written out
ROWS_PER_INSERT = 100
FK_RE = re.compile(r",\n\s*CONSTRAINT `[^`]+` FOREIGN KEY [^\n]*", re.I)
TABLESPACE_RE = re.compile(r"\s*/\*!50100 TABLESPACE `[^`]+` \*/|\s*TABLESPACE[= ]`[^`]+`", re.I)
QUERY_MARK = "-- query:"
EXPECT_MARK = "-- expect (must return the same):"
INSERT_RE = re.compile(r"^INSERT INTO (\S+) \((.*?)\) VALUES (.*);$", re.S)


def connect(socket, database=None):
    return pymysql.connect(unix_socket=socket, user="root", database=database,
                           autocommit=True, connect_timeout=5, charset="utf8mb4")


def _run(conn, sql):
    with conn.cursor() as cur:
        cur.execute(sql)
        return list(cur.fetchall())


def literal(value):
    """SQL literal of a value read from the server, exact for bytes."""
    if value is None:
        return "NULL"
    if isinstance(value, (bytes, bytearray)):
        return "x'" + bytes(value).hex() + "'"     # exact: vectors, blobs, binary
    return pymysql.converters.escape_item(value, "utf8mb4")


# ---------------------------------------------------------------- reading
class Parts:
    """A repro file, taken apart: what the shrinker changes and render() joins."""

    def __init__(self, header, table, create, cols, rows, session, query, expect):
        self.header = list(header)      # comment lines, without "-- "
        self.table = table
        self.create = create            # CREATE TABLE ... (one line, no ";")
        self.cols = list(cols)          # quoted column names of the INSERTs
        self.rows = list(rows)          # each a list of SQL literals
        self.session = list(session)
        self.query = query
        self.expect = expect

    def copy(self, **changes):
        p = Parts(self.header, self.table, self.create, self.cols, self.rows,
                  self.session, self.query, self.expect)
        for k, v in changes.items():
            setattr(p, k, v)
        return p


def read_table(run, database, table):
    """(CREATE TABLE text, columns, rows as literals) of `table`, read with
    run(sql) -> rows, in whatever transaction run's session is in. None if
    the table is bigger than MAX_ROWS."""
    ddl = run(f"SHOW CREATE TABLE {table}")[0][1]
    cols = [r[0] for r in run(
        "SELECT column_name FROM information_schema.columns "
        f"WHERE table_schema = '{database}' AND table_name = '{table}' "
        "AND extra NOT LIKE '%GENERATED%' ORDER BY ordinal_position")]
    pk = [r[0] for r in run(
        "SELECT column_name FROM information_schema.statistics "
        f"WHERE table_schema = '{database}' AND table_name = '{table}' "
        "AND index_name = 'PRIMARY' ORDER BY seq_in_index")]
    if run(f"SELECT COUNT(*) FROM {table}")[0][0] > MAX_ROWS:
        return None
    col_list = ", ".join(f"`{c}`" for c in cols)
    order = (" ORDER BY " + ", ".join(f"`{c}`" for c in pk)) if pk else ""
    rows = [[literal(v) for v in r] for r in run(f"SELECT {col_list} FROM {table}{order}")]
    ddl = TABLESPACE_RE.sub("", FK_RE.sub("", ddl))
    return " ".join(ddl.split("\n")), [f"`{c}`" for c in cols], rows


def snapshot(socket, database, table):
    """read_table() in a new snapshot on a new connection, or None."""
    conn = connect(socket, database)
    try:
        _run(conn, "SET SESSION transaction_isolation = 'REPEATABLE-READ'")   # else no snapshot
        _run(conn, "START TRANSACTION WITH CONSISTENT SNAPSHOT")
        got = read_table(lambda s: _run(conn, s), database, table)
        _run(conn, "COMMIT")
        return got
    except pymysql.err.MySQLError:
        return None
    finally:
        conn.close()


# ---------------------------------------------------------------- the file
def render(p):
    out = [f"-- {h}" for h in p.header]
    out += [f"-- {len(p.rows)} rows, {len(p.cols)} columns, inserted in primary key order; "
            "foreign keys left out", "",
            f"CREATE DATABASE IF NOT EXISTS {REPRO_DB};", f"USE {REPRO_DB};",
            f"DROP TABLE IF EXISTS {p.table};", p.create + ";"]
    col_list = ", ".join(p.cols)
    for i in range(0, len(p.rows), ROWS_PER_INSERT):
        values = ", ".join("(" + ", ".join(r) + ")" for r in p.rows[i:i + ROWS_PER_INSERT])
        out.append(f"INSERT INTO {p.table} ({col_list}) VALUES {values};")
    out += [s.rstrip(";") + ";" for s in p.session]
    out += [QUERY_MARK, p.query.rstrip(";") + ";", EXPECT_MARK, p.expect.rstrip(";") + ";", ""]
    return "\n".join(out)


def _split_top(text, sep=","):
    """Split on `sep` outside quotes and parentheses (backslash escapes and
    doubled quotes inside '...' are understood)."""
    out, cur, depth, quote, i = [], [], 0, None, 0
    while i < len(text):
        ch = text[i]
        if quote:
            cur.append(ch)
            if ch == "\\" and i + 1 < len(text):
                cur.append(text[i + 1])
                i += 1
            elif ch == quote:
                if i + 1 < len(text) and text[i + 1] == quote:
                    cur.append(text[i + 1])
                    i += 1
                else:
                    quote = None
        elif ch in "'\"":
            quote = ch
            cur.append(ch)
        elif ch == "(":
            depth += 1
            cur.append(ch)
        elif ch == ")":
            depth -= 1
            cur.append(ch)
        elif ch == sep and depth == 0:
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
        i += 1
    if "".join(cur).strip():
        out.append("".join(cur).strip())
    return out


def parse_parts(text):
    """Parts of a repro file written by render()."""
    header, session, rows, cols = [], [], [], []
    table = create = query = expect = want = None
    started = False
    for line in text.split("\n"):
        s = line.strip()
        if s == QUERY_MARK:
            want = "query"
        elif s == EXPECT_MARK:
            want = "expect"
        elif s.startswith("--"):
            if not started and not re.match(r"-- \d+ rows, ", s):
                header.append(s[3:])
        elif not s:
            continue
        elif want == "query":
            query, want = s.rstrip(";"), None
        elif want == "expect":
            expect, want = s.rstrip(";"), None
        else:
            started = True
            u = s.upper()
            if u.startswith("DROP TABLE IF EXISTS "):
                table = s.rstrip(";").split()[-1]
            elif u.startswith("CREATE TABLE"):
                create = s.rstrip(";")
            elif u.startswith("INSERT INTO"):
                m = INSERT_RE.match(s)
                cols = [c.strip() for c in m.group(2).split(",")]
                rows += [_split_top(t.strip()[1:-1]) for t in _split_top(m.group(3))]
            elif u.startswith("SET "):
                session.append(s.rstrip(";"))
    return Parts(header, table, create, cols, rows, session, query, expect)


def parse(text):
    """(setup statements, query, expect) of a repro file."""
    setup, query, expect, want = [], None, None, None
    for line in text.split("\n"):
        s = line.strip()
        if s == QUERY_MARK:
            want = "query"
        elif s == EXPECT_MARK:
            want = "expect"
        elif not s or s.startswith("--"):
            continue
        elif want == "query":
            query, want = s.rstrip(";"), None
        elif want == "expect":
            expect, want = s.rstrip(";"), None
        else:
            setup.append(s.rstrip(";"))
    return setup, query, expect


# ---------------------------------------------------------------- verifying
def same(a, b):
    """Rows equal, numbers within a small relative tolerance."""
    if len(a) != len(b):
        return False
    for ra, rb in zip(a, b):
        if len(ra) != len(rb):
            return False
        for x, y in zip(ra, rb):
            if isinstance(x, (int, float)) or isinstance(y, (int, float)) or type(x).__name__ == "Decimal":
                try:
                    fx, fy = float(x), float(y)
                except (TypeError, ValueError):
                    return False
                if abs(fx - fy) > 1e-5 * max(1.0, abs(fy)):
                    return False
            elif x != y:
                return False
    return True


def verify(socket, text, runs=3, stop_at_first=False):
    """Load the file `runs` times (a fresh table each time, so an index is
    rebuilt each time) and compare query with expect.
    Returns (times it failed, runs done, last detail)."""
    setup, query, expect = parse(text)
    failed, done, detail = 0, 0, ""
    conn = connect(socket)
    try:
        for _ in range(runs):
            try:
                for s in setup:
                    _run(conn, s)
                got, want = _run(conn, query), _run(conn, expect)
            except pymysql.err.MySQLError as e:
                detail = f"error {e.args[0]}: {e.args[1] if len(e.args) > 1 else e}"[:200]
                break
            done += 1
            if not same(got, want):
                failed += 1
                detail = f"query returned {_short(got)}, expect returned {_short(want)}"
                if stop_at_first:
                    break
    finally:
        drop = next((s for s in setup if s.upper().startswith("DROP TABLE IF EXISTS ")), None)
        if drop:
            try:
                _run(conn, drop)       # leave nothing behind on the server
            except pymysql.err.MySQLError:
                pass
        conn.close()
    return failed, done, detail


def _short(rows):
    s = str([tuple(round(v, 4) if isinstance(v, float) else v for v in r) for r in rows])
    return s if len(s) <= 120 else s[:117] + "..."


def verdict(failed, done, detail):
    if done == 0:
        return f"NOT VERIFIED ({detail})"
    if failed:
        return f"REPRODUCES ({failed} of {done} loads): {detail}"
    return f"does not reproduce from a snapshot (0 of {done} loads); the history leading to the failure may matter"


# ---------------------------------------------------------------- writing
def write(out_dir, feature, check, header, table, query, expect, session, socket, database,
          read=None):
    """Write and verify one repro; returns (path, reproduced: bool or None).
    `read`: (create, cols, rows) already read in the check's own snapshot;
    None: read now, in a new snapshot."""
    where = "rows read in the check's own snapshot"
    if read is None:
        read = snapshot(socket, database, table)
        where = "rows read just after the failure, in a new snapshot"
    if read is None:
        return None, None
    create, cols, rows = read
    p = Parts(list(header) + [where], table, create, cols, rows, session, query, expect)
    failed, done, detail = verify(socket, render(p))
    p.header.insert(len(header), "verified on the trial's server: " + verdict(failed, done, detail))
    os.makedirs(out_dir, exist_ok=True)
    n = 1
    while os.path.exists(os.path.join(out_dir, f"{feature}.{check}.{n}.sql")):
        n += 1
    path = os.path.join(out_dir, f"{feature}.{check}.{n}.sql")
    with open(path, "w") as f:
        f.write(render(p))
    return path, (bool(failed) if done else None)


# ---------------------------------------------------------------- shrinking
def _named_in(name, *texts):
    bare = name.strip("`")
    return any(re.search(rf"(?<![\w`]){re.escape(bare)}(?![\w`])", t or "") for t in texts)


INDEX_LINE_RE = re.compile(r",\s*((?:UNIQUE |FULLTEXT |SPATIAL |VECTOR )?KEY `([^`]+)` \((?:[^()]|\([^()]*\))*\)"
                           r"(?: USING `?\w+`?(?: \([^)]*\))?)?(?: /\*!\d+ [^*]*\*/)?(?: COMMENT '[^']*')?)")


def shrink(socket, p, budget=120.0, log=print):
    """Make `p` (Parts) smaller while it still fails: drop rows (delta
    debugging), then secondary indexes and columns the query does not name.
    A change is kept if the failure shows in at least 1 of 3 loads.
    Returns (smaller Parts, number of loads tried)."""
    deadline = time.monotonic() + budget
    tries = [0]

    def fails(q):
        tries[0] += 1
        failed, done, _ = verify(socket, render(q), runs=3, stop_at_first=True)
        return failed > 0

    if not fails(p):
        log("the file does not reproduce here; nothing to shrink")
        return p, tries[0]

    def shrink_rows(p):
        rows, n = p.rows, 2
        while len(rows) >= 2 and time.monotonic() < deadline:
            size = -(-len(rows) // n)
            for i in range(0, len(rows), size):
                if time.monotonic() >= deadline:
                    break
                rest = rows[:i] + rows[i + size:]
                if rest and fails(p.copy(rows=rest)):
                    rows, n = rest, max(n - 1, 2)
                    log(f"  rows: {len(rows)}")
                    break
            else:
                if n >= len(rows):
                    break
                n = min(len(rows), n * 2)
        return p.copy(rows=rows)

    p = shrink_rows(p)
    # secondary indexes the query and expect do not name
    for m in list(INDEX_LINE_RE.finditer(p.create)):
        if time.monotonic() >= deadline:
            break
        if _named_in(m.group(2), p.query, p.expect):
            continue
        smaller = p.create.replace(m.group(0), "", 1)
        if smaller != p.create and fails(p.copy(create=smaller)):
            p = p.copy(create=smaller)
            log(f"  index {m.group(2)} removed")
    # columns the query and expect do not name (the CREATE TABLE line loses it too)
    for i in range(len(p.cols) - 1, -1, -1):
        if time.monotonic() >= deadline:
            break
        col = p.cols[i]
        if _named_in(col, p.query, p.expect):
            continue
        m = re.search(rf"\s*{re.escape(col)} [^,]*(?:\([^)]*\)[^,]*)*,", p.create)
        if not m:
            continue
        q = p.copy(create=p.create.replace(m.group(0), "", 1),
                   cols=p.cols[:i] + p.cols[i + 1:], rows=[r[:i] + r[i + 1:] for r in p.rows])
        if fails(q):
            p = q
            log(f"  column {col} removed")
    if time.monotonic() < deadline:
        p = shrink_rows(p)          # fewer columns may let more rows go
    return p, tries[0]
