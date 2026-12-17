"""HNSW result checks of the vector_hnsw feature: each function takes the
tables to judge (vector_hnsw: its own fx_vec tables and pstress's
tt_N_v tables) and uses each table's primary key, whatever its name.

Both checks rely on one fact: with innodb_hnsw_ef_search at its maximum, the
HNSW search is exhaustive, so its answer must equal the exact answer. Measured
on healthy data (vector-tables-support branch, AnnExactnessProbe): recall 1.00,
ranking included, in 100 of 100 queries at ef_search 200 or more.

Rules both checks follow, learned from the C++ probes:
  - both searches run in one consistent snapshot, so concurrent writers
    cannot explain a difference;
  - distances are compared rank by rank, not ids, so equal distances in a
    different order are not a failure;
  - EXPLAIN must show "Vector index search", otherwise the "index" query was
    really a scan and proves nothing;
  - anything that prevents a fair comparison is "no verdict", never a failure;
  - every M is judged. A low-M graph can leave rows unreachable (on a quiet
    server 150 sampled rows of a 3000-row, 128-dim table missed themselves
    at ef_search 100000: M=2 76, M=4 17, M=8 0-2, M=16 0), and the team treats
    an index that returns fewer rows than the table as a bug (PS-11828), so a
    miss is a failure at any M; the failure record carries M.

index_returns_all_rows targets PS-11828 directly: with ef_search at its
maximum and LIMIT at least the row count, the index must return every row.
"""

import re

EF_MAX = 100000
MAX_ROWS = 20000          # a full scan above this is not worth it every 30 s
# SHOW CREATE TABLE always shows every parameter (CREATE stores the defaults too):
#   VECTOR KEY `vk` (`v`) USING `hnsw` (`M`=25, `ef_construction`=200, `metric`=`euclidean`)
KEY_RE = re.compile(r"VECTOR KEY `([^`]+)` \(`([^`]+)`\).*?`M`=(\d+).*?`metric`=`(\w+)`")


def current_index(ctx, table):
    """(index, column, metric, M) of the table's vector index as it is now,
    from SHOW CREATE TABLE. Read now, not from the schema snapshot: pstress
    drops its index and adds it back under a new name (tt_6_vhnsw711) every
    few seconds, faster than the snapshot follows."""
    ddl = ctx.query(f"SHOW CREATE TABLE {table}")[0][1]
    m = KEY_RE.search(ddl)
    if not m:
        ctx.no_verdict("index changed")
    return m.group(1), m.group(2), m.group(4), int(m.group(3))


def column_dim(ctx, t, column):
    """The vector column's dimension. The schema snapshot knows it by name;
    pstress renames columns (evec -> evec_rename) faster than the snapshot
    follows, so a name it does not know yet is read from SHOW CREATE TABLE.
    No dimension at all: no verdict (a 0-value query vector is an error)."""
    dim = t.dim(column)
    if not dim:
        ddl = ctx.query(f"SHOW CREATE TABLE {t.name}")[0][1]
        m = re.search(rf"`{re.escape(column)}` vector\((\d+)\)", ddl, re.I)
        dim = int(m.group(1)) if m else 0
    if not dim:
        ctx.no_verdict("column changed")
    return dim


def pick_indexed_table(ctx, tables):
    """One of `tables` with a vector index (on a pstress table: pstress's own
    index too): (table, index, column, metric, M)."""
    tables = [t for t in tables if t.indexes_of_type("vector", theirs=True) and t.pk]
    if not tables:
        ctx.no_verdict("no table has a vector index")
    t = ctx.rng.choice(tables)
    index, column, metric, m = current_index(ctx, t.name)
    return t, index, column, metric, m


def no_extreme_values(ctx, t, column):
    """Rows with components of 1e5 or more ({vector:extreme}) make distances
    overflow: the exact scan errors or disagrees, and the graph clusters. The
    C++ AnnExactnessProbe leaves such tables out too (VECTOR_TO_STRING prints
    them with an exponent of +05 or more)."""
    n = ctx.value(f"SELECT COUNT(*) FROM {t.name} WHERE VECTOR_TO_STRING({column}) "
                  "REGEXP 'e[+](0[5-9]|[1-9][0-9])'")
    if n:
        ctx.no_verdict("extreme values")


