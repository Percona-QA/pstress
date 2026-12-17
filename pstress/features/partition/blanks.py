"""Blanks of the partition feature: values that land in known partitions, and
partition DDL built from the table's current partitions (names and bounds,
read by the schema reader from INFORMATION_SCHEMA.PARTITIONS).

A DDL blank is built from the schema as last read; when a concurrent DDL has
changed the partitions since, the statement fails with one of the expected
errors in feature.yaml.
"""

import datetime

from pstress_ext.template import blank

# fx_part2 lists these; pink and orange are in no list at first (error 1526
# until an ADD PARTITION takes them)
COLOURS = ["red", "blue", "green", "black", "white", "grey", "pink", "orange"]
FIRST_DAY = datetime.date(2023, 12, 1)
LAST_DAY = datetime.date(2024, 7, 31)


def _parts(b):
    return list(b.table.partitions) if b.table else []


def _new_name(b, taken):
    while True:
        name = f"p{b.rng.randint(10000, 99999)}"
        if name not in taken:
            return name


def _bound(desc, is_date):
    """A RANGE bound from PARTITION_DESCRIPTION: int, date, or None for MAXVALUE."""
    desc = (desc or "").strip()
    if desc.upper() == "MAXVALUE":
        return None
    if is_date:
        return datetime.date.fromisoformat(desc.strip("'"))
    return int(desc)


def _sql_bound(value, is_date):
    if value is None:
        return "MAXVALUE"
    return f"'{value.isoformat()}'" if is_date else str(value)


def _between(b, low, high, is_date):
    """A value strictly between low and high, or None if there is none."""
    if is_date:
        span = (high - low).days
        return low + datetime.timedelta(days=b.rng.randint(1, span - 1)) if span >= 2 else None
    return b.rng.randint(low + 1, high - 1) if high - low >= 2 else None


@blank("colour")
def colour(b):
    """{colour}: a colour word, quoted; most are in fx_part2's lists."""
    return "'" + b.rng.choice(COLOURS) + "'"


@blank("day")
def day(b):
    """{day}: a date from 2023-12-01 to 2024-07-31, quoted (fx_part3's months and around)."""
    span = (LAST_DAY - FIRST_DAY).days
    return "'" + (FIRST_DAY + datetime.timedelta(days=b.rng.randint(0, span))).isoformat() + "'"


@blank("part")
def part(b):
    """{part}: one of the table's partitions; {part:first}, {part:last}."""
    names = [p[0] for p in _parts(b)] or ["p0"]
    if b.arg == "first":
        return names[0]
    if b.arg == "last":
        return names[-1]
    return b.rng.choice(names)


@blank("reorg")
def reorg(b):
    """{reorg}: the rest of REORGANIZE PARTITION: split one partition in two,
    or merge two neighbours, keeping the covered range (RANGE) or the listed
    values (LIST) exactly the same."""
    parts = _parts(b)
    if not parts:
        return "p0 INTO (PARTITION p0 VALUES LESS THAN MAXVALUE)"
    taken = {p[0] for p in parts}
    method = parts[0][1]
    if method.startswith("LIST"):
        return _reorg_list(b, parts, taken)
    return _reorg_range(b, parts, taken, is_date=(method == "RANGE COLUMNS"))


