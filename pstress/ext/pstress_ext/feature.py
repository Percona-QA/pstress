"""Loading one feature folder:

    features/<name>/feature.yaml   settings (see features/README.md)
    features/<name>/queries.sql    random statements with {blanks}
    features/<name>/checks.py      optional result checks, written with @check
    features/<name>/blanks.py      optional blanks of the feature's own, @blank
"""

import contextlib
import importlib.util
import json
import os
import re
import sys
import threading
import time

import yaml

from . import repro as repro_module
from . import template as template_module
from .guard import check_line
from .schema import PSTRESS_PREFIX
from .template import load_queries

_registered_checks = []

# SET PERSIST writes mysqld-auto.cnf in the datadir, which every later trial reuses
PERSIST_RE = re.compile(r"\bSET\s+(?:PERSIST|PERSIST_ONLY)\b|@@(?:PERSIST|PERSIST_ONLY)\.", re.I)
PERSIST_WHY = ("SET PERSIST would carry into every later trial (the datadir is reused); use SET GLOBAL")


# expected errors every feature gets without listing them in feature.yaml
EXPECTED_ALWAYS = {
    1205: "lock wait timeout (concurrent sessions)",
    1213: "deadlock (concurrent sessions)",
}
# ... when it uses pstress's tables or runs in pstress's threads: pstress keeps
# changing its tables between the schema snapshot and the statement
EXPECTED_PSTRESS = {
    1146: "table dropped by pstress meanwhile",
    1054: "column renamed or dropped by pstress meanwhile",
    1072: "key column renamed or dropped by pstress meanwhile",
    1814: "tablespace discarded by pstress",
    1412: "table altered after one of pstress's transactions began",
}
# ... when it has index DDL or try steps: an index may already be there (ADD)
# or already gone (DROP), from a try step or another session
EXPECTED_REPEAT_SAFE = {
    1091: "the index is not there (a try step, or dropped meanwhile)",
    1061: "the index name is already used (a try step, or added meanwhile)",
    1176: "FORCE/USE INDEX names an index dropped meanwhile",
}


def on_change(fn):
    """Mark a function in checks.py to run at the start of a trial when a
    setting in the feature's depends_on: changed since its data was written,
    for example to rebuild indexes:

        @on_change
        def rebuild(ctx):
            ...
    """
    fn.on_change = True
    _registered_checks.append(fn)
    return fn


def check(every=30):
    """Mark a function in checks.py as a check, run every `every` seconds:

        @check(every=30)
        def my_check(ctx):
            ...
    """
    def wrap(fn):
        fn.every = every
        _registered_checks.append(fn)
        return fn
    return wrap


class NoVerdict(Exception):
    """Raised by ctx.no_verdict(): the check could not decide this time."""