def same_index(ctx, t, index, metric, m):
    """Inside the check's transaction, after its first read of the table (the
    metadata lock now keeps the index as it is): still the index we judged?"""
    now, _, now_metric, now_m = current_index(ctx, t.name)
    if (now, now_metric, now_m) != (index, metric, m):
        ctx.no_verdict("index changed")


def through_index(ctx, sql):
    plan = ctx.value("EXPLAIN FORMAT=TREE " + sql) or ""
    return "Vector index search" in plan


def same_distances(a, b):
    """First rank where the distances differ, or None."""
    for rank, (x, y) in enumerate(zip(a, b), 1):
        if x is None or y is None or abs(x - y) > 1e-5 * max(1.0, abs(y)):
            return rank
    return None


def index_equals_exact_scan(ctx, tables):
    t, index, column, metric, m = pick_indexed_table(ctx, tables)
    pk = t.pk[0]
    k = ctx.rng.choice([1, 3, 5, 10, 20])
    dim = column_dim(ctx, t, column)
    qvec = ctx.vector(dim)
    dist = f"DISTANCE({column}, {qvec}, '{metric}')"
    tail = f" ORDER BY {dist} LIMIT {k}"
    exact_sql = f"SELECT {pk}, {dist} FROM {t.name} IGNORE INDEX ({index}){tail}"
    index_sql = f"SELECT {pk}, {dist} FROM {t.name} FORCE INDEX ({index}){tail}"

    ctx.query("START TRANSACTION WITH CONSISTENT SNAPSHOT")
    try:
        rows = ctx.value(f"SELECT COUNT(*) FROM {t.name}")
        if not rows:
            ctx.no_verdict("empty table")
        if rows > MAX_ROWS:
            ctx.no_verdict("table too big")
        same_index(ctx, t, index, metric, m)
        no_extreme_values(ctx, t, column)
        exact = ctx.query(exact_sql)
        if not through_index(ctx, index_sql):
            ctx.no_verdict("not through the index")
        ctx.query(f"SET SESSION innodb_hnsw_ef_search = {EF_MAX}")
        approx = ctx.query(index_sql)
    finally:
        ctx.db.try_run("SET SESSION innodb_hnsw_ef_search = DEFAULT")
        ctx.db.try_run("COMMIT")

    if len(approx) != len(exact):
        problem = f"index returned {len(approx)} rows, exact scan {len(exact)}"
    else:
        rank = same_distances([r[1] for r in approx], [r[1] for r in exact])
        if rank is None:
            return
        problem = (f"rank {rank}: index row {approx[rank-1][0]} at distance {approx[rank-1][1]}, "
                   f"exact row {exact[rank-1][0]} at distance {exact[rank-1][1]}")

    # Compare once more in a fresh snapshot: a difference that persists is in
    # the graph itself; one that is gone was tied to that moment.
    # The repro file then holds the rows of this second snapshot.
    persists = "unknown"
    with ctx.consistent():
        try:
            again_exact = ctx.db.try_run(exact_sql)
            ctx.db.try_run(f"SET SESSION innodb_hnsw_ef_search = {EF_MAX}")
            again = ctx.db.try_run(index_sql)
        finally:
            ctx.db.try_run("SET SESSION innodb_hnsw_ef_search = DEFAULT")
        if again is not None and again_exact is not None:
            same = (len(again) == len(again_exact) and
                    same_distances([r[1] for r in again], [r[1] for r in again_exact]) is None)
            persists = "no, a fresh snapshot agrees" if same else "YES, a fresh snapshot differs too"
        dups = ctx.db.value(f"SELECT COUNT(*) - COUNT(DISTINCT {column}) FROM {t.name}")
        ctx.fail(f"HNSW at ef_search {EF_MAX} differs from the exact scan: {problem}",
                 table=t.name, index=index, metric=metric, M=m, limit=k, table_rows=rows,
                 duplicate_vectors=dups, persists=persists,
                 index_rows=[(r[0], round(r[1], 6)) for r in approx],
                 exact_rows=[(r[0], round(r[1], 6)) for r in exact],
                 index_sql=index_sql,
                 repro=(dict(table=t.name, session=[f"SET SESSION innodb_hnsw_ef_search = {EF_MAX}"],
                             query=f"SELECT {dist} FROM {t.name} FORCE INDEX ({index}){tail}",
                             expect=f"SELECT {dist} FROM {t.name} IGNORE INDEX ({index}){tail}")
                        if persists.startswith("YES") else None))