def _reorg_range(b, parts, taken, is_date):
    bounds = [_bound(p[2], is_date) for p in parts]
    i = b.rng.randrange(len(parts))
    if len(parts) > 1 and b.rng.random() < 0.5:
        # merge i and i+1 into one partition with i+1's name and bound
        i = min(i, len(parts) - 2)
        a, c = parts[i][0], parts[i + 1][0]
        return f"{a}, {c} INTO (PARTITION {c} VALUES LESS THAN ({_sql_bound(bounds[i + 1], is_date)}))"
    # split i at a point between its lower and upper bound
    name, upper = parts[i][0], bounds[i]
    if i > 0:
        lower = bounds[i - 1]
    else:
        lower = (upper - datetime.timedelta(days=60)) if is_date and upper else (upper - 1000 if upper is not None else 0)
    top = upper if upper is not None else (lower + datetime.timedelta(days=60) if is_date else lower + 1000)
    mid = _between(b, lower, top, is_date)
    if mid is None:
        return f"{name} INTO (PARTITION {name} VALUES LESS THAN ({_sql_bound(upper, is_date)}))"
    new = _new_name(b, taken)
    return (f"{name} INTO (PARTITION {new} VALUES LESS THAN ({_sql_bound(mid, is_date)}), "
            f"PARTITION {name} VALUES LESS THAN ({_sql_bound(upper, is_date)}))")


def _values(desc):
    return [v.strip() for v in (desc or "").split(",") if v.strip()]


def _reorg_list(b, parts, taken):
    i = b.rng.randrange(len(parts))
    name, values = parts[i][0], _values(parts[i][2])
    if len(values) >= 2 and (len(parts) == 1 or b.rng.random() < 0.5):
        b.rng.shuffle(values)
        cut = b.rng.randint(1, len(values) - 1)
        new = _new_name(b, taken)
        return (f"{name} INTO (PARTITION {name} VALUES IN ({', '.join(values[:cut])}), "
                f"PARTITION {new} VALUES IN ({', '.join(values[cut:])}))")
    if len(parts) < 2:
        return f"{name} INTO (PARTITION {name} VALUES IN ({', '.join(values)}))"
    i = min(i, len(parts) - 2)
    a, c = parts[i], parts[i + 1]
    merged = _values(a[2]) + _values(c[2])
    return f"{a[0]}, {c[0]} INTO (PARTITION {c[0]} VALUES IN ({', '.join(merged)}))"


@blank("list_add")
def list_add(b):
    """{list_add}: PARTITION pN VALUES IN (...) with colours no partition lists yet."""
    parts = _parts(b)
    listed = {v.strip("'") for p in parts for v in _values(p[2])}
    free = [c for c in COLOURS if c not in listed] or ["pink"]
    pick = b.rng.sample(free, b.rng.randint(1, min(2, len(free))))
    name = _new_name(b, {p[0] for p in parts})
    return f"PARTITION {name} VALUES IN ({', '.join(repr(c) for c in pick)})"


@blank("range_add")
def range_add(b):
    """{range_add}: a partition to ADD at the top of a RANGE table: MAXVALUE
    when the last bound is a number, else (MAXVALUE is last) a new bound, which
    the server refuses."""
    parts = _parts(b)
    is_date = bool(parts) and parts[0][1] == "RANGE COLUMNS"
    last = _bound(parts[-1][2], is_date) if parts else None
    name = _new_name(b, {p[0] for p in parts})
    if last is not None and b.rng.random() < 0.7:
        return f"PARTITION {name} VALUES LESS THAN ({_sql_bound(None, is_date)})"
    top = (last or (datetime.date(2024, 5, 1) if is_date else 4000))
    top = top + (datetime.timedelta(days=31) if is_date else 1000)
    return f"PARTITION {name} VALUES LESS THAN ({_sql_bound(top, is_date)})"


@blank("pval")
def pval(b):
    """{pval}: a value of a pstress partitioned table's ip_col that lands in
    one of its partitions: near a RANGE bound, one of a LIST's values, or (HASH,
    KEY) a number up to the table's highest id."""
    parts = _parts(b)
    method = parts[0][1] if parts else ""
    if method == "LIST":
        values = [v for p in parts for v in _values(p[2])]
        if values:
            return b.rng.choice(values)
    if method == "RANGE":
        bounds = [int(p[2]) for p in parts if str(p[2]).upper() != "MAXVALUE"]
        if bounds:
            return str(max(0, b.rng.choice(bounds) + b.rng.randint(-3, 3)))
    top = max(b.table.max_id if b.table else 0, 1000)
    return str(b.rng.randint(0, top))
