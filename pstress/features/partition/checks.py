"""Result checks for the partition feature (EXPERIMENT).

rows_in_their_partition: every row of a partition must satisfy that
partition's definition (RANGE / RANGE COLUMNS bounds, LIST / LIST COLUMNS
values, HASH: MOD(k, partitions)), and the partitions' row counts must add up
to the table's. All read in one consistent snapshot, with the partition
definitions read before and after (a concurrent partition DDL gives no
verdict); a problem must persist in a second snapshot before it is reported.

pruned_equals_unpruned: a condition on the partitioning column, which the
optimizer can prune with, must return the same rows as the same condition on
an expression of that column (k + 0, CONCAT(s, ''), d + INTERVAL 0 DAY), which
it cannot prune with. One snapshot; confirmed in a second one.

check_table_ok: CHECK TABLE on a partitioned table must say OK.

Each check picks the feature's own partitioned tables or, half the time when
the feature has pstress_tables: true, pstress's (tt_N_p, partitioned on ip_col
and changed by pstress's own DML and partition DDL meanwhile). Only reads.
"""

from collections import Counter

from pstress_ext.feature import check

MAX_ROWS = 20000
# how to write the partitioning column so the optimizer cannot prune with it
UNPRUNABLE = {"k": "(k + 0)", "s": "CONCAT(s, '')", "d": "(d + INTERVAL 0 DAY)",
              "ip_col": "(ip_col + 0)"}


def pick_table(ctx):
    """A partitioned table: the feature's own or, half the time, pstress's."""
    groups = [g for g in ([t for t in ctx.tables() if t.partitioned],
                          [t for t in ctx.pstress_tables() if t.partitioned]) if g]
    if not groups:
        ctx.no_verdict("no partitioned table")
    return ctx.rng.choice(ctx.rng.choice(groups))


def row_key(table):
    """How rows are named in results: id on our tables, else the primary key,
    else the partitioning column (then results compare as multisets of it)."""
    if "id" in table.columns:
        return "id"
    return ", ".join(table.pk) or "ip_col"


def definition(ctx, table):
    """[(name, method, expression, description)] of the table's top-level
    partitions, in order."""
    return [tuple(r) for r in ctx.query(
        "SELECT DISTINCT partition_name, partition_method, partition_expression, "
        "partition_description, partition_ordinal_position "
        "FROM information_schema.partitions WHERE table_schema = DATABASE() "
        f"AND table_name = '{table}' AND partition_name IS NOT NULL "
        "ORDER BY partition_ordinal_position")]


def column_of(expression):
    """The partitioning column (k, s or d), or None for anything else."""
    col = str(expression or "").strip().strip("`")
    return col if col in UNPRUNABLE else None


def bound_conditions(parts):
    """{partition: SQL that each of its rows must satisfy}, or None when the
    method is one we cannot express (KEY, LINEAR HASH, several columns)."""
    out = {}
    count = len(parts)
    previous = None
    for name, method, expr, desc, position in parts:
        method = str(method or "").upper()
        col = column_of(expr)
        if col is None:
            return None
        desc = str(desc or "")
        if method in ("RANGE", "RANGE COLUMNS"):
            conds = []
            if previous is not None:
                conds.append(f"{col} >= {previous}")
            if desc.upper() != "MAXVALUE":
                conds.append(f"{col} < {desc}")
            out[name] = " AND ".join(conds) or "TRUE"
            previous = desc
        elif method in ("LIST", "LIST COLUMNS"):
            out[name] = f"{col} IN ({desc})"
        elif method == "HASH":
            # the server takes the absolute value of a negative remainder
            out[name] = f"ABS(MOD({col}, {count})) = {int(position) - 1}"
        else:
            return None
    return out


@check(every=10)
def rows_in_their_partition(ctx):
    t = pick_table(ctx)
    table, key = t.name, row_key(t)
    first = read_placement(ctx, table)
    if not first[1] and first[2] is None:
        return
    second = read_placement(ctx, table)
    parts, misplaced, counts = second
    persists = {p: n for p, n in misplaced.items() if first[1].get(p) == n}
    if persists:
        p = sorted(persists)[0]
        cond = bound_conditions(parts)[p]
        ctx.fail(f"{table}: {sum(persists.values())} row(s) in partition(s) whose definition they do not fit, in two snapshots",
                 table=table, misplaced=persists, partition=p, condition=cond,
                 repro=dict(table=table,
                            query=f"SELECT {key} FROM {table} PARTITION ({p}) WHERE NOT ({cond}) ORDER BY {key}",
                            expect=f"SELECT {key} FROM {table} WHERE FALSE"))
        return
    if counts is not None and first[2] == counts:
        total, by_part = counts
        sum_sql = " + ".join(f"(SELECT COUNT(*) FROM {table} PARTITION ({p}))" for p in by_part)
        ctx.fail(f"{table}: the partitions hold {sum(by_part.values())} rows, the table {total}, in two snapshots",
                 table=table, table_rows=total, partition_rows=by_part,
                 repro=dict(table=table, query=f"SELECT COUNT(*) FROM {table}", expect=f"SELECT {sum_sql}"))
        return
    ctx.no_verdict("the difference did not persist")


