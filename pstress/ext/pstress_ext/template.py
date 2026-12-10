"""queries.sql: one SQL statement per line, with {blanks} filled in at run time.

    w=50  SELECT id FROM {table} ORDER BY DISTANCE({column:vector}, {vector}, 'euclidean') LIMIT {int:1-20}

  w=N            how often the line runs, relative to the other lines (default 1);
                 decimals are allowed (w=0.05) for rare statements such as TRUNCATE
  [g1,g2]        after w=N: the line's tags. feature.yaml's weights of the
                 same names multiply its weight (0 turns the line off for a run)
  --             a comment line
  a; b; c        several statements separated by ";" run in that order on one
                 session (e.g. SET @q = ...; PREPARE ...; EXECUTE ...). Only
                 In the feed (run_in: pstress) the steps are joined by
                 /*fx:step*/ and pstress-ps runs them on one connection.
                 The first failed step ends the line, except a step written
                 /*try*/ STATEMENT: it may fail and the line goes on, e.g.
                   /*try*/ ALTER TABLE {table} DROP INDEX fx1; ALTER TABLE {table} ADD INDEX fx1 (...)
                 works whether or not fx1 exists yet (in the feed: /*fx:try*/).
                 Such lines are also free of the feed's one-schema-change-per-
                 table-per-file limit.

Index DDL is made repeat-safe automatically (no /*try*/ needed; feature.yaml
repeat_safe_ddl: false turns it off): a line that is one
ALTER TABLE ... ADD [FULLTEXT|VECTOR|...] INDEX x (...) runs as
  /*try*/ ALTER TABLE t DROP INDEX x; ALTER TABLE t ADD ... INDEX x (...)
(CREATE ... INDEX x ON t likewise, after a try DROP INDEX x ON t), and one ALTER TABLE ... DROP INDEX x of a FULLTEXT or plain index the schema
snapshot knows runs as
  /*try*/ ALTER TABLE t ADD ... INDEX x (its columns); ALTER TABLE t DROP INDEX x
so the line works whatever state it finds (pstress may run a fed line twice,
and the snapshot it was filled from may be 2 s old).

Blanks (all blanks of one line refer to the same table):
  {table}             a table of this feature (name starts with table_prefix),
                      never one of its isolated_tables
  {table:NAME}        exactly that table (e.g. an isolated table that lines may
                      damage on purpose); the line runs only while it exists
  {other_table}       another table of this feature, or the same one (for joins)
  {index:TYPE}        an index of that type on the table, e.g. {index:vector};
                      the line only runs on tables that have one
  {index_hint}        nothing, or FORCE / USE / IGNORE INDEX (<vector index>)
                      when the table has a vector index
  {column:TYPE}       a column of that data type, e.g. {column:vector}; if the
                      line also has {index:...}, the indexed column is used
  {vector}            a vector literal sized for {column:vector} (or the table's
                      first vector column), values uniform in [-1, 1]
  {vector:SHAPE}      zero      all components 0
                      normal    Gaussian components (mean 0, sd 0.5)
                      cluster   close to one of 4 fixed centres (shared by all
                                lines and threads, so rows really cluster)
                      dup       an exact copy of a recent vector of that size
                      row       an existing row's vector, as a subquery on the
                                table (by its primary key)
                      extreme   components up to +-1e30 (distances overflow)
                      wrongdim  one dimension too few or too many
                      null      NULL
  {metric}            'euclidean' (50%), 'euclidean_squared' (40%), 'cosine',
                      'dot' or 'manhattan', in random letter case
  {metric:bare}       the same without quotes, for use inside a quoted
                      PREPARE text: ''{metric:bare}''
  {limit}             LIMIT n: mostly 1-10, sometimes 41-200 or above the
                      table size; now and then LIMIT offset, n
  {id}                a random id between 1 and the table's highest id
  {int:A-B}           a random integer from A to B
  {choice:a|b|c}      one of the listed words

pstress's own tables (feature.yaml: pstress_tables: true; see features/README.md):
  {pstress_table}     one of pstress's tables (tt_N) instead of the feature's;
                      a line uses either {table} or {pstress_table}, not both
  {pstress_table:has=X}  only tables with a column of data type X, or with one of
                      our (fx_) indexes of type X, e.g. has=fulltext;
                      has=generated: a generated (VIRTUAL or STORED) column
  {pstress_table:no=X}   only tables without (the opposite of has=X)
  {pstress_table:not=partitioned}  no partitioned table; is=partitioned: only
                      partitioned ones (tt_N_p); conditions combine:
                      {pstress_table:no=fulltext,not=partitioned}
  On a pstress table {index:TYPE} means one of OUR indexes (fx_...). With
  feature.yaml pstress_indexes: true, a read-only line (every step SELECT,
  EXPLAIN, WITH or SET) is offered pstress's own indexes too, e.g. to search
  through the HNSW index pstress made; {index_hint} likewise.

Any table:
  {columns:TYPE:A-B}  A to B different columns of that type, comma separated
                      ({columns:TYPE} = 1 to 3)
  {index_columns:TYPE}  the column list of an index of that type (the same index
                      as {index:TYPE} in the line), e.g. for MATCH(...)
  {pk}                the table's primary key column (its first, if several)
  TYPE "text" means any character column: char, varchar, tinytext ... longtext.
  In a line that creates an index (ADD ... INDEX/KEY, CREATE ... INDEX),
  {column}/{columns} never offer a compressed column (it cannot be indexed).

A feature can define its own blanks in blanks.py (see blank() below).

Vector literals use STRING_TO_VECTOR, about 1 in 10 TO_VECTOR.
"""

