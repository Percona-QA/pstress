"""Result checks for the json_mvi feature (EXPERIMENT).

index_equals_scan: a search through a multi-valued index must return exactly
the rows a full scan returns. One table, one index, one predicate (MEMBER OF,
JSON_CONTAINS or JSON_OVERLAPS on the index's path; for a composite index
also "n = x" on its leading columns, from a random row), run twice in one
consistent snapshot: FORCE INDEX (EXPLAIN must show the index is used, else
no verdict) and IGNORE INDEX. A multi-valued index is an ordinary InnoDB
secondary index, so both reads see the same snapshot: any difference, rows
missing or a row returned twice, is a wrong result. It is confirmed in a
second snapshot before it is reported. COUNT(*) through the index must
match the scan's row count too. A failure that fits a known server issue
(MySQL #118299, #104325, the unreported scalar JSON_CONTAINS case) says so
in known_bug.

check_table_ok: CHECK TABLE on a table with a multi-valued index must say OK.
"""

import json
import re
from collections import Counter

from pstress_ext.feature import check

MAX_ROWS = 20000
# EXPRESSION of a multi-valued key part, e.g.
#   cast(json_extract(`doc`,_utf8mb4'$.tags') as unsigned array)
#   cast(json_extract(`doc`,_utf8mb4\'$.names\') as char(20) array)
EXPR_RE = re.compile(r"cast\(json_extract\(`(\w+)`,\s*_\w+\\?'(\$\.\w+)\\?'\)\s+as\s+(unsigned|char\(\d+\))\s+array\)", re.I)


def mv_indexes(ctx):
    """[(table, index, column, path, kind, leading)] for every multi-valued index
    of the feature's tables. leading: the plain columns before the multi-valued
    key part (a composite index such as (n, (CAST(... AS UNSIGNED ARRAY))))."""
    names = [t.name for t in ctx.tables()]
    if not names:
        return []
    rows = ctx.query(
        "SELECT table_name, index_name, seq_in_index, column_name, expression "
        "FROM information_schema.statistics WHERE table_schema = DATABASE() AND table_name IN ("
        + ", ".join(f"'{n}'" for n in names) + ") ORDER BY table_name, index_name, seq_in_index")
    parts = {}
    for table, index, seq, col, expr in rows:
        parts.setdefault((table, index), []).append((col, expr))
    out = []
    for (table, index), keyparts in parts.items():
        leading = []
        for col, expr in keyparts:
            m = EXPR_RE.search(str(expr or ""))
            if m:
                kind = "unsigned" if m.group(3).lower() == "unsigned" else "char"
                out.append((table, index, m.group(1), m.group(2), kind, tuple(leading)))
                break
            if col is None:
                break  # some other expression before it: not one we can search
            leading.append(col)
    return out


def leading_condition(ctx, table, leading):
    """'n = 7 AND ' for the plain columns before the multi-valued key part,
    with values from a random existing row, so the composite index can be used."""
    if not leading:
        return ""
    cols = ", ".join(leading)
    row = ctx.query(f"SELECT {cols} FROM {table} ORDER BY RAND({ctx.rng.randint(1, 10**6)}) LIMIT 1")
    if not row:
        return ""
    conds = []
    for col, val in zip(leading, row[0]):
        if val is None:
            conds.append(f"{col} IS NULL")
        elif isinstance(val, (int, float)):
            conds.append(f"{col} = {val}")
        else:
            conds.append(f"{col} = '" + str(val).replace("\\", "\\\\").replace("'", "''") + "'")
    return " AND ".join(conds) + " AND "


def predicate(ctx, column, path, kind):
    rng = ctx.rng
    target = f"{column}->'{path}'"
    if kind == "char":
        return f"'{rng.choice(['fox', 'dog', 'owl', 'sky', 'red', 'sun', 'cup', 'box', 'Fox', 'tree'])}' MEMBER OF ({target})"
    values = [rng.randint(0, 30) for _ in range(rng.randint(1, 3))]
    form = rng.random()
    if form < 0.5:
        return f"{values[0]} MEMBER OF ({target})"
    func = "JSON_CONTAINS" if form < 0.75 else "JSON_OVERLAPS"
    return f"{func}({target}, CAST('[{', '.join(map(str, values))}]' AS JSON))"


def read_both(ctx, table, index, where):
    """(rows in table, ids via the index, ids via a scan, COUNT(*) via the index)
    in one snapshot."""
    with ctx.consistent():
        rows = ctx.value(f"SELECT COUNT(*) FROM {table}")
        if rows > MAX_ROWS:
            ctx.no_verdict("table too big")
        plan = ctx.value(f"EXPLAIN FORMAT=TREE SELECT id FROM {table} FORCE INDEX ({index}) WHERE {where}")
        if f" using {index}" not in str(plan or ""):
            ctx.no_verdict(f"the optimizer did not use index {index}")
        via_index = Counter(r[0] for r in ctx.query(
            f"SELECT id FROM {table} FORCE INDEX ({index}) WHERE {where}"))
        via_scan = Counter(r[0] for r in ctx.query(
            f"SELECT id FROM {table} IGNORE INDEX ({index}) WHERE {where}"))
        # COUNT(*) takes its own path through the index (MySQL Bug #104898,
        # fixed in 8.0.29, over-counted it)
        count_index = ctx.value(f"SELECT COUNT(*) FROM {table} FORCE INDEX ({index}) WHERE {where}")
    return rows, via_index, via_scan, count_index


