"""Result checks for the fulltext feature.

match_equals_scan: MATCH ... AGAINST('+word' IN BOOLEAN MODE) must return
exactly the rows a plain scan says contain the word:
  - default parser: the word as a whole token in one of the index's columns,
    i.e. REGEXP '\\bword\\b' (case-insensitive, like the collation);
  - ngram parser: the word anywhere in a column, i.e. LIKE '%word%'.
The words come from blanks.CHECK_WORDS, chosen so that this scan is exactly
what the parsers index (no stopwords, 3 letters or more, no stopword bigrams).

InnoDB FULLTEXT is not fully snapshot-consistent: the index changes when a
transaction commits, while the rows are read as of the snapshot. So a row
written after the snapshot began can legitimately disagree. Rows are compared
by their indexed text, not by key (pstress drops primary keys as it runs, so
most of its tables have none): MATCH and the scan each give a multiset of
texts. A difference counts only if it is still there in a fresh snapshot and
the scan found that text the same number of times in both snapshots (the rows
holding it did not change). Anything else is "no verdict".

check_table_ok: CHECK TABLE on a table with a FULLTEXT index must say OK.

Both checks work on the feature's own tables and on pstress's tables that
carry one of our fx_ft indexes (read only: checks never change pstress tables).
"""

import importlib.util
import os
import re
from collections import Counter

from pstress_ext.feature import check, on_change

_spec = importlib.util.spec_from_file_location(
    "fulltext_words", os.path.join(os.path.dirname(__file__), "blanks.py"))
_words = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_words)
CHECK_WORDS = _words.CHECK_WORDS

MAX_ROWS = 20000
FT_RE = re.compile(r"FULLTEXT KEY `(\w+)` \(([^)]*)\)(?: /\*!50100 WITH PARSER `(\w+)` \*/)?")


def fulltext_tables(ctx):
    """(table, index name) pairs: our own tables, and pstress tables with an fx_ index."""
    return [(t, i) for t in ctx.tables() + ctx.pstress_tables()
            for i in t.indexes_of_type("fulltext")]


def index_definition(ctx, table, index):
    """(columns, parser) of a FULLTEXT index, from SHOW CREATE TABLE."""
    ddl = ctx.query(f"SHOW CREATE TABLE {table}")[0][1]
    for name, cols, parser in FT_RE.findall(ddl):
        if name == index:
            return [c.strip().strip("`") for c in cols.split(",")], (parser or "default")
    ctx.no_verdict("index changed")


def pick(ctx):
    pairs = fulltext_tables(ctx)
    if not pairs:
        ctx.no_verdict("no table has a FULLTEXT index")
    return ctx.rng.choice(pairs)


def contains(parser, col, word):
    if parser == "ngram":
        return f"{col} LIKE '%{word}%'"
    return f"{col} REGEXP '\\\\b{word}\\\\b'"


def both(ctx, t, index, word, expect=None):
    """(rows, columns, parser, MATCH texts, scan texts), read inside the
    caller's snapshot, texts as Counters of tuples."""
    rows = ctx.value(f"SELECT COUNT(*) FROM {t.name}")
    if rows > MAX_ROWS:
        ctx.no_verdict("table too big")
    definition = index_definition(ctx, t.name, index)   # after the first read: MDL holds it
    if expect is not None and definition != expect:
        ctx.no_verdict("index changed")
    cols, parser = definition
    col_list = ", ".join(cols)
    # FORCE INDEX: with several FULLTEXT indexes on the same columns (say one
    # ngram, one default) the server picks one itself, and MATCH then answers
    # with that index's parser, not the one this check judges by
    ft = ctx.query(f"SELECT {col_list} FROM {t.name} FORCE INDEX ({index}) "
                   f"WHERE MATCH({col_list}) AGAINST('+{word}' IN BOOLEAN MODE)")
    scan = ctx.query(f"SELECT {col_list} FROM {t.name} WHERE ("
                     + " OR ".join(contains(parser, c, word) for c in cols) + ")")
    return rows, cols, parser, Counter(map(tuple, ft)), Counter(map(tuple, scan))


