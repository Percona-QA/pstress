"""What a feature may do to pstress's own tables (tt_N).

pstress builds every statement from its in-memory model of its tables, so a
feature must never change anything pstress knows about. Allowed on a
{pstress_table}:

  read        SELECT ..., EXPLAIN ..., CHECK TABLE {pstress_table}, and SET ...
              (a variable whose value names the table, e.g. innodb_ft_aux_table)
  write       ALTER TABLE {pstress_table} ADD [FULLTEXT|UNIQUE] INDEX|KEY fx_... (...)
              ALTER TABLE {pstress_table} DROP INDEX|KEY fx_...  (or {index:TYPE},
                  which on a pstress table only ever names one of our indexes)
              CREATE [FULLTEXT|UNIQUE] INDEX fx_... ON {pstress_table} (...)
              DROP INDEX fx_... ON {pstress_table}
              UPDATE {pstress_table} SET <character column> = ... [WHERE|ORDER BY|LIMIT ...]
                  (every SET target a {column:T} blank with T a character type)
              OPTIMIZE TABLE / ANALYZE TABLE {pstress_table}
  ALTER clauses may add ALGORITHM=... and LOCK=...; ADD INDEX may add WITH PARSER.

Writes must run in pstress's threads (run_in: pstress): pstress owns the tables.
Literal pstress table names (tt_3) are refused in every line.
"""

import re

from .schema import TYPE_GROUPS
from .template import steps

PT = r"\{pstress_table(?::[^}]*)?\}"
IDX = r"(?:fx_[\w{}:\-|]*|\{index:[^}]*\})"
OPT = r"(?:ALGORITHM|LOCK)\s*=?\s*\w+"
LITERAL_RE = re.compile(r"(?<![\w{])tt_\d", re.I)
# pstress-ps's grammar action rewrites T1, T2, ... anywhere in a line (same as feed.PLACEHOLDER_RE)
PLACEHOLDER_RE = re.compile(r"T\d")
PERSIST_RE = re.compile(r"\bSET\s+(?:PERSIST|PERSIST_ONLY)\b|@@(?:PERSIST|PERSIST_ONLY)\.", re.I)
BLANK_RE = re.compile(r"\{[^{}]*\}")
TEXT_TYPES = TYPE_GROUPS["text"] | {"text"}

READ = [re.compile(p, re.I | re.S) for p in (
    r"^SELECT\b", r"^EXPLAIN\b", rf"^CHECK\s+TABLE\s+{PT}(\s+\w+)*$", r"^SET\s")]
WRITE = [re.compile(p, re.I | re.S) for p in (
    rf"^CREATE\s+(?:FULLTEXT\s+|UNIQUE\s+)?INDEX\s+{IDX}\s+ON\s+{PT}\s*\(.*\)(?:\s+WITH\s+PARSER\s+\w+)?(?:\s+{OPT})*$",
    rf"^DROP\s+INDEX\s+{IDX}\s+ON\s+{PT}(?:\s+{OPT})*$",
    rf"^(?:OPTIMIZE|ANALYZE)\s+(?:NO_WRITE_TO_BINLOG\s+|LOCAL\s+)?TABLE\s+{PT}$")]
ALTER_RE = re.compile(rf"^ALTER\s+TABLE\s+{PT}\s+(.*)$", re.I | re.S)
ALTER_CLAUSES = [re.compile(p, re.I | re.S) for p in (
    rf"^ADD\s+(?:FULLTEXT\s+|UNIQUE\s+)?(?:INDEX|KEY)\s+{IDX}\s*\(.*\)(?:\s+WITH\s+PARSER\s+\w+)?$",
    rf"^DROP\s+(?:INDEX|KEY)\s+{IDX}$",
    rf"^{OPT}$")]
UPDATE_RE = re.compile(rf"^UPDATE\s+{PT}\s+SET\s+(.*?)(?:\s+(?:WHERE|ORDER\s+BY|LIMIT)\b.*)?$", re.I | re.S)
TARGET_RE = re.compile(r"^\{column:(\w+)\}\s*=", re.I)


def _top_level_commas(text):
    """Split on commas outside (), {} and quotes."""
    out, cur, depth, quoted = [], [], 0, False
    for ch in text:
        if ch == "'":
            quoted = not quoted
        elif not quoted and ch in "({":
            depth += 1
        elif not quoted and ch in ")}":
            depth -= 1
        if ch == "," and depth == 0 and not quoted:
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    out.append("".join(cur).strip())
    return out


def classify(step):
    """'read', 'write', or None (not allowed) for one statement on a pstress table."""
    s = " ".join(step.split())
    if any(r.match(s) for r in READ):
        return "read"
    if any(r.match(s) for r in WRITE):
        return "write"
    m = ALTER_RE.match(s)
    if m:
        clauses = _top_level_commas(m.group(1))
        if clauses and all(any(r.match(c) for r in ALTER_CLAUSES) for c in clauses):
            return "write"
        return None
    m = UPDATE_RE.match(s)
    if m:
        for a in _top_level_commas(m.group(1)):
            t = TARGET_RE.match(a)
            if not t or t.group(1).lower() not in TEXT_TYPES:
                return None
        return "write"
    return None


def check_line(template, run_in):
    """None if the line is allowed, else the reason it is refused."""
    if LITERAL_RE.search(template.text):
        return "names a pstress table literally (tt_N); use {pstress_table}"
    if PERSIST_RE.search(template.text):
        return ("SET PERSIST would carry into every later trial (the datadir is reused); "
                "use SET GLOBAL")
    if run_in == "pstress":
        m = PLACEHOLDER_RE.search(BLANK_RE.sub("", template.text))
        if m:
            return (f"contains {m.group(0)!r}: pstress-ps treats an upper-case T and a digit "
                    "anywhere in a fed line as its own table placeholder and rewrites it, so "
                    "such a line would never run; write it another way (e.g. lower case t1)")
    if not template.uses_pstress:
        return None
    writes = False
    for step, _ in steps(template.text):
        if not re.search(PT, step):
            continue
        kind = classify(step)
        if kind is None:
            return ("this statement is not allowed on a pstress table: a feature may only "
                    "read pstress's tables, add or drop its own fx_ indexes, update "
                    "character columns, or OPTIMIZE/ANALYZE/CHECK them (see pstress_ext/guard.py)")
        writes = writes or kind == "write"
    if writes and run_in != "pstress":
        return "writes to a pstress table must run in pstress's threads: set run_in: pstress"
    return None