def read_placement(ctx, table):
    """(partitions, {partition: rows that do not fit}, None or (table rows,
    {partition: rows}) when the counts do not add up), in one snapshot."""
    with ctx.consistent():
        parts = definition(ctx, table)
        conds = bound_conditions(parts)
        if not conds:
            ctx.no_verdict(f"{table}: partitioning we cannot check (KEY, LINEAR, several columns)")
        total = ctx.value(f"SELECT COUNT(*) FROM {table}")
        if total > MAX_ROWS:
            ctx.no_verdict("table too big")
        misplaced, by_part = {}, {}
        for name, cond in conds.items():
            by_part[name] = ctx.value(f"SELECT COUNT(*) FROM {table} PARTITION ({name})")
            bad = ctx.value(f"SELECT COUNT(*) FROM {table} PARTITION ({name}) WHERE NOT ({cond})")
            if bad:
                misplaced[name] = bad
        if definition(ctx, table) != parts:
            ctx.no_verdict("the partitions changed during the check")
    counts = None if sum(by_part.values()) == total else (total, by_part)
    return parts, misplaced, counts


def condition(ctx, col, table):
    """A random condition on the partitioning column, written with {c}."""
    rng = ctx.rng
    if col == "ip_col":
        lo, hi = ctx.query(f"SELECT MIN(ip_col), MAX(ip_col) FROM {table}")[0]
        lo, hi = int(lo or 0), int(hi or 1000)
        a = rng.randint(lo, max(lo, hi))
        return rng.choice([f"{{c}} BETWEEN {a} AND {a + rng.randint(0, max(1, (hi - lo) // 4))}",
                           f"{{c}} = {a}", f"{{c}} < {a}", f"{{c}} >= {a}",
                           f"{{c}} IN ({a}, {rng.randint(lo, max(lo, hi))}, {rng.randint(lo, max(lo, hi))})"])
    if col == "k":
        a = rng.randint(0, 6000)
        return rng.choice([f"{{c}} BETWEEN {a} AND {a + rng.randint(0, 1500)}",
                           f"{{c}} = {a}", f"{{c}} < {a}", f"{{c}} >= {a}",
                           f"{{c}} IN ({a}, {rng.randint(0, 6000)}, {rng.randint(0, 6000)})"])
    if col == "s":
        words = rng.sample(["red", "blue", "green", "black", "white", "grey", "pink", "orange"], rng.randint(1, 3))
        return f"{{c}} IN ({', '.join(repr(w) for w in words)})"
    day = f"'2024-{rng.randint(1, 7):02d}-{rng.randint(1, 28):02d}'"
    return rng.choice([f"{{c}} BETWEEN {day} AND {day} + INTERVAL {rng.randint(0, 60)} DAY",
                       f"{{c}} = {day}", f"{{c}} < {day}", f"{{c}} >= {day}"])


def read_both(ctx, table, key, pruned, unpruned):
    with ctx.consistent():
        rows = ctx.value(f"SELECT COUNT(*) FROM {table}")
        if rows > MAX_ROWS:
            ctx.no_verdict("table too big")
        a = Counter(tuple(r) for r in ctx.query(f"SELECT {key} FROM {table} WHERE {pruned}"))
        b = Counter(tuple(r) for r in ctx.query(f"SELECT {key} FROM {table} WHERE {unpruned}"))
    return rows, {k: a[k] - b[k] for k in set(a) | set(b) if a[k] != b[k]}


@check(every=5)
def pruned_equals_unpruned(ctx):
    t = pick_table(ctx)
    table, key = t.name, row_key(t)
    parts = definition(ctx, table)
    col = column_of(parts[0][2]) if parts else None
    if col is None:
        ctx.no_verdict(f"{table}: not partitioned on one of {', '.join(UNPRUNABLE)}")
    form = condition(ctx, col, table)
    pruned, unpruned = form.format(c=col), form.format(c=UNPRUNABLE[col])
    plan = ctx.query(f"EXPLAIN SELECT {key} FROM {table} WHERE {pruned}")
    rows, first = read_both(ctx, table, key, pruned, unpruned)
    if not first:
        return
    rows2, second = read_both(ctx, table, key, pruned, unpruned)
    persists = {k: n for k, n in first.items() if second.get(k) == n}
    if not persists:
        ctx.no_verdict("the difference did not persist")
    ctx.fail(f"{table}: a pruned and an unpruned query disagree on {len(persists)} row(s), in two snapshots",
             table=table, where=pruned, table_rows=rows2,
             partitions_read=str(plan[0][3]) if plan and len(plan[0]) > 3 else "",
             pruned_minus_unpruned={str(k): n for k, n in list(persists.items())[:10]},
             repro=dict(table=table,
                        query=f"SELECT {key} FROM {table} WHERE {pruned} ORDER BY {key}",
                        expect=f"SELECT {key} FROM {table} WHERE {unpruned} ORDER BY {key}"))


@check(every=30)
def check_table_ok(ctx):
    table = pick_table(ctx).name
    bad = ctx.check_table(table)
    if bad:
        ctx.fail("CHECK TABLE reports a problem on a partitioned table",
                 table=table, result=" | ".join(bad)[:500])
