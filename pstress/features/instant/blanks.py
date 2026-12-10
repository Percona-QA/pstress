"""Blanks of the instant feature: names and values for instantly added
columns. A column's name says its type and default (see feature.yaml)."""

import re

from pstress_ext.template import blank

COL_RE = re.compile(r"^c([is])(\d+)_d(\d+)$")


def _added(b):
    """[(name, kind 'i'/'s', number, default)] of the table's added columns."""
    out = []
    for c in (b.table.columns if b.table else {}):
        m = COL_RE.match(c)
        if m:
            out.append((c, m.group(1), int(m.group(2)), int(m.group(3))))
    return sorted(out)


def _next_number(b):
    used = {n for _, _, n, _ in _added(b)}
    return next(n for n in range(1, 10**6) if n not in used)


def _value(rng, kind, default):
    k = rng.randint(1, 9)
    return str(default + 1000 * k) if kind == "i" else f"'d{default}-{k}'"


@blank("inst_add")
def inst_add(b):
    """{inst_add}: ADD COLUMN <new name> <type> NOT NULL DEFAULT <V> [FIRST | AFTER x]."""
    rng = b.rng
    kind = "i" if rng.random() < 0.6 else "s"
    v = rng.randint(1, 999)
    name = f"c{kind}{_next_number(b)}_d{v}"
    typ = f"INT NOT NULL DEFAULT {v}" if kind == "i" else f"VARCHAR(20) NOT NULL DEFAULT 'd{v}'"
    cols = ["id", "a", "s"] + [c for c, _, _, _ in _added(b)]
    where = rng.choice(["", "", " FIRST", f" AFTER {rng.choice(cols)}"])
    return f"ADD COLUMN {name} {typ}{where}"


@blank("inst_col", per_line=True)
def inst_col(b):
    """{inst_col}: one of the added columns; if there is none, ci0_d0, which
    does not exist (the line then fails with 1054/1091 instead of touching
    a base column)."""
    cols = _added(b)
    return b.rng.choice(cols)[0] if cols else "ci0_d0"


@blank("inst_set")
def inst_set(b):
    """{inst_set}: <added column> = <value linked to its default>, or s = 'x'
    when there is none (a is set by the lines themselves)."""
    cols = _added(b)
    if not cols:
        return "s = 'x'"
    name, kind, _, v = b.rng.choice(cols)
    return f"{name} = {_value(b.rng, kind, v)}"


@blank("inst_rename")
def inst_rename(b):
    """{inst_rename}: <old> TO <new>, the new name with a new number and the same type and default."""
    cols = _added(b)
    if not cols:
        return "ci0_d0 TO ci0_d1"
    name, kind, _, v = b.rng.choice(cols)
    return f"{name} TO c{kind}{_next_number(b)}_d{v}"
