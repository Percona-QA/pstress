"""Result checks for the gcol feature (EXPERIMENT).

index_equals_scan: a search through an index whose first key part is a
generated column or an expression must return the rows a full scan returns.
The condition is "<key part> = <value of a random row>" (or IS NULL, or a
range), run with FORCE INDEX (EXPLAIN must show the index, else no verdict)
and IGNORE INDEX in one consistent snapshot; confirmed in a second snapshot.

generated_values_right: every generated column must hold the value of its
expression computed again from the base columns. The stored value is read
through the column's index when it has one (a covering index scan, so a
VIRTUAL column's value comes from the index, not from computing it again),
else from the row (STORED). One snapshot; confirmed in a second one.

check_table_ok: CHECK TABLE on a table with generated columns must say OK.

With pstress_tables: true the checks also judge pstress's tables (tt_N): their
own generated columns, pstress's indexes on them, and the fx_ indexes our lines
add there. Each check picks the feature's own tables or pstress's, half and
half. Rows are named by id on our tables, by the primary key on pstress's
(by all base columns when a pstress table has none).
Strings are compared without trailing spaces (a CHAR column drops them).
"""

from collections import Counter

from pstress_ext.feature import check

MAX_ROWS = 20000


def all_tables(ctx):
    """{name: Table} of the feature's own tables and pstress's."""
    return {t.name: t for t in list(ctx.tables()) + list(ctx.pstress_tables())}


def table_names(ctx):
    return list(all_tables(ctx))


def pick(ctx, items, name_of=lambda x: x):
    """One of items: from our own tables or pstress's (tt_), half and half."""
    groups = [g for g in ([x for x in items if not name_of(x).startswith("tt_")],
                          [x for x in items if name_of(x).startswith("tt_")]) if g]
    return ctx.rng.choice(ctx.rng.choice(groups))


def row_key(ctx, table):
    """id on our tables, the primary key on pstress's (no verdict without one)."""
    t = all_tables(ctx).get(table)
    if t is None:
        ctx.no_verdict(f"{table} is gone")
    if "id" in t.columns:
        return "id"
    if t.pk:
        return ", ".join(f"`{c}`" for c in t.pk)
    # no primary key (some of pstress's tables): name a row by all its base
    # columns; equal rows then count as one value seen n times (Counter)
    base = [f"`{c}`" for c in t.columns if c not in t.generated]
    if not base:
        ctx.no_verdict(f"{table} has no base column")
    return ", ".join(base)


def norm(v):
    if isinstance(v, bytes):
        v = v.decode("utf8", "replace")
    return v.rstrip(" ") if isinstance(v, str) else str(v)


def generated_columns(ctx):
    """[(table, column, expression, VIRTUAL|STORED)]"""
    names = table_names(ctx)
    if not names:
        return []
    rows = ctx.query(
        "SELECT table_name, column_name, generation_expression, extra FROM information_schema.columns "
        "WHERE table_schema = DATABASE() AND generation_expression <> '' AND table_name IN ("
        + ", ".join(f"'{n}'" for n in names) + ")")
    out = []
    for t, c, expr, extra in rows:
        out.append((t, c, unescape(expr), "STORED" if "STORED" in str(extra).upper() else "VIRTUAL"))
    return out


def key_parts(ctx):
    """[(table, index, first key part as SQL)] for visible indexes whose first
    part is a generated column or an expression."""
    names = table_names(ctx)
    if not names:
        return []
    gen = {(t, c) for t, c, _, _ in generated_columns(ctx)}
    rows = ctx.query(
        "SELECT table_name, index_name, column_name, expression FROM information_schema.statistics "
        "WHERE table_schema = DATABASE() AND seq_in_index = 1 AND is_visible = 'YES' AND table_name IN ("
        + ", ".join(f"'{n}'" for n in names) + ")")
    out = []
    for t, index, col, expr in rows:
        if expr is not None:
            out.append((t, index, f"({unescape(expr)})"))
        elif (t, col) in gen:
            out.append((t, index, f"`{col}`"))
    return out


def as_column_type(ctx, table, column, expr):
    """The expression converted to the column's type, as the server does when
    it stores it: an INT column holds ROUND(1.5 + 2) = 4, not 3.5."""
    row = ctx.query(
        "SELECT data_type, column_type FROM information_schema.columns "
        f"WHERE table_schema = DATABASE() AND table_name = '{table}' AND column_name = '{column}'")
    if not row:
        ctx.no_verdict("column gone")
    data_type, column_type = (str(v.decode() if isinstance(v, bytes) else v).lower() for v in row[0])
    if data_type in ("tinyint", "smallint", "mediumint", "int", "integer", "bigint"):
        target = "UNSIGNED" if "unsigned" in column_type else "SIGNED"
    elif data_type == "decimal":
        target = column_type.replace("unsigned", "").strip().upper()
    elif data_type in ("float", "double"):
        target = data_type.upper()
    elif data_type in ("char", "varchar"):
        target = "CHAR" + column_type[column_type.index("("):column_type.index(")") + 1]
    else:
        return f"({expr})"
    return f"CAST(({expr}) AS {target})"


def unescape(expr):
    """INFORMATION_SCHEMA writes quotes inside expressions as \\' ; SQL wants '."""
    return str(expr).replace("\\'", "'")


def sql_value(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, bytes):
        v = v.decode("utf8", "replace")
    return "'" + str(v).replace("\\", "\\\\").replace("'", "''") + "'"


def ids(ctx, sql):
    return Counter(tuple(r) for r in ctx.query(sql))


def diff(a, b):
    return {k: a[k] - b[k] for k in set(a) | set(b) if a[k] != b[k]}