import random
import re
import threading

from .schema import type_matches

BLANK_RE = re.compile(r"\{([a-z_]+)(?::([^}]*))?\}")
KNOWN = {"table", "other_table", "index", "index_hint", "column", "vector",
         "metric", "limit", "id", "int", "choice",
         "pstress_table", "columns", "index_columns", "pk"}
COLUMNS_RE = re.compile(r"(\w+)(?::(\d+)-(\d+))?$")
PT_COND = r"(?:(?:has|no)=\w+|(?:not|is)=partitioned)"
PT_ARG_RE = re.compile(rf"{PT_COND}(?:,{PT_COND})*$")
CREATES_INDEX_RE = re.compile(r"\b(ADD|CREATE)\b.*\b(INDEX|KEY)\b", re.I | re.S)
READ_ONLY_RE = re.compile(r"^(SELECT|EXPLAIN|WITH|SET)\b", re.I)


def _has(table, what):
    """{pstress_table:has=X}: a column of data type X, one of our indexes of
    type X, or (X = generated) a generated column."""
    if what == "generated":
        return bool(table.generated)
    return bool(table.columns_of_type(what) or table.indexes_of_type(what))


class BlankCall:
    """What a feature-defined blank function gets: the line's random generator,
    the blank's argument ({words:3-8} -> "3-8"), its table and the columns the
    line's {column:TYPE} blanks chose."""

    def __init__(self, rng, arg, table, chosen_column):
        self.rng = rng
        self.arg = arg
        self.table = table
        self._chosen = chosen_column

    def column(self, data_type):
        """The column the line's {column:<data_type>} chose, or None."""
        return self._chosen.get(data_type.lower())

    def char_length(self, data_type="text"):
        """Max length of that chosen column (CHAR/VARCHAR), else None."""
        col = self.column(data_type)
        return self.table.char_length(col) if col and self.table else None


_registered_blanks = {}


def blank(name, per_line=False):
    """Define a blank in a feature's blanks.py:

        @blank("words")
        def words(b):              # b: BlankCall
            return "'" + " ".join(b.rng.choice(WORDS) for _ in range(3)) + "'"

    The function returns SQL text that replaces {words} (or {words:ARG}).
    per_line=True: the blank is drawn once per line, so the same {blank:ARG}
    written twice in a line (a DROP and an ADD of one index name) gets the
    same value."""
    if not re.fullmatch(r"[a-z_]+", name) or name in KNOWN:
        raise TemplateError(f"blank name {name!r}: lower case letters and _, not a built-in")

    def wrap(fn):
        fn.per_line = per_line
        _registered_blanks[name] = fn
        return fn
    return wrap