class Feature:
    ALLOWED_KEYS = {"description", "requires", "table_prefix", "setup",
                    "session", "expected_errors", "known_bugs", "max_rows", "requires_sql", "run_in",
                    "isolated_tables", "isolated_expected_errors", "pstress_tables", "repeat_safe_ddl",
                    "pstress_indexes",
                    "weights", "options",   # options: is the old name of weights:
                    "mysqld",               # read by pstress-run.py (ext/mysqld_opts.py), not the runner
                    "depends_on"}           # settings the feature's stored data depends on (server.py)

    def __init__(self, folder):
        self.folder = folder
        self.name = os.path.basename(folder.rstrip("/"))
        path = os.path.join(folder, "feature.yaml")
        with open(path) as f:
            cfg = yaml.safe_load(f) or {}
        unknown = set(cfg) - self.ALLOWED_KEYS
        if unknown:
            raise ValueError(f"{path}: unknown setting(s) {sorted(unknown)}")
        self.description = cfg.get("description", "")
        self.requires = list(cfg.get("requires") or [])
        # the feature's own probes: each statement must return at least one row
        self.requires_sql = list(cfg.get("requires_sql") or [])
        self.table_prefix = cfg.get("table_prefix") or f"fx_{self.name}_"
        self.setup = list(cfg.get("setup") or [])
        self.session = list(cfg.get("session") or [])
        # mysqld: startup options; pstress-run.py applies them, the runner only checks the shape
        self.mysqld = [str(x).strip() for x in (cfg.get("mysqld") or [])]
        # depends_on: global variables the feature's stored data (rows, indexes)
        # depends on; the runner compares them with what the data was written under
        self.depends_on = [str(x).strip().lower().replace("-", "_") for x in (cfg.get("depends_on") or [])]
        for x in self.depends_on:
            if not re.fullmatch(r"[a-z0-9_]+", x):
                raise ValueError(f"{path}: depends_on: {x!r} is not a server variable name")
        for sql in self.setup + self.session:
            if PERSIST_RE.search(sql):
                raise ValueError(f"{path}: {sql!r}: {PERSIST_WHY}")
        for x in self.mysqld:
            if not re.match(r"^--[A-Za-z0-9][A-Za-z0-9_-]*(=.*)?$", x):
                raise ValueError(f"{path}: mysqld: {x!r} is not a mysqld option (write --name=value)")
        # expected_errors: {code: reason}; the reason is documentation only
        self.expected_errors = {int(k): v for k, v in (cfg.get("expected_errors") or {}).items()}
        self._yaml_expected = dict(self.expected_errors)
        # known_bugs: {code: "which bug"}: errors a known server bug causes.
        # Not expected (the feature did nothing wrong), not unexpected (we
        # know why): counted on their own line, named after the bug.
        self.known_bugs = {int(k): str(v) for k, v in (cfg.get("known_bugs") or {}).items()}
        # tables that some lines damage on purpose ({table:NAME}); ordinary
        # {table} lines and the checks never use them, and their statements are
        # counted apart, as "<feature>/isolated", with their own expected errors
        self.isolated = set((cfg.get("isolated_tables") or {}).keys())
        for name in self.isolated:
            if not name.startswith(self.table_prefix):
                raise ValueError(f"{path}: isolated table {name} must start with {self.table_prefix}")
        self.isolated_expected_errors = {int(k): v for k, v in
                                         (cfg.get("isolated_expected_errors") or {}).items()}
        # keep each table at about this many rows (oldest rows are trimmed)
        self.max_rows = int(cfg["max_rows"]) if cfg.get("max_rows") else None
        # where queries.sql statements run: on the runner's own sessions, or fed
        # to pstress-ps, which runs them in its threads and transactions
        # pstress's own tables (tt_N) may be used through {pstress_table}; what a
        # line may do to them is limited (pstress_ext/guard.py)
        self.pstress_tables = bool(cfg.get("pstress_tables", False))
        # default: in pstress's threads, as pstress's own statements run;
        # run_in: runner puts them on the runner's own connections instead
        self.run_in = cfg.get("run_in", "pstress")
        if self.run_in not in ("runner", "pstress"):
            raise ValueError(f"{path}: run_in must be runner or pstress, not {self.run_in!r}")
        if self.table_prefix.startswith(PSTRESS_PREFIX):
            raise ValueError(f"{path}: table_prefix {self.table_prefix!r} is pstress's; "
                             "use pstress_tables: true and {pstress_table} instead")
        self.blanks = self._load_module("blanks.py", template_module._registered_blanks, dict)
        self.queries = load_queries(os.path.join(folder, "queries.sql"), self.blanks)
        # a feature that only works on pstress's tables needs no tables of its own
        if not cfg.get("table_prefix") and not self.pstress_tables:
            raise ValueError(f"{path}: table_prefix is required (or pstress_tables: true)")
        # index DDL lines are made repeat-safe (template.py) unless turned off
        self.repeat_safe_ddl = bool(cfg.get("repeat_safe_ddl", True))
        if not self.repeat_safe_ddl:
            for t in self.queries:
                if t.auto_try:
                    t.auto_try = t.multi = t.tolerant = False
        # read-only lines may search through pstress's own indexes (e.g. the
        # HNSW index of its vector tables); lines that change something never
        self.pstress_indexes = bool(cfg.get("pstress_indexes", False))
        if self.pstress_indexes and not self.pstress_tables:
            raise ValueError(f"{path}: pstress_indexes: true needs pstress_tables: true")
        for t in self.queries:
            t.theirs = self.pstress_indexes and t.read_only
            if t.uses_pstress and not self.pstress_tables:
                raise ValueError(f"{t.where}: {{pstress_table}} needs pstress_tables: true in {path}")
            problem = check_line(t, self.run_in)
            if problem:
                raise ValueError(f"{t.where}: {problem}")
        self._set_expected()
        if "weights" in cfg and "options" in cfg:
            raise ValueError(f"{path}: use weights: (options: is its old name), not both")
        self.weights = self._parse_weights(cfg.get("weights") or cfg.get("options") or {}, path)
        # A [tag] in queries.sql is a weight by itself (default 1); feature.yaml
        # lists it under weights: only to give another default or a help text.
        # The runner logs every feature's knobs at the start, so a typo shows.
        for g in sorted({g for t in self.queries for g in t.groups} - set(self.weights)):
            self.weights[g] = {"default": 1.0, "help": ""}
        # run-wide switch (runner --no-pstress-tables, pstress-run
        # FEATURE_PSTRESS_TABLES=0): keep off pstress's tables, to narrow a failure
        self.pstress_off = False
        self.weight_values = {k: o["default"] for k, o in self.weights.items()}
        self.apply_weights({})
        self.checks = self._load_checks()

    @staticmethod
    def _parse_weights(raw, path):
        """weights: {name: {default: N, help: "..."}} or {name: N}."""
        out = {}
        for name, spec in raw.items():
            if not isinstance(spec, dict):
                spec = {"default": spec}
            if "choices" in spec:
                raise ValueError(f"{path}: weight {name!r}: choices: was removed with random "
                                 f"weights; keep default and help")
            unknown = set(spec) - {"default", "help"}
            if unknown or not re.fullmatch(r"[a-z_][a-z0-9_]*", str(name)):
                raise ValueError(f"{path}: weight {name!r}: name [a-z_0-9], keys default/help")
            try:
                default = float(spec.get("default", 1))
            except (TypeError, ValueError):
                raise ValueError(f"{path}: weight {name}: default must be a number")
            if default < 0:
                raise ValueError(f"{path}: weight {name}: default must be >= 0")
            out[name] = {"default": default, "help": str(spec.get("help", ""))}
        return out

    def apply_weights(self, values):
        """Set tag weights ({name: number}); every line's effective weight is
        its w= times the weights of its tags."""
        for name, v in values.items():
            if name not in self.weights:
                raise ValueError(f"feature {self.name}: no weight {name!r} "
                                 f"(it has: {', '.join(sorted(self.weights)) or 'none'})")
            if v < 0:
                raise ValueError(f"feature {self.name}: weight {name} must be >= 0")
            self.weight_values[name] = float(v)
        for t in self.queries:
            t.eff = t.weight
            for g in t.groups:
                t.eff *= self.weight_values[g]
            if self.pstress_off and t.uses_pstress:
                t.eff = 0

    def keep_off_pstress_tables(self):
        """Lines on {pstress_table} stop and checks see no pstress tables
        (runner --no-pstress-tables); the feature's own tables go on."""
        self.pstress_off = True
        self.apply_weights({})

    def _set_expected(self):
        """Errors any feature can meet are expected without listing them; the
        feature's own expected_errors add to them (and their reasons win)."""
        builtin = dict(EXPECTED_ALWAYS)
        if self.pstress_tables or self.run_in == "pstress":
            builtin.update(EXPECTED_PSTRESS)
        if any(t.tolerant or t.index_ddl for t in self.queries):
            builtin.update(EXPECTED_REPEAT_SAFE)
        self.expected_errors = {**builtin, **self._yaml_expected}

    def set_run_in(self, run_in):
        """Run this feature's lines somewhere else than its feature.yaml says
        (runner --run-in / pstress-run FEATURE_RUN_IN). The guard is checked
        again: writes to pstress's tables still need run_in: pstress."""
        if run_in not in ("runner", "pstress"):
            raise ValueError(f"{self.name}: run_in must be runner or pstress, not {run_in!r}")
        for t in self.queries:
            problem = check_line(t, run_in)
            if problem:
                raise ValueError(f"{self.name}: cannot run in {run_in}: {t.where}: {problem}")
        self.run_in = run_in
        self._set_expected()

    def _load_checks(self):
        loaded = self._load_module("checks.py", _registered_checks, list)
        self.on_change = [fn for fn in loaded if getattr(fn, "on_change", False)]
        return [fn for fn in loaded if not getattr(fn, "on_change", False)]

    def _load_module(self, filename, registry, kind):
        """Run the feature's checks.py or blanks.py; return what it registered."""
        path = os.path.join(self.folder, filename)
        if not os.path.exists(path):
            return kind()
        if kind is dict:
            registry.clear()
        before = len(registry)
        # the features folder is importable, so features can share helpers:
        # from vector_hnsw.hnsw_checks import ...
        root = os.path.dirname(os.path.abspath(self.folder.rstrip("/")))
        if root not in sys.path:
            sys.path.append(root)
        spec = importlib.util.spec_from_file_location(
            f"feature_{self.name}_{filename[:-3]}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return dict(registry) if kind is dict else registry[before:]


def stats_name(feature, template):
    """Name the statements of `template` are counted under in summary.txt."""
    if template.named_table and template.named_table in feature.isolated:
        return feature.name + "/isolated"
    return feature.name


def known_bugs_by_name(features):
    """{stats name: {code: bug}} for Stats, isolated tables included."""
    out = {}
    for f in features:
        out[f.name] = f.known_bugs
        if f.isolated:
            out[f.name + "/isolated"] = f.known_bugs
    return out


def expected_errors_by_name(features):
    """{stats name: expected error codes} for Db, isolated tables included."""
    out = {}
    for f in features:
        out[f.name] = f.expected_errors
        if f.isolated:
            out[f.name + "/isolated"] = {**f.expected_errors, **f.isolated_expected_errors}
    return out


def stats_names(features):
    return [n for f in features for n in ([f.name] + ([f.name + "/isolated"] if f.isolated else []))]


class CheckContext:
    """What a check function gets as `ctx`."""

    def __init__(self, feature, check_name, db, schema, rng, stats, fail_file):
        self.feature = feature
        self.check_name = check_name
        self.db = db
        self.schema = schema
        self.rng = rng
        self.stats = stats
        self._fail_file = fail_file
        self._fail_lock = threading.Lock()

    # -- reading ----------------------------------------------------------
    def tables(self):
        """This feature's tables, as they are right now (isolated tables left out)."""
        return [t for t in self.schema.tables(self.feature.table_prefix)
                if t.name not in self.feature.isolated]

    def weight(self, name):
        """The value of one of the feature's tag weights for this trial."""
        return self.feature.weight_values[name]

    option = weight     # old name

    def pstress_tables(self):
        """pstress's own tables (tt_N), if the feature set pstress_tables: true.
        Read them; never change them from a check."""
        if not self.feature.pstress_tables or self.feature.pstress_off:
            return []
        return self.schema.tables(PSTRESS_PREFIX)

    def query(self, sql):
        """Rows of a statement; any error makes this round 'no verdict'."""
        rows = self.db.try_run(sql, self.feature.name)
        if rows is None:
            self.no_verdict("statement failed")
        return rows

    def value(self, sql):
        rows = self.query(sql)
        return rows[0][0] if rows else None

    def vector(self, dim):
        nums = [f"{self.rng.uniform(-1, 1):.4f}" for _ in range(dim)]
        return "STRING_TO_VECTOR('[" + ",".join(nums) + "]')"

    # -- verdicts ---------------------------------------------------------
    # CHECK TABLE messages that mean "pstress or another session was busy with
    # the table", not "the table is damaged"
    CHECK_TABLE_BUSY = re.compile(r"doesn't exist|is being altered|was not locked|"
                                  r"Lock wait timeout|Deadlock found|Tablespace is missing|"
                                  r"Tablespace has been discarded", re.I)

    def check_table(self, table):
        """Run CHECK TABLE and return its error/warning messages ([] when the
        table is fine). A table that is busy (lock wait, deadlock, being
        altered, dropped or discarded meanwhile) gives no verdict instead, so a
        check written as `if ctx.check_table(t): ctx.fail(...)` only fails on
        real damage."""
        rows = self.query(f"CHECK TABLE {table}")
        # rows: (Table, Op, Msg_type, Msg_text)
        bad = [str(r[3]) for r in rows if str(r[2]).lower() in ("error", "warning")]
        last = (str(rows[-1][2]).lower(), str(rows[-1][3]).lower()) if rows else None
        if last != ("status", "ok") and not bad:
            bad = [str(rows[-1][3]) if rows else "CHECK TABLE returned nothing"]
        if any(self.CHECK_TABLE_BUSY.search(m) for m in bad):
            self.no_verdict("table busy during CHECK TABLE")
        return bad

    def no_verdict(self, reason):
        """Stop this round without a verdict (counted, not a failure)."""
        raise NoVerdict(reason)

    REPROS_PER_CHECK = 3      # repro files per check per trial

    @contextlib.contextmanager
    def consistent(self):
        """Run the block in one consistent snapshot:

            with ctx.consistent():
                n = ctx.value(...)        # every read sees the same moment
                if wrong:
                    ctx.fail(..., repro=...)

        A ctx.fail(repro=...) inside the block reads the table's rows in this
        same snapshot, so the repro file holds exactly what the check judged;
        the file is verified after the block's COMMIT, so pstress is not kept
        waiting on the table meanwhile."""
        self._snapshot_us = time.time_ns() // 1000    # the history replay stops here
        self.query("START TRANSACTION WITH CONSISTENT SNAPSHOT")
        self._in_snapshot = True
        try:
            yield
        finally:
            self._in_snapshot = False
            self.db.try_run("COMMIT")
            pending, self._pending = self._pending, []
            for record, message, repro, read in pending:
                record.update(self._write_repro(message, repro, read))
                self._record(record)

    _in_snapshot = False
    _pending = ()

    def fail(self, message, repro=None, **details):
        """Report a wrong result. The trial is then kept, like a crash.
        repro=dict(table=, query=, expect=, session=[...]) also writes
        features/repro/<feature>.<check>.<n>.sql: the table's rows and the
        failing query, checked once more on a copy (see pstress_ext/repro.py)."""
        record = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "time_us": time.time_ns() // 1000,
                  "feature": self.feature.name, "check": self.check_name,
                  "message": message, **{k: str(v) for k, v in details.items()}}
        if self._in_snapshot:
            record["snapshot_us"] = self._snapshot_us
        self.failed = True
        wanted = repro and self.stats.repros_written(self.feature.name, self.check_name) < self.REPROS_PER_CHECK
        if wanted and self._in_snapshot:
            # read the rows now, in the check's snapshot; verify after COMMIT
            try:
                read = repro_module.read_table(lambda sql: self.db.run(sql, self.feature.name),
                                               self.db.database, repro["table"])
            except Exception:
                # e.g. a deadlock reading the dictionary: read again after the
                # COMMIT, in a new snapshot (the header then says so)
                self._pending = list(self._pending) + [(record, message, repro, None)]
                return
            if read is None:
                record["repro"] = "not written (table too big)"
                self._record(record)
                return
            self._pending = list(self._pending) + [(record, message, repro, read)]
            return
        if wanted:
            record.update(self._write_repro(message, repro, None))
        self._record(record)

    def _record(self, record):
        with self._fail_lock:
            with open(self._fail_file, "a") as f:
                f.write(json.dumps(record) + "\n")

    failed = False

    def _write_repro(self, message, repro, read):
        header = [f"PStress Extension Framework repro: {self.feature.name}.{self.check_name}",
                  # run id and trial number; the trial moves from rundirs/ to runs/ when it ends
                  "trial: runs/" + "/".join(os.path.abspath(self._fail_file).split(os.sep)[-4:-2]),
                  f"failure: {message}"]
        try:
            with open(os.path.join(os.path.dirname(self._fail_file), "mysqld.txt")) as f:
                opts = " ".join(l.strip() for l in f if l.strip())
            if opts:
                header.append(f"mysqld options from features (start the server with them): {opts}")
        except OSError:
            pass
        try:
            path, reproduced = repro_module.write(
                os.path.join(os.path.dirname(self._fail_file), "repro"), self.feature.name,
                self.check_name, header, repro["table"], repro["query"], repro["expect"],
                repro.get("session", ()), self.db.socket, self.db.database, read)
        except Exception as e:          # a repro must never stop the checks
            return {"repro": f"not written: {type(e).__name__}: {e}"[:200]}
        if path is None:
            return {"repro": "not written (table gone or too big)"}
        self.stats.repro(self.feature.name, self.check_name, reproduced)
        return {"repro": os.path.basename(path),
                "repro_reproduces": {True: "yes", False: "no", None: "not verified"}[reproduced]}
