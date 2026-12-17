"""What tables exist right now, read from INFORMATION_SCHEMA.

The runner never keeps its own idea of the schema: other threads (and the C++
pstress) add and drop tables, columns and indexes all the time. A background
thread re-reads INFORMATION_SCHEMA every second; statements pick from the
latest snapshot and simply get an error if it went stale in between.

With a feature that sets pstress_tables: true, pstress's own tables (tt_N) are
read too. pstress owns them: only indexes whose name starts with OUR_PREFIX
(fx_) are ours, and only those are offered to {index:...} blanks, except to
read-only lines of a feature with pstress_indexes: true (and to checks that ask).
"""

import re
import threading
import time

from .db import StatementError

DIM_RE = re.compile(r"vector\((\d+)\)", re.I)
LEN_RE = re.compile(r"\((\d+)\)")
GENERATED_RE = re.compile(r"\b(VIRTUAL|STORED) GENERATED\b", re.I)   # not DEFAULT_GENERATED
# INFORMATION_SCHEMA does not show Percona column compression; SHOW CREATE TABLE does
COMPRESSED_RE = re.compile(r"^\s*`([^`]+)` .*\bCOLUMN_FORMAT COMPRESSED\b", re.M)
PSTRESS_PREFIX = "tt_"      # pstress names its tables tt_1, tt_2_p, tt_3_fk, ...
OUR_PREFIX = "fx_"          # indexes (and columns) a feature adds to pstress's tables
# {column:text} / {columns:text:...}: any character column
TYPE_GROUPS = {"text": {"char", "varchar", "tinytext", "text", "mediumtext", "longtext"}}


def type_matches(data_type, wanted):
    return data_type in TYPE_GROUPS.get(wanted, {wanted})


class Table:
    def __init__(self, name):
        self.name = name
        self.columns = {}       # name -> (data_type, column_type), lower case
        self.indexes = {}       # name -> (index_type, [columns]), type lower case
        self.max_id = 0         # AUTO_INCREMENT - 1, 0 if unknown
        self.pstress = name.startswith(PSTRESS_PREFIX)   # owned by pstress
        self.partitioned = False
        self.partitions = []    # [(name, method, description)] top level, in order
        self.generated = set()  # VIRTUAL / STORED generated columns
        self.auto_increment = set()  # AUTO_INCREMENT columns
        self.compressed = set()  # Percona COLUMN_FORMAT COMPRESSED (pstress tables only)

    def columns_of_type(self, data_type, indexable=False):
        """Columns of that data type (or type group). On a pstress table never a
        generated column (it cannot be written, and FULLTEXT cannot index a
        virtual one), and with indexable=True never a compressed column (it
        cannot be in an index, error 7001)."""
        return [c for c, (t, _) in self.columns.items() if type_matches(t, data_type)
                and not (self.pstress and c in self.generated)
                and not (indexable and c in self.compressed)]

    def indexes_of_type(self, index_type, theirs=False):
        """Indexes of that type; on a pstress table only ours (fx_...), or with
        theirs=True pstress's own as well (for reading: searches and checks)."""
        return [i for i, (t, _) in self.indexes.items() if t == index_type
                and (theirs or not self.pstress or i.startswith(OUR_PREFIX))]

    @property
    def pk(self):
        """Primary key columns ([] if none)."""
        return list(self.indexes.get("PRIMARY", ("", []))[1])

    def char_length(self, column):
        """Maximum length of a CHAR/VARCHAR column, None for other types."""
        m = LEN_RE.search(self.columns.get(column, ("", ""))[1])
        return int(m.group(1)) if m else None

    def dim(self, column):
        m = DIM_RE.search(self.columns.get(column, ("", ""))[1])
        return int(m.group(1)) if m else 0


class Schema:
    def __init__(self, db, database, prefixes):
        self.db = db
        self.database = database
        self.prefixes = list(prefixes)   # add PSTRESS_PREFIX to read pstress's tables
        self._tables = {}
        self._lock = threading.Lock()

    def tables(self, prefix=None):
        with self._lock:
            tabs = list(self._tables.values())
        if prefix is not None:
            tabs = [t for t in tabs if t.name.startswith(prefix)]
        return tabs

    def refresh(self):
        # "_" is a LIKE wildcard: escape it, so tt_ does not match tta1
        like = " OR ".join("table_name LIKE '" + p.replace("_", "\\_") + "%'"
                           for p in self.prefixes) or "FALSE"
        where = f"table_schema = '{self.database}' AND ({like})"
        try:
            cols = self.db.run(
                "SELECT table_name, column_name, data_type, column_type, extra "
                f"FROM information_schema.columns WHERE {where} "
                "ORDER BY table_name, ordinal_position", "schema")
            idx = self.db.run(
                "SELECT table_name, index_name, index_type, column_name "
                f"FROM information_schema.statistics WHERE {where} "
                "ORDER BY table_name, index_name, seq_in_index", "schema")
            ai = self.db.run(
                "SELECT table_name, auto_increment FROM information_schema.tables "
                f"WHERE {where}", "schema")
            parts = self.db.run(
                "SELECT DISTINCT table_name, partition_name, partition_ordinal_position, "
                "partition_method, partition_description FROM information_schema.partitions "
                f"WHERE {where} AND partition_name IS NOT NULL "
                "ORDER BY table_name, partition_ordinal_position", "schema")
        except StatementError:
            return False
        tables = {}
        for t, c, dt, ct, extra in cols:
            table = tables.setdefault(t, Table(t))
            table.columns[c] = (dt.lower(), ct.lower())
            if GENERATED_RE.search(extra or ""):
                table.generated.add(c)
            if "auto_increment" in (extra or "").lower():
                table.auto_increment.add(c)
        for t, i, it, c in idx:
            if t in tables:
                tables[t].indexes.setdefault(i, (it.lower(), []))[1].append(c)
        for t, a in ai:
            if t in tables and a:
                tables[t].max_id = int(a) - 1
        for t, name, _, method, desc in parts:
            if t in tables:
                tables[t].partitioned = True
                tables[t].partitions.append((name, (method or "").upper(), desc))
        self._read_compressed([t for t in tables.values() if t.pstress])
        with self._lock:
            self._tables = tables
        return True

    def _read_compressed(self, pstress_tables):
        """Compressed columns of pstress's tables, from SHOW CREATE TABLE (one
        small statement per table; the schema session waits at most 1 s for a
        lock, and a table it cannot read keeps what was known before)."""
        with self._lock:
            before = {n: t.compressed for n, t in self._tables.items()}
        for t in pstress_tables:
            try:
                ddl = self.db.run(f"SHOW CREATE TABLE {t.name}", "schema")[0][1]
                t.compressed = set(COMPRESSED_RE.findall(ddl))
            except (StatementError, IndexError):
                t.compressed = set(before.get(t.name, ()))

    def read_now(self, stop_event, stats=None):
        """One schema read now (reconnecting first if needed), timed into stats."""
        if self.db.conn is None:
            self.db.connect(stop_event)
        began = time.monotonic()
        self.refresh()
        if stats is not None:
            stats.timed("schema read", time.monotonic() - began)

    def keep_fresh(self, stop_event, every=1.0, stats=None):
        while not stop_event.is_set():
            self.read_now(stop_event, stats)
            stop_event.wait(every)