SHAPES = {"", "uniform", "zero", "normal", "cluster", "dup", "row", "extreme",
          "wrongdim", "null"}
METRICS = [("euclidean", 50), ("euclidean_squared", 40), ("cosine", 4), ("dot", 3),
           ("manhattan", 3)]

# vectors shared by all templates and threads, per dimension
_shared_lock = threading.Lock()
_centres = {}       # dim -> 4 cluster centres
_dup_pool = {}      # dim -> recent vectors


class TemplateError(Exception):
    pass


def split_statements(sql):
    """Split on ';' outside single-quoted strings ('' is an escaped quote)."""
    out, cur, quoted = [], [], False
    for ch in sql:
        if ch == "'":
            quoted = not quoted
        if ch == ";" and not quoted:
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    out.append("".join(cur).strip())
    return [s for s in out if s]


TRY_RE = re.compile(r"^/\*\s*try\s*\*/\s*", re.I)
# one-statement index DDL that the framework makes repeat-safe (see the docstring)
AUTO_ADD_RE = re.compile(r"^ALTER\s+TABLE\s+(\S+)\s+ADD\s+(?:\w+\s+)?(?:INDEX|KEY)\s+(\S+)\s*\(", re.I | re.S)
AUTO_CREATE_RE = re.compile(r"^CREATE\s+(?:\w+\s+)?INDEX\s+(\S+)\s+ON\s+(\S+)\s*\(", re.I | re.S)
AUTO_DROP_RE = re.compile(r"^ALTER\s+TABLE\s+(\S+)\s+DROP\s+(?:INDEX|KEY)\s+(\S+)$", re.I | re.S)
READD = {"fulltext": "FULLTEXT INDEX", "btree": "INDEX"}


def steps(sql):
    """[(statement, may_fail)] for each ;-separated step; a step written
    /*try*/ STATEMENT may fail without ending the line."""
    return [(TRY_RE.sub("", s), bool(TRY_RE.match(s))) for s in split_statements(sql)]


def _literal(rng, nums):
    fn = "TO_VECTOR" if rng.random() < 0.1 else "STRING_TO_VECTOR"
    return f"{fn}('[" + ",".join(nums) + "]')"


def vector_literal(rng, dim, shape, table=None, column=None):
    """SQL for one vector of the given shape (see the module docstring)."""
    if shape == "null":
        return "NULL"
    if shape == "row":
        n = rng.randint(1, max(1, table.max_id))
        pk = table.pk[0] if table.pk else "id"
        # a derived table with LIMIT is materialised, so this also works in an
        # UPDATE of the same table (a plain subquery there is error 1093)
        return (f"(SELECT x.v FROM (SELECT {column} AS v FROM {table.name} "
                f"WHERE {pk} >= {n} ORDER BY {pk} LIMIT 1) AS x)")
    if shape == "wrongdim":
        dim = dim - 1 if dim > 1 and rng.random() < 0.5 else dim + 1
        return _literal(rng, [f"{rng.uniform(-1, 1):.4f}" for _ in range(dim)])
    if shape == "zero":
        return _literal(rng, ["0"] * dim)
    if shape == "normal":
        return _literal(rng, [f"{rng.gauss(0, 0.5):.4f}" for _ in range(dim)])
    if shape == "extreme":
        return _literal(rng, [f"{rng.choice((-1, 1)) * 10 ** rng.uniform(0, 30):.4e}" for _ in range(dim)])
    if shape == "cluster":
        with _shared_lock:
            if dim not in _centres:
                g = random.Random(dim)
                _centres[dim] = [[g.uniform(-1, 1) for _ in range(dim)] for _ in range(4)]
            centre = rng.choice(_centres[dim])
        return _literal(rng, [f"{c + rng.uniform(-0.02, 0.02):.4f}" for c in centre])
    if shape == "dup":
        with _shared_lock:
            pool = _dup_pool.setdefault(dim, [])
            if pool and rng.random() < 0.8:
                return _literal(rng, rng.choice(pool))
            nums = [f"{rng.uniform(-1, 1):.4f}" for _ in range(dim)]
            pool.append(nums)
            del pool[:-8]
        return _literal(rng, nums)
    return _literal(rng, [f"{rng.uniform(-1, 1):.4f}" for _ in range(dim)])


