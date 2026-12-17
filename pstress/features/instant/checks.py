"""Result checks for the instant feature (EXPERIMENT).

added_columns_right: every instantly added column ci<N>_d<V> / cs<N>_d<V>
must, in every row, hold its default V (rows from before the column was
added read it from the instant metadata) or a value our writes link to V
(V + 1000*k, 'd<V>-k'); in fx_inst3, whose rows are never written after the
insert, exactly V. INFORMATION_SCHEMA must also give V as the default. One
consistent snapshot; a problem must persist in a second one.

index_equals_scan: a search through an index on an added column must return
the rows a full scan returns (the index was built from rows that may predate
the column).

check_table_ok: CHECK TABLE after many instant changes must say OK.
"""

import re
from collections import Counter

from pstress_ext.feature import check

MAX_ROWS = 20000
COL_RE = re.compile(r"^c([is])(\d+)_d(\d+)$")


def added_columns(ctx, table):
    """[(column, kind, V, default in INFORMATION_SCHEMA)]"""
    out = []
    for name, default in ctx.query(
            "SELECT column_name, column_default FROM information_schema.columns "
            f"WHERE table_schema = DATABASE() AND table_name = '{table}' ORDER BY ordinal_position"):
        m = COL_RE.match(str(name))
        if m:
            out.append((name, m.group(1), int(m.group(3)), default))
    return out


def bad_condition(name, kind, v, exact):
    if kind == "i":
        return f"NOT ({name} = {v})" if exact else f"NOT ({name} >= {v} AND MOD({name} - {v}, 1000) = 0)"
    return f"NOT ({name} = 'd{v}')" if exact else f"NOT ({name} = 'd{v}' OR {name} LIKE 'd{v}-%')"


def row_versions(ctx, table):
    v = ctx.query("SELECT total_row_versions FROM information_schema.innodb_tables "
                  f"WHERE name = CONCAT(DATABASE(), '/{table}')")
    return v[0][0] if v else None


def read_bad(ctx, table):
    """(columns, {column: (bad rows, examples)}) in one snapshot."""
    exact = table == "fx_inst3"
    with ctx.consistent():
        cols = added_columns(ctx, table)
        if not cols:
            ctx.no_verdict(f"{table} has no added column now")
        if ctx.value(f"SELECT COUNT(*) FROM {table}") > MAX_ROWS:
            ctx.no_verdict("table too big")
        bad = {}
        for name, kind, v, _ in cols:
            cond = bad_condition(name, kind, v, exact)
            n = ctx.value(f"SELECT COUNT(*) FROM {table} WHERE {cond}")
            if n:
                ex = ctx.query(f"SELECT id, {name} FROM {table} WHERE {cond} ORDER BY id LIMIT 5")
                bad[name] = (n, [(r[0], str(r[1])) for r in ex], cond)
        if added_columns(ctx, table) != cols:
            ctx.no_verdict("the columns changed during the check")
    return cols, bad


@check(every=5)
def added_columns_right(ctx):
    tables = [t.name for t in ctx.tables()]
    if not tables:
        ctx.no_verdict("no table")
    table = ctx.rng.choice(tables)
    cols, first = read_bad(ctx, table)
    wrong_default = [(c, v, d) for c, _, v, d in cols
                     if str(d).strip("'") != (str(v) if c.startswith("ci") else f"d{v}")]
    if wrong_default:
        c, v, d = wrong_default[0]
        ctx.fail(f"{table}.{c}: INFORMATION_SCHEMA gives the default {d!r}, the column was added with {v}",
                 table=table, column=c, row_versions=row_versions(ctx, table))
        return
    if not first:
        return
    cols2, second = read_bad(ctx, table)
    persists = {c: x for c, x in second.items() if c in first and first[c][0] == x[0]}
    if not persists:
        ctx.no_verdict("the difference did not persist")
    c, (n, examples, cond) = sorted(persists.items())[0]
    ctx.fail(f"{table}.{c}: {n} row(s) hold a value that is neither the column's default nor one written to it, in two snapshots",
             table=table, column=c, rows=n, examples=examples, row_versions=row_versions(ctx, table),
             columns=[x[0] for x in cols2],
             repro=dict(table=table, query=f"SELECT id, {c} FROM {table} WHERE {cond} ORDER BY id",
                        expect=f"SELECT id, {c} FROM {table} WHERE FALSE"))


def indexes_on_added(ctx):
    names = [t.name for t in ctx.tables()]
    if not names:
        return []
    rows = ctx.query(
        "SELECT table_name, index_name, column_name FROM information_schema.statistics "
        "WHERE table_schema = DATABASE() AND seq_in_index = 1 AND table_name IN ("
        + ", ".join(f"'{n}'" for n in names) + ")")
    return [(t, i, c) for t, i, c in rows if c and COL_RE.match(c)]


def search_both(ctx, table, index, where):
    with ctx.consistent():
        plan = ctx.value(f"EXPLAIN FORMAT=TREE SELECT id FROM {table} FORCE INDEX ({index}) WHERE {where}")
        if f" using {index}" not in str(plan or ""):
            ctx.no_verdict(f"the optimizer did not use index {index}")
        a = Counter(r[0] for r in ctx.query(f"SELECT id FROM {table} FORCE INDEX ({index}) WHERE {where}"))
        b = Counter(r[0] for r in ctx.query(f"SELECT id FROM {table} IGNORE INDEX ({index}) WHERE {where}"))
    return {k: a[k] - b[k] for k in set(a) | set(b) if a[k] != b[k]}


@check(every=10)
def index_equals_scan(ctx):
    found = indexes_on_added(ctx)
    if not found:
        ctx.no_verdict("no index on an added column")
    table, index, col = ctx.rng.choice(found)
    m = COL_RE.match(col)
    # the default itself (old rows) most of the time, else a written value
    v = int(m.group(3))
    if m.group(1) == "i":
        value = str(v if ctx.rng.random() < 0.7 else v + 1000 * ctx.rng.randint(1, 9))
    else:
        value = f"'d{v}'" if ctx.rng.random() < 0.7 else f"'d{v}-{ctx.rng.randint(1, 9)}'"
    where = f"{col} = {value}"
    first = search_both(ctx, table, index, where)
    if not first:
        return
    second = search_both(ctx, table, index, where)
    persists = {k: n for k, n in first.items() if second.get(k) == n}
    if not persists:
        ctx.no_verdict("the difference did not persist")
    ctx.fail(f"index {index} on added column {col} and a scan disagree on {len(persists)} row(s), in two snapshots",
             table=table, index=index, where=where, row_versions=row_versions(ctx, table),
             index_minus_scan={str(k): n for k, n in list(persists.items())[:10]},
             repro=dict(table=table,
                        query=f"SELECT id FROM {table} FORCE INDEX ({index}) WHERE {where} ORDER BY id",
                        expect=f"SELECT id FROM {table} IGNORE INDEX ({index}) WHERE {where} ORDER BY id"))


@check(every=30)
def check_table_ok(ctx):
    tables = [t.name for t in ctx.tables()]
    if not tables:
        ctx.no_verdict("no table")
    table = ctx.rng.choice(tables)
    bad = ctx.check_table(table)
    if bad:
        ctx.fail("CHECK TABLE reports a problem after instant DDL",
                 table=table, row_versions=row_versions(ctx, table), result=" | ".join(bad)[:500])
