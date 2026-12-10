"""Result checks for the spatial feature (EXPERIMENT).

index_equals_scan: a search through a SPATIAL index must return exactly the
rows a full scan returns. One table, one SPATIAL index, one predicate
(MBRContains, MBRWithin, MBRIntersects, ST_Contains, ST_Within or
ST_Intersects with a random window, in the column's SRID), run with FORCE
INDEX (EXPLAIN must show the index, else no verdict) and IGNORE INDEX in one
consistent snapshot; a difference must persist in a second snapshot.

check_table_ok: CHECK TABLE on a table with a SPATIAL index must say OK.
"""

from collections import Counter

from pstress_ext.feature import check

MAX_ROWS = 20000
# window first or shape first, as the functions read
FUNCS = ["MBRContains({w}, g)", "MBRWithin(g, {w})", "MBRIntersects({w}, g)",
         "ST_Contains({w}, g)", "ST_Within(g, {w})", "ST_Intersects(g, {w})"]
# MBRCovers / MBRCoveredBy are left out: the optimizer never uses a SPATIAL
# index for them (run 886955: 6 of 6 rounds without a verdict)


def spatial_indexes(ctx):
    """[(table, index, column, srid)] for every SPATIAL index of the feature's tables."""
    names = [t.name for t in ctx.tables()]
    if not names:
        return []
    inlist = ", ".join(f"'{n}'" for n in names)
    srid = {(t, c): s for t, c, s in ctx.query(
        "SELECT table_name, column_name, srs_id FROM information_schema.st_geometry_columns "
        f"WHERE table_schema = DATABASE() AND table_name IN ({inlist})")}
    rows = ctx.query(
        "SELECT table_name, index_name, column_name FROM information_schema.statistics "
        f"WHERE table_schema = DATABASE() AND index_type = 'SPATIAL' AND table_name IN ({inlist})")
    return [(t, i, c, srid.get((t, c))) for t, i, c in rows if srid.get((t, c)) is not None]


def window(ctx, srid):
    rng = ctx.rng
    if int(srid) == 4326:
        lat, lon = round(rng.uniform(40, 42), 4), round(rng.uniform(10, 12), 4)
        h, w = round(rng.uniform(0.05, 0.8), 3), round(rng.uniform(0.05, 0.8), 3)
    else:
        lat, lon = rng.randint(0, 99), rng.randint(0, 99)
        h, w = rng.randint(1, 30), rng.randint(1, 30)
        if rng.random() < 0.3:
            lat, lon = lat + 0.5, lon + 0.25
    ring = [(lat, lon), (lat + h, lon), (lat + h, lon + w), (lat, lon + w), (lat, lon)]
    return "ST_GeomFromText('POLYGON((" + ", ".join(f"{a} {b}" for a, b in ring) + f"))', {srid})"


def read_both(ctx, table, index, where):
    with ctx.consistent():
        rows = ctx.value(f"SELECT COUNT(*) FROM {table}")
        if rows > MAX_ROWS:
            ctx.no_verdict("table too big")
        plan = ctx.value(f"EXPLAIN FORMAT=TREE SELECT id FROM {table} FORCE INDEX ({index}) WHERE {where}")
        if f" using {index}" not in str(plan or ""):
            ctx.no_verdict(f"the optimizer did not use index {index}")
        a = Counter(r[0] for r in ctx.query(f"SELECT id FROM {table} FORCE INDEX ({index}) WHERE {where}"))
        b = Counter(r[0] for r in ctx.query(f"SELECT id FROM {table} IGNORE INDEX ({index}) WHERE {where}"))
    return rows, {k: a[k] - b[k] for k in set(a) | set(b) if a[k] != b[k]}


@check(every=5)
def index_equals_scan(ctx):
    found = spatial_indexes(ctx)
    if not found:
        ctx.no_verdict("no table has a SPATIAL index")
    table, index, column, srid = ctx.rng.choice(found)
    where = ctx.rng.choice(FUNCS).format(w=window(ctx, srid)).replace("g)", f"{column})").replace("(g,", f"({column},")
    rows, first = read_both(ctx, table, index, where)
    if not first:
        return
    rows2, second = read_both(ctx, table, index, where)
    persists = {k: n for k, n in first.items() if second.get(k) == n}
    if not persists:
        ctx.no_verdict("the difference did not persist")
    ctx.fail(f"SPATIAL index {index} and a scan disagree on {len(persists)} row(s), in two snapshots",
             table=table, index=index, srid=srid, where=where, table_rows=rows2,
             index_minus_scan={str(k): n for k, n in list(persists.items())[:10]},
             repro=dict(table=table,
                        query=f"SELECT id FROM {table} FORCE INDEX ({index}) WHERE {where} ORDER BY id",
                        expect=f"SELECT id FROM {table} IGNORE INDEX ({index}) WHERE {where} ORDER BY id"))


@check(every=30)
def check_table_ok(ctx):
    found = spatial_indexes(ctx)
    if not found:
        ctx.no_verdict("no table has a SPATIAL index")
    table, index = ctx.rng.choice(found)[:2]
    bad = ctx.check_table(table)
    if bad:
        ctx.fail("CHECK TABLE reports a problem on a table with a SPATIAL index",
                 table=table, index=index, result=" | ".join(bad)[:500])
