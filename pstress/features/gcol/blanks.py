"""Blanks of the gcol feature: base column values and generated-column
expressions.

Expressions are written over the base columns a, b (INT), s (VARCHAR(30)) and
j (JSON with $.x and $.name), so any of them fits any table.
"""

from pstress_ext.template import blank

WORDS = ["fox", "Dog", "OWL", "sky", "Red", "sun", "cup", "box", "tree", "a", "", "Ünïcode", "x y"]

INT_EXPR = ["a + b", "a * 3 - b", "ABS(a - b)", "a DIV 7", "MOD(a, 11) + b", "COALESCE(a, 0) + 1",
            "LEAST(a, b)", "GREATEST(a, b)", "CHAR_LENGTH(s)", "CAST(j->>'$.x' AS SIGNED)",
            "IF(a > b, a, b)", "CRC32(s) MOD 1000", "a + b + CHAR_LENGTH(s)"]
STR_EXPR = ["UPPER(s)", "LOWER(s)", "CONCAT(s, '-', a)", "SUBSTRING(s, 2, 5)", "REVERSE(s)",
            "j->>'$.name'", "CONCAT_WS(',', s, b)", "LPAD(s, 8, '*')"]


@blank("word")
def word(b):
    """{word}: a short word for s, quoted (mixed case, empty, non-ASCII)."""
    return "'" + b.rng.choice(WORDS) + "'"


@blank("doc")
def doc(b):
    """{doc}: a JSON document with $.x (number) and $.name; {doc:odd}: $.x
    missing, null, a string, a float, or huge."""
    x = b.rng.randint(-50, 500)
    name = b.rng.choice(WORDS)
    if b.arg == "odd":
        shape = b.rng.choice(["missing", "null", "string", "float", "huge", "word"])
        x = {"missing": None, "null": "null", "string": f'"{x}"', "float": f"{x}.5",
             "huge": "99999999999", "word": '"abc"'}[shape]
        if x is None:
            return f"'{{\"name\": \"{name}\"}}'"
    return f"'{{\"x\": {x}, \"name\": \"{name}\"}}'"


@blank("gexpr")
def gexpr(b):
    """{gexpr}: an INT expression of the base columns; {gexpr:str} a string one."""
    return b.rng.choice(STR_EXPR if b.arg == "str" else INT_EXPR)


@blank("gcol_def")
def gcol_def(b):
    """{gcol_def}: type, expression and VIRTUAL/STORED for a new generated column."""
    if b.rng.random() < 0.3:
        typ, expr = "VARCHAR(60)", b.rng.choice(STR_EXPR)
    else:
        typ, expr = "BIGINT", b.rng.choice(INT_EXPR)
    return f"{typ} AS ({expr}) {b.rng.choice(['VIRTUAL', 'VIRTUAL', 'STORED'])}"


def _generated(b):
    return sorted(c for c in (b.table.generated if b.table else ()) if c.startswith("g"))


@blank("free_gcol", per_line=True)
def free_gcol(b):
    """{free_gcol}: g1..g4 not yet a column of the line's table."""
    taken = set(b.table.columns) if b.table else set()
    free = [f"g{n}" for n in range(1, 5) if f"g{n}" not in taken]
    return b.rng.choice(free or ["g1"])


@blank("gcol", per_line=True)
def gcol(b):
    """{gcol}: one of the g1..g4 generated columns the table has (g1 if none)."""
    return b.rng.choice(_generated(b) or ["g1"])


@blank("free_fidx", per_line=True)
def free_fidx(b):
    """{free_fidx}: f1..f3 not yet an index of the line's table."""
    taken = set(b.table.indexes) if b.table else set()
    free = [f"f{n}" for n in (1, 2, 3) if f"f{n}" not in taken]
    return b.rng.choice(free or ["f1"])


# ----- pstress's own tables (tt_N): their generated columns are pstress's
# (CONCAT/SUBSTRING/LENGTH of other columns, VIRTUAL or STORED)

@blank("pgcol", per_line=True)
def pgcol(b):
    """{pgcol}: a generated column of the line's pstress table; {pgcol:key}
    one an index can take whole (not BLOB/TEXT, error 1170)."""
    cols = sorted(b.table.generated)
    if b.arg == "key":
        cols = [c for c in cols if "blob" not in b.table.columns[c][0]
                and "text" not in b.table.columns[c][0]]
    return "`" + b.rng.choice(cols or ["ipkey"]) + "`"


@blank("pexpr", per_line=True)
def pexpr(b):
    """{pexpr}: an expression of one of the pstress table's base columns, for
    an index on an expression: (int DIV 7), (int + 1), LOWER(char), LEFT(char, 3)."""
    # never an AUTO_INCREMENT column (error 3754)
    ints = [c for c in b.table.columns_of_type("int", indexable=True) if c not in b.table.auto_increment]
    chars = [c for c in b.table.columns_of_type("text", indexable=True)
             if b.table.columns[c][0] in ("char", "varchar")]
    if chars and (not ints or b.rng.random() < 0.5):
        c = b.rng.choice(chars)
        return b.rng.choice([f"LOWER(`{c}`)", f"LEFT(`{c}`, 3)"])
    c = b.rng.choice(ints or ["ipkey"])
    return b.rng.choice([f"`{c}` DIV 7", f"`{c}` + 1", f"ABS(`{c}` - 100)"])