def search_both(ctx, table, index, where):
    key = row_key(ctx, table)
    with ctx.consistent():
        rows = ctx.value(f"SELECT COUNT(*) FROM {table}")
        if rows > MAX_ROWS:
            ctx.no_verdict("table too big")
        plan = ctx.value(f"EXPLAIN FORMAT=TREE SELECT {key} FROM {table} FORCE INDEX ({index}) WHERE {where}")
        if f" using {index}" not in str(plan or ""):
            ctx.no_verdict(f"the optimizer did not use index {index}")
        a = ids(ctx, f"SELECT {key} FROM {table} FORCE INDEX ({index}) WHERE {where}")
        b = ids(ctx, f"SELECT {key} FROM {table} IGNORE INDEX ({index}) WHERE {where}")
    return rows, diff(a, b)


@check(every=5)
def index_equals_scan(ctx):
    found = key_parts(ctx)
    if not found:
        ctx.no_verdict("no index on a generated column or an expression")
    table, index, part = pick(ctx, found, lambda x: x[0])
    key = row_key(ctx, table)
    row = ctx.query(f"SELECT {part} FROM {table} ORDER BY RAND({ctx.rng.randint(1, 10**6)}) LIMIT 1")
    if not row:
        ctx.no_verdict("empty table")
    value = sql_value(row[0][0])
    if value is None:
        where = f"{part} IS NULL"
    elif isinstance(row[0][0], (int, float)) and ctx.rng.random() < 0.4:
        where = f"{part} BETWEEN {value} AND {value} + {ctx.rng.randint(1, 200)}"
    else:
        where = f"{part} = {value}"
    rows, first = search_both(ctx, table, index, where)
    if not first:
        return
    rows2, second = search_both(ctx, table, index, where)
    persists = {k: n for k, n in first.items() if second.get(k) == n}
    if not persists:
        ctx.no_verdict("the difference did not persist")
    ctx.fail(f"index {index} on {part} and a scan disagree on {len(persists)} row(s), in two snapshots",
             table=table, index=index, where=where, table_rows=rows2,
             index_minus_scan={str(k): n for k, n in list(persists.items())[:10]},
             repro=dict(table=table,
                        query=f"SELECT {key} FROM {table} FORCE INDEX ({index}) WHERE {where} ORDER BY {key}",
                        expect=f"SELECT {key} FROM {table} IGNORE INDEX ({index}) WHERE {where} ORDER BY {key}"))


def read_values(ctx, table, column, expr, index):
    """{row: stored value} and {row: value computed again}, in one snapshot;
    `expr` is already converted to the column's type (as_column_type)."""
    key = row_key(ctx, table)
    with ctx.consistent():
        rows = ctx.value(f"SELECT COUNT(*) FROM {table}")
        if rows > MAX_ROWS:
            ctx.no_verdict("table too big")
        if index:
            plan = ctx.value(f"EXPLAIN FORMAT=TREE SELECT {key}, `{column}` FROM {table} FORCE INDEX ({index})")
            if "covering index" not in str(plan or "").lower():
                index = None
        hint = f"FORCE INDEX ({index})" if index else ""
        stored = Counter((tuple(r[:-1]), norm(r[-1])) for r in ctx.query(f"SELECT {key}, `{column}` FROM {table} {hint}"))
        # IGNORE INDEX: compute the expression from the row, not read it back
        # from the index; with no index there is nothing to ignore
        skip = f"IGNORE INDEX ({index})" if index else ""
        again = Counter((tuple(r[:-1]), norm(r[-1])) for r in ctx.query(
            f"SELECT {key}, {expr} FROM {table} {skip}"))
    return rows, index, diff(stored, again)


@check(every=10)
def generated_values_right(ctx):
    cols = generated_columns(ctx)
    if not cols:
        ctx.no_verdict("no generated column")
    table, column, expr, kind = pick(ctx, cols, lambda x: x[0])
    key = row_key(ctx, table)
    indexed = [i for t, i, p in key_parts(ctx) if t == table and p == f"`{column}`"]
    index = ctx.rng.choice(indexed) if indexed else None
    if index is None and kind == "VIRTUAL":
        ctx.no_verdict("a VIRTUAL column without an index is always computed again")
    typed = as_column_type(ctx, table, column, expr)
    rows, used, first = read_values(ctx, table, column, typed, index)
    if not first:
        return
    rows2, used2, second = read_values(ctx, table, column, typed, index)
    persists = {k: n for k, n in first.items() if second.get(k) == n}
    if not persists:
        ctx.no_verdict("the difference did not persist")
    hint = f"FORCE INDEX ({used2})" if used2 else ""
    ctx.fail(f"{kind} column {column} holds values its expression does not give, {len(persists) // 2 or 1} row(s), in two snapshots",
             table=table, column=column, expression=expr, compared_with=typed, read_through=used2 or "the row",
             stored_minus_computed={f"{k[0]}:{k[1]}": n for k, n in list(persists.items())[:10]},
             repro=dict(table=table,
                        query=f"SELECT {key}, `{column}` FROM {table} {hint} ORDER BY {key}",
                        expect=f"SELECT {key}, {typed} FROM {table} {f'IGNORE INDEX ({used2})' if used2 else ''} ORDER BY {key}"))


@check(every=30)
def check_table_ok(ctx):
    names = table_names(ctx)
    if not names:
        ctx.no_verdict("no table")
    table = pick(ctx, names)
    bad = ctx.check_table(table)
    if bad:
        ctx.fail("CHECK TABLE reports a problem on a table with generated columns",
                 table=table, result=" | ".join(bad)[:500])