def differences(a, b):
    return {k: a[k] - b[k] for k in set(a) | set(b) if a[k] != b[k]}


def known_bug(ctx, table, column, path, where, persists):
    """Name a known server issue when every differing row fits it, else None."""
    ids = [k for k in persists][:50]
    if not ids:
        return None
    docs = {r[0]: r[1] for r in ctx.query(
        f"SELECT id, {column}->'{path}' FROM {table} WHERE id IN ({', '.join(map(str, ids))})")}
    values = []
    for k in ids:
        raw = docs.get(k)
        try:
            values.append(json.loads(raw) if isinstance(raw, (str, bytes)) else raw)
        except ValueError:
            return None
    missing = all(persists[k] < 0 for k in ids)
    extra = all(persists[k] > 0 for k in ids)
    if missing and all(v == [] for v in values):
        return "MySQL Bug #118299 (composite multi-valued index misses rows whose array is [])"
    if extra and all(isinstance(v, list) and any(isinstance(e, str) for e in v) for v in values):
        return "MySQL Bug #104325 (the index matches a number stored as a JSON string)"
    if extra and "JSON_CONTAINS" in where and all(not isinstance(v, (list, dict)) and v is not None for v in values):
        return "not reported yet: JSON_CONTAINS matches a scalar through the index (draft bug_draft_mvi_json_contains_scalar.md)"
    return None


@check(every=5)
def index_equals_scan(ctx):
    found = mv_indexes(ctx)
    if not found:
        ctx.no_verdict("no table has a multi-valued index")
    table, index, column, path, kind, leading = ctx.rng.choice(found)
    prefix = leading_condition(ctx, table, leading)
    if prefix and ctx.rng.random() < 0.25:
        # the leading columns alone (n = x): a composite multi-valued index
        # must still return every row with that n, whatever its array holds
        # (MySQL Bug #118299: rows whose array is [] are missed)
        where = prefix[:-len(" AND ")]
    else:
        where = prefix + predicate(ctx, column, path, kind)
    rows, via_index, via_scan, count_index = read_both(ctx, table, index, where)
    first = differences(via_index, via_scan)
    count_off = count_index != sum(via_scan.values())
    if not first and not count_off:
        return
    rows2, via_index2, via_scan2, count_index2 = read_both(ctx, table, index, where)
    if first:
        second = differences(via_index2, via_scan2)
        persists = {k: n for k, n in first.items() if second.get(k) == n}
        if not persists:
            ctx.no_verdict("the difference did not persist")
        known = known_bug(ctx, table, column, path, where, persists)
        q_index = f"SELECT id FROM {table} FORCE INDEX ({index}) WHERE {where} ORDER BY id"
        q_scan = f"SELECT id FROM {table} IGNORE INDEX ({index}) WHERE {where} ORDER BY id"
        ctx.fail(f"multi-valued index {index} and a scan disagree on {len(persists)} row(s), in two snapshots",
                 table=table, index=index, path=path, kind=kind, where=where, table_rows=rows2,
                 index_minus_scan={str(k): n for k, n in list(persists.items())[:10]},
                 **({"known_bug": known} if known else {}),
                 repro=dict(table=table, query=q_index, expect=q_scan))
        return
    # the rows agree; COUNT(*) through the index does not
    scan_count2 = sum(via_scan2.values())
    if count_index2 == scan_count2 or differences(via_index2, via_scan2):
        ctx.no_verdict("the COUNT(*) difference did not persist")
    ctx.fail(f"COUNT(*) through multi-valued index {index} is {count_index2}, a scan finds {scan_count2} rows, in two snapshots",
             table=table, index=index, path=path, kind=kind, where=where, table_rows=rows2,
             count_index=count_index2, count_scan=scan_count2,
             repro=dict(table=table,
                        query=f"SELECT COUNT(*) FROM {table} FORCE INDEX ({index}) WHERE {where}",
                        expect=f"SELECT COUNT(*) FROM {table} IGNORE INDEX ({index}) WHERE {where}"))


@check(every=30)
def check_table_ok(ctx):
    found = mv_indexes(ctx)
    if not found:
        ctx.no_verdict("no table has a multi-valued index")
    table, index = ctx.rng.choice(found)[:2]
    bad = ctx.check_table(table)
    if bad:
        ctx.fail("CHECK TABLE reports a problem on a table with a multi-valued index",
                 table=table, index=index, result=" | ".join(bad)[:500])