def indexable(ctx, parser, word):
    """Whether the server's current settings index `word` (else no verdict:
    MATCH would find nothing whatever the rows hold)."""
    if parser == "ngram":
        n = int(ctx.value("SELECT @@ngram_token_size"))
        if len(word) < n:
            ctx.no_verdict(f"ngram_token_size={n} is longer than the check word")
        return
    lo = int(ctx.value("SELECT @@innodb_ft_min_token_size"))
    hi = int(ctx.value("SELECT @@innodb_ft_max_token_size"))
    if not lo <= len(word) <= hi:
        ctx.no_verdict(f"innodb_ft_min/max_token_size={lo}/{hi} do not index {len(word)}-letter words")


def differences(ft, scan):
    return {text: ft[text] - scan[text] for text in set(ft) | set(scan) if ft[text] != scan[text]}


@check(every=10)
def match_equals_scan(ctx):
    t, index = pick(ctx)
    word = ctx.rng.choice(CHECK_WORDS)
    with ctx.consistent():
        rows, cols, parser, ft, scan = both(ctx, t, index, word)
    indexable(ctx, parser, word)
    first = differences(ft, scan)
    if not first:
        return
    # the second look and the failure in one snapshot: the repro file then
    # holds exactly the rows this look judged (ctx.fail reads them in it)
    with ctx.consistent():
        rows2, _, _, ft2, scan2 = both(ctx, t, index, word, expect=(cols, parser))
        second = differences(ft2, scan2)
        persists = {text: n for text, n in first.items()
                    if second.get(text) == n and scan[text] == scan2[text]}
        if not persists:
            ctx.no_verdict("the difference did not persist")
        report(ctx, t, index, word, rows, cols, parser, scan, persists)


def report(ctx, t, index, word, rows, cols, parser, scan, persists):
    examples = [{"text": [str(x)[:120] for x in text],
                 "match_minus_scan": n, "scan_rows": scan[text]}
                for text, n in list(persists.items())[:5]]
    col_list = ", ".join(cols)
    ctx.fail(f"MATCH('+{word}') and a scan disagree on {len(persists)} text(s), in two snapshots",
             table=t.name, index=index, columns=cols, parser=parser, word=word,
             table_rows=rows, texts=examples,
             match_sql=f"SELECT {col_list} FROM {t.name} FORCE INDEX ({index}) WHERE MATCH({col_list}) "
                       f"AGAINST('+{word}' IN BOOLEAN MODE)",
             repro=dict(table=t.name,
                        query=f"SELECT {col_list} FROM {t.name} FORCE INDEX ({index}) WHERE MATCH({col_list}) "
                              f"AGAINST('+{word}' IN BOOLEAN MODE) ORDER BY {col_list}",
                        expect=f"SELECT {col_list} FROM {t.name} WHERE ("
                               + " OR ".join(contains(parser, c, word) for c in cols)
                               + f") ORDER BY {col_list}"))


@on_change
def rebuild_fulltext_indexes(ctx):
    """A depends_on setting changed since the indexes were built: rebuild the
    feature's own tables (and with them their FULLTEXT indexes) and drop our
    fx_ft indexes from pstress's tables (the [ddl] lines add them back)."""
    for t in ctx.tables():
        if t.indexes_of_type("fulltext"):
            ctx.query(f"ALTER TABLE {t.name} ENGINE=InnoDB")
    for t in ctx.pstress_tables():
        for index in t.indexes_of_type("fulltext"):
            if index.startswith("fx_"):
                ctx.db.try_run(f"ALTER TABLE {t.name} DROP INDEX {index}", ctx.feature.name)


@check(every=30)
def check_table_ok(ctx):
    t, index = pick(ctx)
    bad = ctx.check_table(t.name)
    if bad:
        ctx.fail("CHECK TABLE reports a problem on a table with a FULLTEXT index",
                 table=t.name, index=index, result=" | ".join(bad)[:500])