def row_finds_itself(ctx, tables):
    """A stored vector searched through the index must come back at distance
    0 (another row with the same vector may come first, hence distance, not id)."""
    t, index, column, metric, m = pick_indexed_table(ctx, tables)
    pk = t.pk[0]
    with ctx.consistent():
        try:
            start = ctx.rng.randint(1, max(1, t.max_id))
            row = ctx.query(f"SELECT {pk} FROM {t.name} WHERE {pk} >= {start} ORDER BY {pk} LIMIT 1")
            if not row:
                ctx.no_verdict("no row picked")
            rid = row[0][0]
            same_index(ctx, t, index, metric, m)
            no_extreme_values(ctx, t, column)
            me = f"(SELECT {column} FROM {t.name} x WHERE x.{pk} = {rid})"
            sql = (f"SELECT {pk}, DISTANCE({column}, {me}, '{metric}') FROM {t.name} "
                   f"FORCE INDEX ({index}) ORDER BY DISTANCE({column}, {me}, '{metric}') LIMIT 1")
            if not through_index(ctx, sql):
                ctx.no_verdict("not through the index")
            ctx.query(f"SET SESSION innodb_hnsw_ef_search = {EF_MAX}")
            found = ctx.query(sql)
        finally:
            ctx.db.try_run("SET SESSION innodb_hnsw_ef_search = DEFAULT")
        if not found or found[0][1] is None or abs(found[0][1]) > 1e-5:
            ctx.fail("a stored vector searched through the index did not find itself",
                     table=t.name, index=index, metric=metric, M=m, row=rid,
                     got=found, sql=sql,
                     # distance 0 expected; NULL on both sides if the row is gone by then
                     repro=dict(table=t.name, session=[f"SET SESSION innodb_hnsw_ef_search = {EF_MAX}"],
                                query=(f"SELECT DISTANCE({column}, {me}, '{metric}') FROM {t.name} "
                                       f"FORCE INDEX ({index}) ORDER BY DISTANCE({column}, {me}, '{metric}') LIMIT 1"),
                                expect=f"SELECT IF(EXISTS(SELECT 1 FROM {t.name} WHERE {pk} = {rid}), 0, NULL)"))


def index_returns_all_rows(ctx, tables):
    """PS-11828: at ef_search 100000, a search through the index with LIMIT at
    least the table's row count must return every row of the table."""
    t, index, column, metric, m = pick_indexed_table(ctx, tables)
    pk = t.pk[0]
    dim = column_dim(ctx, t, column)
    qvec = ctx.vector(dim)
    with ctx.consistent():
        try:
            rows = ctx.value(f"SELECT COUNT(*) FROM {t.name}")
            if not rows:
                ctx.no_verdict("empty table")
            if rows > MAX_ROWS:
                ctx.no_verdict("table too big")
            same_index(ctx, t, index, metric, m)
            no_extreme_values(ctx, t, column)
            sql = (f"SELECT COUNT(*) FROM (SELECT {pk} FROM {t.name} FORCE INDEX ({index}) "
                   f"ORDER BY DISTANCE({column}, {qvec}, '{metric}') LIMIT {rows + 10}) x")
            inner = (f"SELECT {pk} FROM {t.name} FORCE INDEX ({index}) "
                     f"ORDER BY DISTANCE({column}, {qvec}, '{metric}') LIMIT {rows + 10}")
            if not through_index(ctx, inner):
                ctx.no_verdict("not through the index")
            ctx.query(f"SET SESSION innodb_hnsw_ef_search = {EF_MAX}")
            got = ctx.value(sql)
        finally:
            ctx.db.try_run("SET SESSION innodb_hnsw_ef_search = DEFAULT")
        if got != rows:
            ctx.fail(f"the index returned {got} of the table's {rows} rows at ef_search {EF_MAX}",
                     table=t.name, index=index, metric=metric, M=m, dim=dim, sql=sql,
                     repro=dict(table=t.name, session=[f"SET SESSION innodb_hnsw_ef_search = {EF_MAX}"],
                                query=(f"SELECT COUNT(*) FROM (SELECT {pk} FROM {t.name} FORCE INDEX ({index}) "
                                       f"ORDER BY DISTANCE({column}, {qvec}, '{metric}') LIMIT 1000000) x"),
                                expect=f"SELECT COUNT(*) FROM {t.name}"))