def metric(rng, bare=False):
    name = rng.choices([m for m, _ in METRICS], [w for _, w in METRICS])[0]
    if rng.random() < 0.2:
        name = name.upper()
    return name if bare else f"'{name}'"


def limit_clause(rng, rows):
    p = rng.random()
    if p < 0.75:
        n = rng.randint(1, 10)
    elif p < 0.88:
        n = rng.randint(41, 200)
    else:
        n = rows + rng.randint(1, 1000)
    if rng.random() < 0.05:
        return f"LIMIT {rng.randint(0, 20)}, {n}"
    return f"LIMIT {n}"


class Template:
    def __init__(self, text, weight, where, custom=None):
        self.text = text
        self.weight = weight            # w= in queries.sql
        self.groups = []                # [g1,g2] in queries.sql: tags
        self.eff = weight               # weight times the weights of its tags
        self.where = where              # "file:line" for error messages
        self.custom = dict(custom or {})   # feature-defined blanks: name -> function
        self.blanks = BLANK_RE.findall(text)
        for name, arg in self.blanks:
            if name not in KNOWN and name not in self.custom:
                raise TemplateError(f"{where}: unknown blank {{{name}}}")
            if name == "columns" and not COLUMNS_RE.match(arg or ""):
                raise TemplateError(f"{where}: write {{columns:TYPE}} or {{columns:TYPE:A-B}}")
            if name in ("index_columns", "index") and not arg:
                raise TemplateError(f"{where}: write {{{name}:TYPE}}")
            if name == "pstress_table" and arg and not PT_ARG_RE.match(arg):
                raise TemplateError(f"{where}: write {{pstress_table}} or {{pstress_table:COND,...}} "
                                    "with COND has=TYPE, no=TYPE, not=partitioned or is=partitioned")
            if name == "int" and not re.fullmatch(r"-?\d+--?\d+", arg or ""):
                raise TemplateError(f"{where}: write {{int:A-B}}, got {{int:{arg}}}")
            if name == "choice" and not arg:
                raise TemplateError(f"{where}: write {{choice:a|b}}")
            if name == "vector" and arg not in SHAPES:
                raise TemplateError(f"{where}: unknown {{vector:{arg}}}, known: {sorted(SHAPES - {''})}")
            if name == "metric" and arg not in ("", "bare"):
                raise TemplateError(f"{where}: write {{metric}} or {{metric:bare}}")
        names = {n for n, _ in self.blanks}
        # pstress's tables or the feature's own, never both in one line
        self.uses_pstress = "pstress_table" in names
        if self.uses_pstress and names & {"table", "other_table"}:
            raise TemplateError(f"{where}: a line uses {{pstress_table}} or {{table}}/{{other_table}}, not both")
        conds = [c.split("=", 1) for n, a in self.blanks if n == "pstress_table" and a
                 for c in a.split(",")]
        self.pstress_has = [v.lower() for k, v in conds if k == "has"]
        self.pstress_no = [v.lower() for k, v in conds if k == "no"]
        self.pstress_not_partitioned = any(k == "not" for k, _ in conds)
        self.pstress_is_partitioned = any(k == "is" for k, _ in conds)
        if self.pstress_not_partitioned and self.pstress_is_partitioned:
            raise TemplateError(f"{where}: not=partitioned and is=partitioned together match no table")
        # in a line that creates an index, columns must be indexable
        self.indexable = bool(CREATES_INDEX_RE.search(text))
        # {table:NAME} pins the line to one table
        named = {a for n, a in self.blanks if n == "table" and a}
        if len(named) > 1:
            raise TemplateError(f"{where}: one line can name only one table, got {sorted(named)}")
        self.named_table = named.pop() if named else None
        self.needs_table = bool(names & {"table", "other_table", "index", "index_hint",
                                         "column", "vector", "id", "limit", "pstress_table",
                                         "columns", "index_columns", "pk"}
                                or names & set(self.custom))
        self.needs_index = [a.lower() for n, a in self.blanks if n in ("index", "index_columns")]
        self.needs_column = [a.lower() for n, a in self.blanks if n == "column"]
        self.needs_column += [COLUMNS_RE.match(a).group(1).lower() for n, a in self.blanks if n == "columns"]
        self.needs_pk = "pk" in names
        if "vector" in names and "vector" not in self.needs_column:
            self.needs_column.append("vector")
        # several statements on one session (feed mode cannot run these)
        self.multi = len(split_statements(text)) > 1
        # a /*try*/ step: the line works whatever state it finds, so the feeder
        # does not limit it to one schema change per table per feed file
        self.tolerant = any(may_fail for _, may_fail in steps(text))
        # one-statement index DDL: made repeat-safe when filled (see the docstring)
        self.index_ddl = not self.multi and bool(AUTO_ADD_RE.match(text) or AUTO_CREATE_RE.match(text)
                                                 or AUTO_DROP_RE.match(text))
        self.auto_try = self.index_ddl
        # a line that only reads may use pstress's own indexes, if the feature
        # allows it (feature.yaml pstress_indexes: true; see the docstring)
        self.read_only = all(READ_ONLY_RE.match(s) for s, _ in steps(text))
        self.theirs = False
        if self.auto_try:
            self.multi = self.tolerant = True

    def fits(self, table):
        return (all(table.indexes_of_type(t, self.theirs) for t in self.needs_index)
                and all(table.columns_of_type(t, self.indexable) for t in self.needs_column)
                and (not self.needs_pk or table.pk)
                and all(_has(table, h) for h in self.pstress_has)
                and not any(_has(table, h) for h in self.pstress_no)
                and not (self.pstress_not_partitioned and table.partitioned)
                and not (self.pstress_is_partitioned and not table.partitioned))

    def fill(self, rng, tables, isolated=(), pstress_tables=()):
        """Return the statement text, or None if no table fits. Tables named in
        `isolated` are only used by lines that name them with {table:NAME}.
        Lines with {pstress_table} pick from `pstress_tables` instead."""
        table = None
        if self.needs_table:
            if self.uses_pstress:
                candidates = [t for t in pstress_tables if self.fits(t)]
            elif self.named_table:
                candidates = [t for t in tables if t.name == self.named_table and self.fits(t)]
            else:
                candidates = [t for t in tables if t.name not in isolated and self.fits(t)]
            if not candidates:
                return None
            # by name: the same schema gives the same pick, in whatever order it was read
            table = rng.choice(sorted(candidates, key=lambda t: t.name))

        chosen_index = {}   # index type -> name
        chosen_column = {}  # data type -> name
        for name, arg in self.blanks:
            if name in ("index", "index_columns"):
                t = arg.lower()
                chosen_index.setdefault(t, rng.choice(table.indexes_of_type(t, self.theirs)))

        def pick_column(t):
            # a column covered by a chosen index wins, so that e.g. an ANN
            # query searches the column the vector index is on
            indexed = [c for i in chosen_index.values()
                       for c in table.indexes[i][1]
                       if type_matches(table.columns.get(c, ("",))[0], t)]
            return indexed[0] if indexed else rng.choice(table.columns_of_type(t, self.indexable))

        for name, arg in self.blanks:
            if name == "column" and arg.lower() not in chosen_column:
                chosen_column[arg.lower()] = pick_column(arg.lower())
        if any(n == "vector" for n, _ in self.blanks) and "vector" not in chosen_column:
            chosen_column["vector"] = pick_column("vector")
        chosen_columns = []   # one comma-separated list per {columns:...} blank
        for name, arg in self.blanks:
            if name == "columns":
                t, lo, hi = COLUMNS_RE.match(arg).groups()
                pool = table.columns_of_type(t.lower(), self.indexable)
                n = min(len(pool), rng.randint(int(lo or 1), int(hi or 3)))
                chosen_columns.append(", ".join(rng.sample(pool, max(1, n))))
        columns_iter = iter(chosen_columns)
        drawn = {}          # (name, arg) -> value, for per_line blanks
        others = sorted((t for t in tables if t.name not in isolated), key=lambda t: t.name) or [table]
        other = rng.choice(others) if any(n == "other_table" for n, _ in self.blanks) else None

        def value(match):
            name, arg = match.group(1), match.group(2) or ""
            if name in ("table", "pstress_table"):
                return table.name
            if name == "columns":
                return next(columns_iter)
            if name == "index_columns":
                return ", ".join(table.indexes[chosen_index[arg.lower()]][1])
            if name == "pk":
                return table.pk[0]
            if name in self.custom:
                fn = self.custom[name]
                if getattr(fn, "per_line", False):
                    if (name, arg) not in drawn:
                        drawn[(name, arg)] = str(fn(BlankCall(rng, arg, table, chosen_column)))
                    return drawn[(name, arg)]
                return str(fn(BlankCall(rng, arg, table, chosen_column)))
            if name == "other_table":
                return other.name
            if name == "index":
                return chosen_index[arg.lower()]
            if name == "index_hint":
                vk = table.indexes_of_type("vector", self.theirs)
                if not vk or rng.random() < 0.85:
                    return ""
                return f"{rng.choice(('FORCE', 'USE', 'IGNORE'))} INDEX ({vk[0]})"
            if name == "column":
                return chosen_column[arg.lower()]
            if name == "vector":
                col = chosen_column["vector"]
                return vector_literal(rng, table.dim(col), arg, table, col)
            if name == "metric":
                return metric(rng, bare=(arg == "bare"))
            if name == "limit":
                return limit_clause(rng, table.max_id)
            if name == "id":
                return str(rng.randint(1, max(1, table.max_id)))
            if name == "int":
                lo, hi = re.fullmatch(r"(-?\d+)-(-?\d+)", arg).groups()
                return str(rng.randint(int(lo), int(hi)))
            if name == "choice":
                return rng.choice(arg.split("|"))
            raise AssertionError(name)

        sql = BLANK_RE.sub(value, self.text)
        return self._repeat_safe(sql, table) if self.auto_try else sql

    @staticmethod
    def _repeat_safe(sql, table):
        """ADD INDEX x -> /*try*/ DROP INDEX x; ADD INDEX x, and DROP INDEX x ->
        /*try*/ ADD INDEX x (its columns); DROP INDEX x (see the docstring)."""
        m = AUTO_ADD_RE.match(sql)
        if m:
            return f"/*try*/ ALTER TABLE {m.group(1)} DROP INDEX {m.group(2)}; {sql}"
        m = AUTO_CREATE_RE.match(sql)
        if m:
            return f"/*try*/ DROP INDEX {m.group(1)} ON {m.group(2)}; {sql}"
        m = AUTO_DROP_RE.match(sql)
        known = table.indexes.get(m.group(2).strip("`")) if m and table else None
        # an index on an expression (functional, multi-valued) has no column
        # names in INFORMATION_SCHEMA: it cannot be re-added from them
        if known and known[0] in READD and all(known[1]):
            cols = ", ".join(known[1])
            return (f"/*try*/ ALTER TABLE {m.group(1)} ADD {READD[known[0]]} {m.group(2)} ({cols}); {sql}")
        return sql


def load_queries(path, custom=None):
    templates = []
    with open(path) as f:
        for n, raw in enumerate(f, 1):
            line = raw.strip()
            if not line or line.startswith("--") or line.startswith("#"):
                continue
            weight = 1
            m = re.match(r"w=(\d+(?:\.\d+)?)\s+(.*)", line)
            if m:
                weight, line = float(m.group(1)), m.group(2)
            groups = []
            m = re.match(r"\[([a-z_][a-z0-9_]*(?:\s*,\s*[a-z_][a-z0-9_]*)*)\]\s+(.*)", line)
            if m:
                groups = [g.strip() for g in m.group(1).split(",")]
                line = m.group(2)
            line = line.rstrip(";").strip()
            if weight > 0:
                t = Template(line, weight, f"{path}:{n}", custom)
                t.groups = groups
                templates.append(t)
    if not templates:
        raise TemplateError(f"{path}: no statements")
    return templates
