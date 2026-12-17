"""Offline tests: pstress_tables, the new blanks, blanks.py and the guard.\nRun: python3 ext/tests/test_pstress_tables.py"""
import glob, random, re, sys
import threading
import os
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from pstress_ext.schema import Table
from pstress_ext.template import Template, TemplateError, blank, _registered_blanks
from pstress_ext.guard import check_line
from pstress_ext.feature import Feature, CheckContext

ok = True
def expect(cond, msg):
    global ok
    print(("PASS " if cond else "FAIL ") + msg); ok &= bool(cond)

# fake pstress tables
t1 = Table("tt_1"); t1.columns = {"ipkey": ("int", "int"), "c1": ("varchar", "varchar(40)"), "c2": ("char", "char(10)"), "c3": ("text", "text"), "i1": ("int", "int")}
t1.indexes = {"PRIMARY": ("btree", ["ipkey"]), "tt_1i0": ("btree", ["i1"]), "fx_ft1": ("fulltext", ["c1", "c2"])}
t2 = Table("tt_2_p"); t2.columns = {"ipkey": ("int", "int"), "c1": ("varchar", "varchar(5)")}
t2.indexes = {"PRIMARY": ("btree", ["ipkey"]), "tt_2_pi1": ("fulltext", ["c1"])}   # pstress's own FT index
t3 = Table("tt_3"); t3.columns = {"d": ("double", "double")}; t3.indexes = {}
own = Table("fx_fts1"); own.columns = {"id": ("bigint", "bigint unsigned"), "body": ("text", "text")}
own.indexes = {"PRIMARY": ("btree", ["id"]), "ftb": ("fulltext", ["body"])}
P = [t1, t2, t3]
rng = random.Random(1)

expect(t1.pstress and not own.pstress, "tt_ tables are marked pstress, feature tables are not")
expect(t1.indexes_of_type("btree") == [], "pstress's own btree indexes are hidden from {index:btree}")
expect(t2.indexes_of_type("fulltext") == [], "pstress's own FULLTEXT index is hidden")
expect(t1.indexes_of_type("fulltext") == ["fx_ft1"], "our fx_ft1 index is visible")
expect(set(t1.columns_of_type("text")) == {"c1", "c2", "c3"}, "type group text = char/varchar/text")
expect(t1.pk == ["ipkey"] and t1.char_length("c1") == 40 and t1.char_length("c3") is None, "pk and char_length")

def fill(text, n=30, custom=None):
    t = Template(text, 1, "test:1", custom)
    return t, {t.fill(rng, [own], (), P) for _ in range(n)}

t, out = fill("SELECT {pk} FROM {pstress_table} WHERE MATCH({index_columns:fulltext}) AGAINST('x')")
expect(out == {"SELECT ipkey FROM tt_1 WHERE MATCH(c1, c2) AGAINST('x')"}, f"MATCH on our index only: {out}")
t, out = fill("ALTER TABLE {pstress_table} ADD FULLTEXT INDEX fx_ft2 ({columns:text:1-2})", 60)
tabs = {o.split("; ")[-1].split()[2] for o in out}
expect(tabs == {"tt_1", "tt_2_p"} and all(o for o in out), f"ADD FULLTEXT picks tables with text columns: {tabs}")
expect(any(", " in o for o in out), "{columns:text:1-2} sometimes gives two columns")
t, out = fill("ALTER TABLE {pstress_table:has=fulltext} DROP INDEX {index:fulltext}")
expect({o.split("; ")[-1] for o in out} == {"ALTER TABLE tt_1 DROP INDEX fx_ft1"}, f"has=fulltext + {{index}} only ours: {out}")
t, out = fill("SELECT * FROM {pstress_table:has=double}")
expect(out == {"SELECT * FROM tt_3"}, f"has=double column filter: {out}")
t, out = fill("SELECT * FROM {table} WHERE MATCH({index_columns:fulltext}) AGAINST('y')")
expect(out == {"SELECT * FROM fx_fts1 WHERE MATCH(body) AGAINST('y')"}, f"own tables unchanged: {out}")

@blank("words")
def words(b):
    n = b.char_length("varchar") or 20
    return "'" + "x" * min(n, 3) + "'"
custom = dict(_registered_blanks)
t, out = fill("UPDATE {pstress_table} SET {column:varchar} = {words} WHERE {pk} = {int:1-9}", custom=custom)
expect(all(o.startswith("UPDATE tt_") and "= 'xxx'" in o for o in out), f"feature blank with column length: {sorted(out)[:2]}")

# filters no= / not=partitioned, and compressed columns in index lines
tp = Table("tt_5_p"); tp.columns = {"c1": ("varchar", "varchar(20)")}; tp.indexes = {}; tp.partitioned = True
tc = Table("tt_6"); tc.columns = {"cz": ("varchar", "varchar(20)"), "c2": ("varchar", "varchar(20)")}
tc.indexes = {}; tc.compressed = {"cz"}
P2 = [t1, tp, tc]
tpl = Template("ALTER TABLE {pstress_table:no=fulltext,not=partitioned} ADD FULLTEXT INDEX fx_ft9 ({columns:text:1-2})", 1, "f:1")
out = {tpl.fill(rng, [], (), P2) for _ in range(40)}
expect(out == {"/*try*/ ALTER TABLE tt_6 DROP INDEX fx_ft9; ALTER TABLE tt_6 ADD FULLTEXT INDEX fx_ft9 (c2)"}, f"no=fulltext,not=partitioned and no compressed column in an index: {out}")
tpl = Template("UPDATE {pstress_table} SET {column:varchar} = 'x' ORDER BY RAND() LIMIT 1", 1, "f:2")
out = {tpl.fill(rng, [], (), [tc]) for _ in range(40)}
expect(out == {"UPDATE tt_6 SET cz = 'x' ORDER BY RAND() LIMIT 1", "UPDATE tt_6 SET c2 = 'x' ORDER BY RAND() LIMIT 1"},
       f"compressed columns are still written by non-index lines: {out}")
for bad in ["{pstress_table:not=x}", "{pstress_table:has=fulltext,maybe}"]:
    try:
        Template(bad, 1, "t:1"); expect(False, f"refused: {bad}")
    except TemplateError as e:
        expect(True, f"refused: {bad}")
from pstress_ext.schema import COMPRESSED_RE
ddl = "CREATE TABLE `tt_6` (\n  `cz` varchar(20) /*!50633 COLUMN_FORMAT COMPRESSED */ DEFAULT NULL,\n  `c2` varchar(20) DEFAULT NULL\n)"
expect(COMPRESSED_RE.findall(ddl) == ["cz"] or COMPRESSED_RE.findall(ddl.replace("/*!50633 ", "").replace(" */", "")) == ["cz"],
       f"COMPRESSED_RE finds the compressed column: {COMPRESSED_RE.findall(ddl)}")

for bad in ["SELECT * FROM {pstress_table} JOIN {table}", "{columns:text:x}", "{pstress_table:foo}"]:
    try:
        Template(bad, 1, "t:1"); expect(False, f"refused: {bad}")
    except TemplateError as e:
        expect(True, f"refused: {bad} -> {e}")

def guard(text, run_in="pstress"):
    return check_line(Template(text, 1, "g:1", custom), run_in)
allowed = [
    "SELECT COUNT(*) FROM {pstress_table} WHERE MATCH({index_columns:fulltext}) AGAINST('a' IN BOOLEAN MODE)",
    "ALTER TABLE {pstress_table} ADD FULLTEXT INDEX fx_ft{int:1-3} ({columns:text:1-3}) WITH PARSER ngram",
    "ALTER TABLE {pstress_table} ADD FULLTEXT KEY fx_ft1 ({column:varchar}), ALGORITHM=INPLACE, LOCK=SHARED",
    "ALTER TABLE {pstress_table} DROP INDEX {index:fulltext}",
    "ALTER TABLE {pstress_table} DROP INDEX fx_ft{int:1-3}",
    "CREATE FULLTEXT INDEX fx_ft9 ON {pstress_table} ({column:text})",
    "DROP INDEX fx_ft9 ON {pstress_table} ALGORITHM=INPLACE",
    "UPDATE {pstress_table} SET {column:varchar} = {words}, {column:char} = 'a' WHERE {pk} = {int:1-50}",
    "UPDATE {pstress_table} SET {column:text} = {words} LIMIT 3",
    "OPTIMIZE TABLE {pstress_table}", "CHECK TABLE {pstress_table} EXTENDED",
    "SET @q = 'a'; SELECT * FROM {pstress_table} WHERE MATCH({index_columns:fulltext}) AGAINST(@q)",
    "SET GLOBAL innodb_ft_aux_table = CONCAT(DATABASE(), '/{pstress_table:has=fulltext}'); SELECT COUNT(*) FROM information_schema.INNODB_FT_INDEX_TABLE",
    "SET GLOBAL innodb_optimize_fulltext_only = ON; OPTIMIZE TABLE {pstress_table:has=fulltext}; SET GLOBAL innodb_optimize_fulltext_only = OFF",
    "UPDATE {pstress_table} SET {column:text} = {words} WHERE {pk} = {id} /* {index:fulltext} */",
]
for a in allowed:
    r = guard(a); expect(r is None, f"allowed: {a[:70]} -> {r}")
refused = [
    "ALTER TABLE {pstress_table} ADD COLUMN fx_c INT",
    "ALTER TABLE {pstress_table} ADD FULLTEXT INDEX fx_ft1 ({column:varchar}), DROP COLUMN {column:int}",
    "ALTER TABLE {pstress_table} DROP INDEX tt_1i0",
    "ALTER TABLE {pstress_table} ENGINE=InnoDB",
    "UPDATE {pstress_table} SET {column:int} = 5",
    "DELETE FROM {pstress_table} LIMIT 1",
    "INSERT INTO {pstress_table} SELECT * FROM {pstress_table}",
    "TRUNCATE TABLE {pstress_table}",
    "DROP TABLE {pstress_table}",
    "SELECT * FROM tt_3",
    "RENAME TABLE {pstress_table} TO x",
]
for r_ in refused:
    r = guard(r_); expect(r is not None, f"refused: {r_[:70]} -> {r}")
r = guard("ALTER TABLE {pstress_table} DROP INDEX fx_ft1", "runner")
expect(r and "run_in: pstress" in r, f"write in runner mode refused -> {r}")
r = guard("SELECT * FROM {pstress_table}", "runner")
expect(r is None, "read in runner mode allowed")

from pstress_ext.feed import schema_change_tables
for sql, want in [("ALTER TABLE tt_5 ADD FULLTEXT INDEX fx_ft1 (c1)", {"tt_5"}),
                  ("CREATE FULLTEXT INDEX fx_ft2 ON `tt_6` (c1)", {"tt_6"}),
                  ("DROP INDEX fx_ft2 ON tt_6", {"tt_6"}),
                  ("SET GLOBAL innodb_optimize_fulltext_only = ON; OPTIMIZE TABLE tt_7; SET GLOBAL innodb_optimize_fulltext_only = OFF", {"tt_7"}),
                  ("TRUNCATE TABLE fx_fts1", {"fx_fts1"}),
                  ("UPDATE tt_5 SET c1 = 'x'", set()), ("SELECT * FROM tt_5", set())]:
    expect(schema_change_tables(sql) == want, f"schema_change_tables: {sql[:50]} -> {schema_change_tables(sql)}")

base = os.path.join(os.path.dirname(os.path.dirname(HERE)), "features") + "/"
for f, pt in [("vector_hnsw", True), ("encryption", True)]:
    F = Feature(base + f); expect(len(F.queries) > 0 and F.pstress_tables == pt, f"{f} still loads ({len(F.queries)} lines)")
# encryption's data-at-rest scan: finds the marker page by page, with the page type
import importlib.util as _ilu, tempfile as _tfm
_sp = _ilu.spec_from_file_location("_enc_checks", base + "encryption/checks.py"); _ec = _ilu.module_from_spec(_sp); _sp.loader.exec_module(_ec)
_pg = bytearray(16384 * 3)
_pg[16384 + 24:16384 + 26] = (17855).to_bytes(2, "big"); _pg[16384 + 500:16384 + 513] = _ec.MARKER
_pg[2 * 16384 + 24:2 * 16384 + 26] = (15).to_bytes(2, "big")
_fn = os.path.join(_tfm.mkdtemp(), "t.ibd"); open(_fn, "wb").write(bytes(_pg))
expect(_ec.plaintext_pages(_fn) == [(1, "INDEX")], f"encryption: plain-text marker found on page 1, type INDEX: {_ec.plaintext_pages(_fn)}")
expect(_ec.plaintext_pages(_fn, b"NOT-THERE") == [], "encryption: no marker, no pages")
_d2 = _tfm.mkdtemp(); open(os.path.join(_d2, "a"), "wb").write(b"xxFXLOGTOK1yy"); open(os.path.join(_d2, "b"), "wb").write(b"zz")
expect(_ec.files_with([os.path.join(_d2, x) for x in ("a", "b", "gone")], b"FXLOGTOK1") == [os.path.join(_d2, "a")],
       "encryption: files_with finds the token, skips a missing file")
import os, shutil, tempfile
d = tempfile.mkdtemp()
os.makedirs(d + "/good")
open(d + "/good/feature.yaml", "w").write("table_prefix: fx_t\npstress_tables: true\nrun_in: pstress\n")
open(d + "/good/blanks.py", "w").write(
    "from pstress_ext.template import blank\n@blank('more_words')\ndef w(b):\n    return \"'a b'\"\n")
open(d + "/good/queries.sql", "w").write(
    "w=1 UPDATE {pstress_table} SET {column:text} = {more_words} WHERE {pk} = {int:1-9}\n"
    "w=1 ALTER TABLE {pstress_table} ADD FULLTEXT INDEX fx_ft1 ({columns:text:1-2})\n")
F = Feature(d + "/good"); expect(F.pstress_tables and "more_words" in F.blanks, "a pstress_tables feature loads with its blanks.py")
shutil.copytree(d + "/good", d + "/bad")
open(d + "/bad/feature.yaml", "w").write("table_prefix: tt_x\npstress_tables: true\nrun_in: pstress\n")
try:
    Feature(d + "/bad"); expect(False, "table_prefix tt_ refused")
except ValueError as e:
    expect("pstress" in str(e), f"table_prefix tt_ refused: {e}")
open(d + "/bad/feature.yaml", "w").write("table_prefix: fx_t\npstress_tables: true\nrun_in: runner\n")
try:
    Feature(d + "/bad"); expect(False, "write in runner mode refused at load")
except ValueError as e:
    expect("run_in: pstress" in str(e), f"write in runner mode refused at load: {e}")
shutil.rmtree(d)
t = Table("tt_9"); t.columns = {"c1": ("varchar", "varchar(9)"), "g1": ("varchar", "varchar(9)")}; t.generated = {"g1"}
expect(t.columns_of_type("text") == ["c1"], "generated columns hidden on pstress tables")
# tag weights
import argparse
sys.path.insert(0, os.path.dirname(HERE))
import runner
d = tempfile.mkdtemp(); os.makedirs(d + "/opt")
open(d + "/opt/feature.yaml", "w").write(
    "table_prefix: fx_o\nweights:\n  ddl: {default: 1, help: x}\n  rare: {default: 0}\n")
open(d + "/opt/queries.sql", "w").write(
    "w=10 [ddl] ALTER TABLE {table} DROP INDEX ix\nw=2 SELECT * FROM {table}\nw=4 [ddl,rare] TRUNCATE TABLE {table}\n")
F = Feature(d + "/opt")
expect([t.eff for t in F.queries] == [10, 2, 0], f"defaults: rare=0 turns its line off: {[t.eff for t in F.queries]}")
F.apply_weights({"ddl": 3, "rare": 1})
expect([t.eff for t in F.queries] == [30, 2, 12], f"ddl=3 rare=1 multiply: {[t.eff for t in F.queries]}")
def opts(**kw):
    a = argparse.Namespace(seed="7", step="2", weight=kw.get("option", []))
    G = Feature(d + "/opt"); return runner.choose_weights(a, [G])["opt"]
expect(opts() == {"ddl": 1, "rare": 0}, f"defaults without --weight: {opts()}")
expect(opts(option=["opt.ddl=5"])["ddl"] == 5, "--weight sets a tag weight")
for bad in (["opt.nope=1"], ["other.ddl=1"], ["opt.ddl"]):
    try:
        opts(option=bad); expect(False, f"refused {bad}")
    except ValueError as e:
        expect(True, f"refused {bad}: {e}")
open(d + "/opt/queries.sql", "a").write("w=1 [newtag] SELECT 1 FROM {table}\n")
N = Feature(d + "/opt")
expect(N.weights["newtag"]["default"] == 1 and N.queries[-1].eff == 1,
       "a tag not in feature.yaml is a weight by itself, default 1")
N.apply_weights({"newtag": 0})
expect(N.queries[-1].eff == 0, "and the run config can turn it down")
shutil.rmtree(d)
# pstress's tables: pstress_tables: true is written by the author; no pstress
# tag or option; one run-wide switch (FEATURE_PSTRESS_TABLES=0) keeps every
# feature off them
d = tempfile.mkdtemp(); os.makedirs(d + "/ps")
open(d + "/ps/feature.yaml", "w").write("table_prefix: fx_p\npstress_tables: true\n")
open(d + "/ps/queries.sql", "w").write(
    "w=10 [ddl] ALTER TABLE {table} DROP INDEX ix\n"
    "w=4 [ddl] SELECT COUNT(*) FROM {pstress_table}\n"
    "w=2 SELECT COUNT(*) FROM {pstress_table}\n")
PF = Feature(d + "/ps")
expect(PF.pstress_tables and sorted(PF.weights) == ["ddl"], f"no pstress weight or tag: {sorted(PF.weights)}")
PF.apply_weights({"ddl": 3})
expect([t.eff for t in PF.queries] == [30, 12, 2], f"ddl=3 reaches lines on both kinds of table: {[t.eff for t in PF.queries]}")
PF.keep_off_pstress_tables()
expect([t.eff for t in PF.queries] == [30, 0, 0], f"run-wide switch stops the {{pstress_table}} lines only: {[t.eff for t in PF.queries]}")
PF.apply_weights({"ddl": 1})
expect([t.eff for t in PF.queries] == [10, 0, 0], f"and stays off when weights change: {[t.eff for t in PF.queries]}")
class _NoDb:
    def tables(self, prefix): return ["tt_1"] if prefix == "tt_" else ["fx_p1"]
on = Feature(d + "/ps")
expect(CheckContext(on, "c", None, _NoDb(), None, None, None).pstress_tables() == ["tt_1"], "checks see pstress's tables")
expect(CheckContext(PF, "c", None, _NoDb(), None, None, None).pstress_tables() == [],
       "with the switch, checks see no pstress tables")
ra = argparse.Namespace(seed="7", step="2", weight=[], no_pstress_tables=True)
G = Feature(d + "/ps"); runner.choose_weights(ra, [G])
expect([t.eff for t in G.queries] == [10, 0, 0], "runner --no-pstress-tables applies the switch to every feature")
ra.no_pstress_tables = False
G = Feature(d + "/ps"); runner.choose_weights(ra, [G])
expect([t.eff for t in G.queries] == [10, 4, 2], "without it nothing changes")
open(d + "/ps/feature.yaml", "w").write("table_prefix: fx_p\n")
try:
    Feature(d + "/ps"); expect(False, "a {pstress_table} line without pstress_tables: true refused")
except ValueError as e:
    expect("pstress_tables: true" in str(e), f"a {{pstress_table}} line without pstress_tables: true refused: {e}")
open(d + "/ps/queries.sql", "w").write("w=1 [pstress] SELECT 1 FROM {table}\n")
QF = Feature(d + "/ps")
expect(QF.weights["pstress"]["default"] == 1 and not QF.pstress_tables, "pstress is an ordinary tag now, nothing special")
# pstress-run passes FEATURE_PSTRESS_TABLES=0 on as --no-pstress-tables
import importlib.util
_spec = importlib.util.spec_from_file_location("pstress_run_mod", os.path.join(os.path.dirname(os.path.dirname(HERE)), "pstress-run.py"))
_pr = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(_pr)
def _cmd(cfg):
    o = _pr.PstressRun.__new__(_pr.PstressRun)
    o.cfg = dict(cfg, FEATURES="fulltext"); o.pxc = o.grp_rpl = 0
    o.script_pwd, o.socket, o.trial = "/x", "/x/sock", 1
    o._fed_features = lambda: []
    o.echoit = lambda *a, **k: None
    o._spawn = lambda cmd, out_path=None: cmd
    return o._start_features("/x/trial", 60)
expect("--no-pstress-tables" in _cmd({"FEATURE_PSTRESS_TABLES": "0"}), "FEATURE_PSTRESS_TABLES=0 becomes --no-pstress-tables")
expect("--no-pstress-tables" not in _cmd({}) and "--no-pstress-tables" not in _cmd({"FEATURE_PSTRESS_TABLES": "1"}),
       "unset or 1: pstress's tables stay on")
# FEATURE_WEIGHTS and its old name; random tag weights are gone
expect("--weight fulltext.ddl=3" in _cmd({"FEATURE_WEIGHTS": "fulltext.ddl=3"}), "FEATURE_WEIGHTS becomes --weight")
expect("--weight fulltext.ddl=3" in _cmd({"FEATURE_OPTIONS": "fulltext.ddl=3"}), "old FEATURE_OPTIONS still read")
expect("--weight fulltext.ddl=4" in _cmd({"FEATURE_WEIGHTS": "fulltext.ddl=4", "FEATURE_OPTIONS": "fulltext.ddl=3"}),
       "FEATURE_WEIGHTS wins over the old name")
expect("random" not in _cmd({"FEATURE_RANDOM_WEIGHTS": "1", "FEATURE_RANDOM_OPTIONS": "1"}),
       "FEATURE_RANDOM_WEIGHTS / _OPTIONS pass nothing on")
_said = []
_o = _pr.PstressRun.__new__(_pr.PstressRun)
_o.cfg = {"FEATURES": "fulltext", "FEATURE_RANDOM_WEIGHTS": "1"}; _o.pxc = _o.grp_rpl = 0
_o.script_pwd, _o.socket, _o.trial = "/x", "/x/sock", 1
_o._fed_features = lambda: []; _o.echoit = lambda m, **k: _said.append(m); _o._spawn = lambda cmd, out_path=None: cmd
_o._start_features("/x/trial", 60)
expect(any("FEATURE_RANDOM_WEIGHTS was removed" in m for m in _said), f"and say it is ignored: {_said[:2]}")
d2 = tempfile.mkdtemp(); os.makedirs(d2 + "/old")
open(d2 + "/old/feature.yaml", "w").write("table_prefix: fx_q\noptions:\n  ddl: {default: 2}\n")
open(d2 + "/old/queries.sql", "w").write("w=1 [ddl] SELECT 1 FROM {table}\n")
expect(Feature(d2 + "/old").queries[0].eff == 2, "old options: key in feature.yaml still read")
open(d2 + "/old/feature.yaml", "w").write("table_prefix: fx_q\nweights:\n  ddl: {default: 1, choices: [0]}\n")
try:
    Feature(d2 + "/old"); expect(False, "choices: refused")
except ValueError as e:
    expect("choices: was removed" in str(e), f"choices: refused with a clear message: {e}")
open(d2 + "/old/feature.yaml", "w").write("table_prefix: fx_q\noptions:\n  ddl: 2\nweights:\n  ddl: 3\n")
try:
    Feature(d2 + "/old"); expect(False, "options: and weights: together refused")
except ValueError as e:
    expect("not both" in str(e), f"options: and weights: together refused: {e}")
_ctx = CheckContext(on, "c", None, _NoDb(), None, None, None)
expect(_ctx.weight("ddl") == _ctx.option("ddl") == 1, "checks: ctx.weight(), ctx.option() is the old name")
shutil.rmtree(d2)
# ext/mix.py: share of feature lines vs pstress's own work, from pstress's logs only
import mix
d3 = tempfile.mkdtemp(); os.makedirs(d3 + "/features")
open(d3 + "/x_step_1_thread-0.sql", "w").write(
    "insert random row, total=>120, success=> 100, skipped=> 20\n"
    "grammar sql, total=>500, success=> 300, skipped=> 200\n")
open(d3 + "/x_step_1_thread-1.sql", "w").write(
    "mysql_fetch_row called with nullptr arg!grammar sql, total=>100, success=> 100, skipped=> 0\n"
    "check table, total=>0, success=> 0, skipped=> 0\n")
pc = mix.pstress_counts(d3)
expect(pc == {"insert random row": 100, "grammar sql": 400, "check table": 0}, f"mix: counts are total - skipped, glued names fixed: {pc}")
expect(mix.pstress_counts(d3, lambda t: t == 1) == {"grammar sql": 100, "check table": 0}, "mix: counts for some threads only")
r, logl = mix.report(d3, 300)
expect(r[1] == "feature lines: 80.0% of 500 pstress actions (pstress's own work: 20.0%)", f"mix: shares from pstress's counts: {r[1]}")
expect("--log-query-duration" in r[2], f"mix: says how to get the time share: {r[2]}")
# own 100 vs fed 400 at weight 300: pstress = 75 units; 50% needs 75
expect(r[-5:] == ["FEATURE_FEED_WEIGHT   feature lines", "   300 (this run)        80%", "    25                  ~25%", "    75                  ~50%", "   220                  ~75%"], f"mix: weight table, 2 significant figures: {r[-5:]}")
expect(logl == "80% of pstress actions were feature lines (FEATURE_FEED_WEIGHT=300). For ~25% set 25, ~50% set 75, ~75% set 220.", f"mix: one run-log line: {logl}")
expect([mix.round2(x) for x in (2099, 6296, 4.6, 0.2, 634)] == [2100, 6300, 5, 1, 630], "mix: rounding")
expect(abs(mix.weight_for(0.8, 300, 400, 100) - 300) < 1e-9, "mix: the measured share gives back the weight used")
# a thread still running (no end-of-run counts): no share at all, not a wrong one
open(d3 + "/x_step_1_thread-2.sql", "w").write("value of rand_int(100) 39\n")
r2, l2 = mix.report(d3, 300)
expect("only 2 of 3 pstress threads" in l2 and "thread 2" in l2 and not any("feature lines:" in x for x in r2), f"mix: unfinished thread, no share: {l2}")
os.remove(d3 + "/x_step_1_thread-2.sql")
# with --log-all-queries --log-query-duration: time share, per feature, busiest lines
open(d3 + "/x_step_1_thread-0.sql", "a").write(
    "2026-12-08T10:00:00 0=>3000000ms  S INSERT INTO fx_a VALUES (1) /* fx:ft:12 */ rows:1\n"
    "2026-12-08T10:00:00 0=>1000000ms  S SELECT 1 /* fx:vr:5 */ rows:1\n"
    "2026-12-08T10:00:03 3000000=>1000000ms  F INSERT INTO tt_1 VALUES (2)\n")
r3, l3 = mix.report(d3, 300)
expect(any(x.startswith("time: feature lines 80.0% of statement time; busy sessions: 1.0 feature, 0.2 pstress's own") for x in r3), f"mix: time share and busy sessions: {r3}")
expect(any("per feature (statements): ft 33.3%, vr 33.3%" in x for x in r3), f"mix: per feature from the fx tags: {r3}")
expect(any(x.startswith("busiest feature lines (statements): ") and "ft line 12 33.3%" in x for x in r3), f"mix: busiest lines from the fx tags: {r3}")
expect(", 80% of statement time (FEATURE_FEED_WEIGHT=300)" in l3, f"mix: run-log line has the time share: {l3}")
r4, l4 = mix.report(d3, 0, 1)
expect(r4[-2].startswith("feature threads 0-0: 400 pstress actions, 300 feature lines (75.0%); time: 80.0% feature, 1.2 sessions busy")
       and r4[-1].startswith("other threads 1+: 100 pstress actions, 100 feature lines (100.0%)"), f"mix: per thread group: {r4[-2:]}")
expect("(FEATURE_FEED_THREADS=1)" in l4 and "FEATURE_FEED_WEIGHT" not in "".join(r4), f"mix: threads mode has no weight table: {l4}")
for f in glob.glob(d3 + "/*_thread-*.sql"): os.remove(f)
open(d3 + "/x_step_1_thread-0.sql", "w").write("value of rand_int(100) 39\n")
expect("did not finish on its own" in mix.report(d3, 300)[1], "mix: no pstress counts, said plainly")
shutil.rmtree(d3)
# ext/mysqld_opts.py: mysqld: startup options from feature.yaml
import mysqld_opts as mo
E = [("fulltext", "--innodb-ft-min-token-size=2"), ("fulltext", "--ngram_token_size={choice:1|2|3}"),
     ("vec", "--innodb-ft-cache-size={int:1600000-1600005}")]
expect(mo.problems(E) == [], f"mysqld: good lines pass: {mo.problems(E)}")
o1, n1 = mo.choose(E, "7", 2); o2, _ = mo.choose(E, "7", 2)
expect(o1 == o2 and o1[0] == "--innodb-ft-min-token-size=2" and o1[1] in ("--ngram-token-size=1", "--ngram-token-size=2", "--ngram-token-size=3")
       and o1[2].startswith("--innodb-ft-cache-size=160000"), f"mysqld: filled, names normalized, same seed and trial repeat: {o1}")
expect(len({tuple(mo.choose(E, "7", t)[0]) for t in range(1, 30)}) > 1, "mysqld: other trials draw other values")
o3, n3 = mo.choose(E, "7", 2, "--innodb_ft_min_token_size=4 --loose-ngram-token-size=2")
expect(len(o3) == 1 and o3[0].startswith("--innodb-ft-cache-size=") and len(n3) == 2 and "run config" in n3[0], f"mysqld: the run config wins: {o3} {n3}")
pr = mo.problems([("a", "--ngram-token-size=2"), ("b", "--ngram_token_size=3")])
expect(len(pr) == 1 and "both a and b" in pr[0], f"mysqld: one option from two features stops the run: {pr}")
pr = mo.problems([("a", "--innodb_page_size=4k"), ("a", "innodb-ft-x=1"), ("a", "--x={int:5-1}"), ("a", "--nope=1")],
                 known={"x"})
expect(len(pr) == 4 and "fresh datadir" in pr[0] and "not a mysqld option" in pr[1] and "A <= B" in " ".join(pr)
       and "does not know --nope" in pr[-1], f"mysqld: forbidden, malformed, bad range, unknown name: {pr}")
expect(mo.known_options("  --ngram-token-size=#  help\n  --innodb_ft_cache_size=#\nnot  --this\n") == {"ngram-token-size", "innodb-ft-cache-size"},
       "mysqld: option names read from mysqld --verbose --help")
d4 = tempfile.mkdtemp(); os.makedirs(d4 + "/features")
open(d4 + "/features/mysqld.txt", "w").write("--ngram-token-size=2\n\n--innodb-ft-min-token-size=2\n")
expect(mo.read_trial(d4) == ["--ngram-token-size=2", "--innodb-ft-min-token-size=2"] and mo.read_trial(d4 + "/x") == [],
       "mysqld: a trial's options are read back for history replay")
# feature.yaml accepts mysqld: and checks its shape
os.makedirs(d4 + "/mf"); open(d4 + "/mf/queries.sql", "w").write("w=1 SELECT 1 FROM {table}\n")
open(d4 + "/mf/feature.yaml", "w").write("table_prefix: fx_m\nmysqld:\n  - --ngram-token-size={choice:1|2}\n")
expect(Feature(d4 + "/mf").mysqld == ["--ngram-token-size={choice:1|2}"], "mysqld: feature.yaml accepts it")
open(d4 + "/mf/feature.yaml", "w").write("table_prefix: fx_m\nmysqld:\n  - ngram-token-size=2\n")
try:
    Feature(d4 + "/mf"); expect(False, "mysqld: a line without -- refused")
except ValueError as e:
    expect("not a mysqld option" in str(e), f"mysqld: a line without -- refused: {e}")
# pstress-run.py adds them to MYEXTRA, writes features/mysqld.txt, and says what it did
os.makedirs(d4 + "/pr/features/mf"); os.symlink(os.path.join(HERE, ".."), d4 + "/pr/ext")
open(d4 + "/pr/features/mf/feature.yaml", "w").write("mysqld:\n  - --ngram-token-size={choice:1|2}\n  - --innodb-ft-min-token-size=2\n")
_said2 = []
_h = _pr.PstressRun.__new__(_pr.PstressRun)
_h.cfg = {"FEATURES": "mf", "SEED": "7", "MYEXTRA": "--innodb_ft_min_token_size=3"}; _h.pxc = _h.grp_rpl = 0
_h.script_pwd, _h.trial, _h.mysqld_bin = d4 + "/pr", 1, "/bin/false"
_h.echoit = lambda m, **k: _said2.append(m); _h.ps_extra = "--innodb_ft_min_token_size=3"
os.makedirs(d4 + "/t1")
_h._add_feature_mysqld_options(d4 + "/t1")
got = open(d4 + "/t1/features/mysqld.txt").read().split()
expect(len(got) == 1 and got[0].startswith("--ngram-token-size=") and got[0] in _h.ps_extra and "--innodb-ft-min-token-size=2" not in _h.ps_extra,
       f"harness: feature options join MYEXTRA, the config's own value wins: {_h.ps_extra}")
expect(any("left out" in m for m in _said2) and any("for this trial" in m for m in _said2), f"harness: and says so: {_said2}")
open(d4 + "/pr/features/mf/feature.yaml", "w").write("mysqld:\n  - --innodb-page-size=4k\n")
_h2 = _pr.PstressRun.__new__(_pr.PstressRun); _h2.__dict__.update({k: v for k, v in _h.__dict__.items() if k != "_fx_mysqld"})
try:
    _h2._add_feature_mysqld_options(d4 + "/t1"); expect(False, "harness: a forbidden option stops the run")
except SystemExit:
    expect(True, "harness: a forbidden option stops the run before mysqld starts")
shutil.rmtree(d4)
# server.py: health, settings snapshot and diff, depends_on / @on_change (stateless part + state in the datadir)
from pstress_ext import server as srv, caps as _caps
from pstress_ext.db import StatementError as _SE
class _FakeServer:
    """Enough of Db for server.py, caps and runner.settings_changed: global
    variables plus the pstress_ext_state table."""
    def __init__(self, gvars, state=None, fail=()):
        self.gvars, self.state, self.fail, self.sql = dict(gvars), dict(state or {}), set(fail), []
    def connect(self, stop=None): return True
    def close(self): pass
    def try_run(self, sql, feature="-"):
        try: return self.run(sql, feature)
        except _SE: return None
    def run(self, sql, feature="-"):
        self.sql.append(sql); u = sql.strip().upper()
        if any(f in sql for f in self.fail): raise _SE(3185, "fail")
        if u.startswith("SELECT @@GLOBAL."):
            n = sql.split(".", 1)[1].strip().lower()
            if n not in self.gvars: raise _SE(1193, "unknown")
            return [(self.gvars[n],)]
        if u.startswith("SELECT @@"):
            return [(self.gvars[sql.split("@@", 1)[1].strip().lower()],)]
        if u.startswith("SHOW GLOBAL VARIABLES"): return sorted(self.gvars.items())
        if u.startswith("SELECT SCOPE"): return [(a, b, c) for (a, b), c in self.state.items()]
        if u.startswith("DELETE FROM PSTRESS_EXT_STATE"):
            scope = sql.split("'")[1]; self.state = {k: v for k, v in self.state.items() if k[0] != scope}; return []
        if u.startswith("INSERT INTO PSTRESS_EXT_STATE"):
            for a, b, c in re.findall(r"\('((?:[^']|'')*)', '((?:[^']|'')*)', '((?:[^']|'')*)'\)", sql):
                self.state[(a, b)] = c.replace("''", "'")
            return []
        return []
ok_vars = {"innodb_read_only": "OFF", "innodb_force_recovery": "0", "read_only": "OFF", "super_read_only": "OFF"}
expect(srv.health(_FakeServer(ok_vars)) == [], "health: a writable server is fine; a missing variable (offline_mode) is skipped")
bad = srv.health(_FakeServer(dict(ok_vars, innodb_read_only="ON", innodb_force_recovery="4")))
expect(len(bad) == 2 and "read-only" in bad[0] and "forced recovery" in bad[1], f"health: read-only and forced recovery named: {bad}")
ch = srv.changed({"a": "1", "port": "1", "datadir": "/x/1/", "b": "x"}, {"a": "2", "port": "2", "datadir": "/x/2/", "b": "x"})
expect(ch == [("a", "1", "2")], f"server diff leaves out noise and paths: {ch}")
# caps: probes that change nothing need no rows; a SELECT still does; keyring probe is a real encrypted CREATE
expect(_caps.missing(_FakeServer(ok_vars), ["keyring"]) == [], "caps: keyring present when an encrypted CREATE works")
expect(_caps.missing(_FakeServer(ok_vars, fail=["ENCRYPTION='Y'"]), ["keyring"]) == ["keyring"], "caps: keyring missing when it fails (no performance_schema needed)")
# SET PERSIST is refused in lines and in setup
_t = Template("SET PERSIST innodb_ft_result_cache_limit = 1000000", 1, "q:1")
expect("SET PERSIST" in (check_line(_t, "pstress") or ""), "guard: SET PERSIST in a line refused")
d5 = tempfile.mkdtemp(); os.makedirs(d5 + "/pf"); open(d5 + "/pf/queries.sql", "w").write("w=1 SELECT 1 FROM {table}\n")
open(d5 + "/pf/feature.yaml", "w").write("table_prefix: fx_p\nsetup:\n  - SET PERSIST max_connections = 500\n")
try:
    Feature(d5 + "/pf"); expect(False, "setup SET PERSIST refused")
except ValueError as e:
    expect("SET PERSIST" in str(e), "feature: SET PERSIST in setup refused")
# depends_on + @on_change, through runner.settings_changed
open(d5 + "/pf/feature.yaml", "w").write("table_prefix: fx_p\ndepends_on: [ngram_token_size, innodb-ft-min-token-size]\n")
open(d5 + "/pf/checks.py", "w").write(
    "from pstress_ext.feature import check, on_change\nRAN = []\n"
    "@check(every=5)\ndef c1(ctx):\n    pass\n"
    "@on_change\ndef rebuild(ctx):\n    RAN.append(1)\n    ctx.query('ALTER TABLE fx_p1 ENGINE=InnoDB')\n")
PFt = Feature(d5 + "/pf")
expect(PFt.depends_on == ["ngram_token_size", "innodb_ft_min_token_size"] and [c.__name__ for c in PFt.checks] == ["c1"]
       and [c.__name__ for c in PFt.on_change] == ["rebuild"], "feature: depends_on read, @on_change kept apart from checks")
class _Schema:
    def refresh(self): pass
    def tables(self, prefix): return []
_logged = []
_orig_db, _orig_log = runner.Db, runner.log
runner.log = lambda m: _logged.append(m)
_a = argparse.Namespace(socket="s", database="test", user="root")
os.makedirs(d5 + "/out")
def _trial(gv, state, feats):
    fs = _FakeServer(gv, state)
    runner.Db = lambda *a, **k: fs
    del _logged[:]
    runner.settings_changed(_a, feats, _Schema(), runner.Stats(), d5 + "/out", threading.Event())
    return fs
V1 = dict(ok_vars, ngram_token_size="2", innodb_ft_min_token_size="3", innodb_buffer_pool_size="1")
fs = _trial(V1, {}, [PFt])
expect(fs.state[("pf", "ngram_token_size")] == "2" and fs.state[("server", "innodb_buffer_pool_size")] == "1"
       and os.path.exists(d5 + "/out/server.txt") and not _logged, f"first trial: values recorded, nothing to say: {_logged}")
fs = _trial(dict(V1, innodb_buffer_pool_size="2"), fs.state, [PFt])
expect(any("changed since the previous trial: innodb_buffer_pool_size 1→2" in m for m in _logged), f"second trial: the diff is logged: {_logged}")
PF2 = Feature(d5 + "/pf")
fs = _trial(dict(V1, ngram_token_size="3"), fs.state, [PF2])
expect(any("ngram_token_size 2→3" in m and "ran rebuild" in m for m in _logged)
       and "ALTER TABLE fx_p1 ENGINE=InnoDB" in fs.sql and fs.state[("pf", "ngram_token_size")] == "3"
       and not getattr(PF2, "checks_off", None), f"depends_on changed: @on_change ran, new values recorded: {_logged}")
open(d5 + "/pf/checks.py", "w").write("from pstress_ext.feature import check\n@check(every=5)\ndef c1(ctx):\n    pass\n")
PF3 = Feature(d5 + "/pf")
fs = _trial(dict(V1, ngram_token_size="4"), fs.state, [PF3])
expect(getattr(PF3, "checks_off", "") and "rest of this run" in PF3.checks_off and fs.state[("pf", "ngram_token_size")] == "3",
       f"no @on_change: checks off, old value kept (the data still has it): {getattr(PF3, 'checks_off', None)}")
PF4 = Feature(d5 + "/pf")
fs = _trial(dict(V1, ngram_token_size="4"), fs.state, [PF4])
expect(getattr(PF4, "checks_off", ""), "and they stay off in the next trial too, not just the one with the change")
runner.Db, runner.log = _orig_db, _orig_log
shutil.rmtree(d5)
# FRESH_DATADIR_PER_TRIAL: --fresh-metadata when pstress-ps has it, else --prepare with a warning
d6 = tempfile.mkdtemp()
for name, lines in (("new", "--fresh-metadata: create new random tables\n--prepare: x\n"), ("old", "--prepare: x\n")):
    open(f"{d6}/{name}", "w").write(f"#!/bin/sh\ncat <<'EOF'\n{lines}EOF\n"); os.chmod(f"{d6}/{name}", 0o755)
_hf = _pr.PstressRun.__new__(_pr.PstressRun)
_hf.pstress_bin = d6 + "/new"
expect(_hf._pstress_has("--fresh-metadata") and _hf._pstress_has("--prepare"), "harness: sees --fresh-metadata in pstress-ps --help")
_hf2 = _pr.PstressRun.__new__(_pr.PstressRun)
_hf2.pstress_bin = d6 + "/old"
expect(not _hf2._pstress_has("--fresh-metadata"), "harness: and its absence in an older pstress-ps")
shutil.rmtree(d6)
# every real feature loads under the new rules
for _name in ("fulltext", "vector_hnsw", "encryption"):
    _f = Feature(os.path.join(HERE, "..", "..", "features", _name))
    expect(_f.queries and "pstress" not in _f.weights, f"{_name} loads; no pstress weight ({sorted(_f.weights)})")
shutil.rmtree(d)


# ----- try steps, per-line blanks, feed format and read-back
from pstress_ext.template import steps
from pstress_ext import feed as feedmod
expect(steps("/*try*/ ALTER TABLE a DROP INDEX x; ALTER TABLE a ADD INDEX x (c)")
       == [("ALTER TABLE a DROP INDEX x", True), ("ALTER TABLE a ADD INDEX x (c)", False)],
       "a /*try*/ step may fail, the others may not")

@blank("same_name", per_line=True)
def _same_name(b):
    return str(b.rng.randint(1, 10**9))
@blank("fresh_name")
def _fresh_name(b):
    return str(b.rng.randint(1, 10**9))
t = Template("/*try*/ ALTER TABLE {pstress_table} DROP INDEX fx_{same_name:a}; ALTER TABLE {pstress_table} ADD INDEX fx_{same_name:a} (c1) /* {fresh_name} {fresh_name} */",
             1, "test:9", dict(_registered_blanks))
sql = t.fill(random.Random(3), [], (), [t1])
names = __import__("re").findall(r"fx_(\d+)", sql)
fresh = __import__("re").search(r"/\* (\d+) (\d+) \*/", sql).groups()
expect(len(set(names)) == 1, "a per_line blank has one value in the line: " + sql[:80])
expect(fresh[0] != fresh[1], "a normal blank is drawn each time it appears")
expect(feedmod.schema_change_tables(sql) == {"tt_1"}, "a try step still counts as a schema change of its table")
tg = Template("/*try*/ ALTER TABLE {pstress_table} DROP INDEX fx_{same_name:a}; ALTER TABLE {pstress_table} ADD INDEX fx_{same_name:a} (c1)",
              1, "test:10", dict(_registered_blanks))
expect(check_line(tg, "pstress") is None, "the guard accepts DROP/ADD of fx_ indexes written as try steps")

class _F: name = "ftx"
parts = steps(sql)
line = ""
for i, (st, mf) in enumerate(parts, 1):
    line += f"{st} /* fx:ftx:9:{i}/{len(parts)}{':try' if mf else ''} */"
    if i < len(parts):
        line += feedmod.TRY_MARKER if mf else feedmod.STEP_MARKER
expect("/*fx:try*/" in line and "/*fx:step*/" not in line, "feed line joins a try step with /*fx:try*/")
m = feedmod.TAG_RE.search(line)
expect(m.group(3) == "1" and m.group(4) == "2" and m.group(5) == ":try", "tag of a try step parses: " + m.group(0))

expect(Template("/*try*/ ALTER TABLE {table} DROP INDEX a; ALTER TABLE {table} ADD INDEX a (b)", 1, "t:1").tolerant
       and not Template("OPTIMIZE TABLE {table}", 1, "t:2").tolerant,
       "a line with a /*try*/ step is tolerant (exempt from the feed's one-change-per-table limit)")

# ----- repeat-safe index DDL, written plainly
a = Template("ALTER TABLE {pstress_table} ADD FULLTEXT INDEX fx_ft{int:5-5} ({column:text}) WITH PARSER ngram", 1, "r:1")
out = a.fill(random.Random(1), [], (), [t1])
expect(a.auto_try and a.tolerant and a.multi and out.startswith("/*try*/ ALTER TABLE tt_1 DROP INDEX fx_ft5; ALTER TABLE tt_1 ADD FULLTEXT INDEX fx_ft5 (")
       and out.endswith("WITH PARSER ngram"), "plain ADD INDEX becomes try DROP; ADD with the same name: " + out)
dr = Template("ALTER TABLE {pstress_table:has=fulltext} DROP INDEX {index:fulltext}", 1, "r:2")
out = dr.fill(random.Random(1), [], (), [t1])
expect(out == "/*try*/ ALTER TABLE tt_1 ADD FULLTEXT INDEX fx_ft1 (c1, c2); ALTER TABLE tt_1 DROP INDEX fx_ft1",
       "plain DROP INDEX becomes try ADD (columns from the snapshot); DROP: " + out)
lit = Template("ALTER TABLE {table} DROP INDEX gone_idx", 1, "r:3")
expect(lit.fill(random.Random(1), [own], (), []) == "ALTER TABLE fx_fts1 DROP INDEX gone_idx",
       "DROP of an index the snapshot does not know stays as written")
expect(not Template("ALTER TABLE {table} ADD INDEX a (b); SELECT 1", 1, "r:4").auto_try,
       "lines with several statements are left as the author wrote them")
for st in steps(out):
    pass
expect(check_line(a, "pstress") is None and check_line(dr, "pstress") is None, "the guard accepts plain index DDL lines")

vt = Table("fx_vec4"); vt.columns = {"id": ("bigint", "bigint unsigned"), "v": ("vector", "vector(4)")}
vt.indexes = {"PRIMARY": ("btree", ["id"]), "vk": ("vector", ["v"])}
va = Template("ALTER TABLE {table} ADD VECTOR KEY vk ({column:vector}) TYPE hnsw (M = 16, metric = cosine)", 1, "v:1")
expect(va.fill(random.Random(1), [vt]) == "/*try*/ ALTER TABLE fx_vec4 DROP INDEX vk; ALTER TABLE fx_vec4 ADD VECTOR KEY vk (v) TYPE hnsw (M = 16, metric = cosine)",
       "ADD VECTOR KEY is repeat-safe too")
vc = Template("CREATE VECTOR INDEX vk ON {table} ({column:vector}) TYPE hnsw (M = 16)", 1, "v:2")
expect(vc.fill(random.Random(1), [vt]) == "/*try*/ DROP INDEX vk ON fx_vec4; CREATE VECTOR INDEX vk ON fx_vec4 (v) TYPE hnsw (M = 16)",
       "CREATE ... INDEX x ON t gets a try DROP INDEX x ON t")
vd = Template("ALTER TABLE {table} DROP INDEX {index:vector}", 1, "v:3")
expect(vd.fill(random.Random(1), [vt]) == "ALTER TABLE fx_vec4 DROP INDEX vk",
       "DROP of a vector index stays as written (re-adding it needs its parameters)")
vm = Template("ALTER TABLE {table} DROP INDEX {index:vector}, ADD VECTOR KEY vk ({column:vector}) TYPE hnsw (M = 4)", 1, "v:4")
expect(not vm.auto_try, "a multi-clause ALTER is left as written")
import tempfile, shutil, os as _os
d2 = tempfile.mkdtemp()
_os.makedirs(d2 + "/f")
open(d2 + "/f/queries.sql", "w").write("ALTER TABLE {table} ADD INDEX fx_i (c)\n")
open(d2 + "/f/feature.yaml", "w").write("table_prefix: fx_t\nrepeat_safe_ddl: false\n")
ff = Feature(d2 + "/f")
expect(not ff.queries[0].auto_try and not ff.queries[0].tolerant and 1061 in ff.expected_errors,
       "repeat_safe_ddl: false leaves index DDL as written; 1061/1091 still expected")
shutil.rmtree(d2)

# ----- automatic feed size and the fed-line counter
from pstress_ext.feed import next_size, FedCounter, FEED_MIN, FEED_MAX
expect(next_size(400, 300) == 350 and next_size(400, 0) == 400 and next_size(150, 10) == FEED_MIN
       and next_size(1900, 9000) == FEED_MAX, "feed size moves half-way to what pstress ran, within bounds")
_d = tempfile.mkdtemp()
_p = _os.path.join(_d, "x_step_1_thread-0.sql")
open(_p, "w").write(" S SELECT 1 /* fx:f:3 */\n S A /* fx:f:4:1/2:try */\n F B /* fx:f:4:2/2 */\nError x\n"
                    " S SELECT 2\n2026-11-19T10:00:00 5=>7ms  S C /* fx:f:5 */\n S half /* fx:f:6 */")
_c = FedCounter(_d)
_first = _c.new_lines()
open(_p, "a").write("\n S D /* fx:f:7 */\n")
expect(_first == 3 and _c.new_lines() == 2, "fed-line counter: whole new lines only, a multi-step line once")
shutil.rmtree(_d)

# ----- ctx.check_table: busy tables give no verdict, damage is reported
from pstress_ext.feature import CheckContext, NoVerdict
class _Ctx(CheckContext):
    def __init__(self, rows): self._rows = rows
    def query(self, sql): return self._rows
def _ct(rows):
    try:
        return _Ctx(rows).check_table("t")
    except NoVerdict as e:
        return "no verdict"
expect(_ct([("t", "check", "status", "OK")]) == [], "CHECK TABLE OK: no problem")
expect(_ct([("t", "check", "Error", "Lock wait timeout exceeded; try restarting transaction"),
            ("t", "check", "status", "Operation failed")]) == "no verdict", "CHECK TABLE lock wait: no verdict")
expect(_ct([("t", "check", "Error", "Table 'test.t' doesn't exist"), ("t", "check", "status", "Operation failed")]) == "no verdict",
       "CHECK TABLE on a dropped table: no verdict")
expect(_ct([("t", "check", "Warning", "InnoDB: Index 'kn' contains 99 entries, should be 100."),
            ("t", "check", "error", "Corrupt")]) == ["InnoDB: Index 'kn' contains 99 entries, should be 100.", "Corrupt"],
       "CHECK TABLE damage is reported")

# ----- pstress_indexes: read-only lines may search through pstress's own index
tv = Table("tt_5_v"); tv.columns = {"ipkey": ("bigint", "bigint unsigned"), "evec": ("vector", "vector(4)"), "i0": ("int", "int")}
tv.indexes = {"PRIMARY": ("btree", ["ipkey"]), "tt_5_vhnsw": ("vector", ["evec"])}; tv.max_id = 50
expect(tv.indexes_of_type("vector") == [] and tv.indexes_of_type("vector", theirs=True) == ["tt_5_vhnsw"],
       "pstress's HNSW index: hidden by default, visible with theirs=True")
def vfill(text, theirs, n=30):
    t = Template(text, 1, "test:1"); t.theirs = theirs and t.read_only
    return {t.fill(rng, [], (), P + [tv]) for _ in range(n)}
out = vfill("SELECT {pk} FROM {pstress_table:has=vector} FORCE INDEX ({index:vector}) ORDER BY DISTANCE({column:vector}, {vector}, 'euclidean') LIMIT 3", True)
expect(all(o and "FORCE INDEX (tt_5_vhnsw)" in o and o.startswith("SELECT ipkey FROM tt_5_v") for o in out),
       f"pstress_indexes: a search goes through pstress's index: {sorted(out)[0]}")
out = vfill("SELECT {pk} FROM {pstress_table:has=vector} FORCE INDEX ({index:vector}) LIMIT 1", False)
expect(out == {None}, "without pstress_indexes the line finds no table")
out = vfill("ALTER TABLE {pstress_table} DROP INDEX {index:vector}", True)
expect(out == {None}, "a line that changes something never gets pstress's index")
out = vfill("SELECT {pk} FROM {pstress_table:has=vector} ORDER BY DISTANCE({column:vector}, {vector:row}, 'euclidean') LIMIT 1", True)
expect(all("WHERE ipkey >= " in o and "ORDER BY ipkey LIMIT 1" in o for o in out), "{vector:row} uses the table's primary key")
out = vfill("SELECT {pk} FROM {pstress_table:has=vector} {index_hint} LIMIT 1", True, 200)
expect(any("INDEX (tt_5_vhnsw)" in o for o in out), "{index_hint} offers pstress's index with pstress_indexes")
vp = Feature(os.path.join(HERE, "..", "..", "features", "vector_hnsw"))
expect(vp.pstress_indexes and vp.pstress_tables and vp.run_in == "pstress" and len(vp.checks) == 3
       and any(t.uses_pstress for t in vp.queries) and any(not t.uses_pstress for t in vp.queries),
       "vector_hnsw loads: own tables and pstress's vector tables, fed, 3 checks")

# ----- repro files: parse and compare
from pstress_ext import repro as R
text = "\n".join(["-- header", "CREATE DATABASE IF NOT EXISTS fx_repro;", "USE fx_repro;", "DROP TABLE IF EXISTS t;",
                  "CREATE TABLE t (id INT);", "INSERT INTO t (id) VALUES (1), (2);", "SET SESSION x = 1;",
                  R.QUERY_MARK, "SELECT COUNT(*) FROM t FORCE INDEX (k);", R.EXPECT_MARK, "SELECT COUNT(*) FROM t;", ""])
r_setup, r_query, r_expect = R.parse(text)
expect_ok = (len(r_setup) == 6 and r_setup[-1] == "SET SESSION x = 1" and r_query == "SELECT COUNT(*) FROM t FORCE INDEX (k)"
             and r_expect == "SELECT COUNT(*) FROM t")
expect(expect_ok, f"repro file parses into setup, query, expect: {r_setup[-1]!r} {r_query!r}")
expect(R.same([(1, 2.0000001)], [(1, 2.0)]) and not R.same([(1, 2.1)], [(1, 2.0)]), "repro compare: numbers within tolerance")
expect(R.same([(None,)], [(None,)]) and not R.same([(0.0,)], [(None,)]), "repro compare: NULL equals only NULL")
expect(not R.same([(1,)], [(1,), (2,)]) and R.same([("a", b"x")], [("a", b"x")]), "repro compare: row count, text, bytes")

expect(R._split_top("1, 'a,b', x'00ff', 'it\\'s, (x)', NULL, 'q''r,s'") ==
       ["1", "'a,b'", "x'00ff'", "'it\\'s, (x)'", "NULL", "'q''r,s'"], "repro: values split outside quotes and escapes")
pp = R.Parts(["h"], "t", "CREATE TABLE `t` (   `id` int NOT NULL,   `c` decimal(10,2) DEFAULT NULL,   `d` varchar(5) DEFAULT 'a,b',   PRIMARY KEY (`id`) )",
             ["`id`", "`c`", "`d`"], [["1", "2.50", "'x, y'"], ["2", "NULL", "'z'"]], ["SET SESSION x = 1"], "SELECT id FROM t", "SELECT id FROM t")
back = R.parse_parts(R.render(pp))
expect(back.rows == pp.rows and back.cols == pp.cols and back.create == pp.create and back.session == pp.session
       and back.query == pp.query and back.table == "t", "repro: render then parse_parts gives the same parts")


# ----- history replay: reading the logs
import tempfile
from pstress_ext import history as Hi
hd = tempfile.mkdtemp()
os.makedirs(os.path.join(hd, "features"))
with open(os.path.join(hd, "x_step_1_thread-0.sql"), "w") as f:
    f.write("- PStress v1\n- Query start offsets count from 1000000000000000 microseconds since the epoch\n"
            "2026-11-20T10:00:00 5000=>10ms  S CREATE TABLE tt_1_v (ipkey INT) rows:0\n"
            "2026-11-20T10:00:00 6000=>10ms  F INSERT INTO tt_1_v VALUES (1)\nError Duplicate entry\n"
            "2026-11-20T10:00:00 7000=>10ms  S SELECT ipkey FROM tt_1_v LIMIT 1 /* fx:vector_pstress:6 */ rows:1\n"
            "2026-11-20T10:00:00 8000=>10ms  S START TRANSACTION rows:0\n"
            "2026-11-20T10:00:00 9000=>10ms  S SELECT * FROM tt_2 rows:0\n")
with open(os.path.join(hd, "features", "thread-0.sql"), "w") as f:
    f.write("# time 10:00:00\nINSERT INTO tt_1_v VALUES (2); -- t=1000000000006500\n"
            "INSERT INTO tt_1_v VALUES (3); -- t=1000000000006600\n# ERROR 1062: Duplicate\n")
ps, rs = Hi.pstress_statements(hd), Hi.runner_statements(hd)
expect([(x.t, x.sql) for x in ps][:2] == [(1000000000005000, "CREATE TABLE tt_1_v (ipkey INT)"),
                                          (1000000000007000, "SELECT ipkey FROM tt_1_v LIMIT 1")],
       f"history: pstress lines, failed ones and fed tags dropped, header time used: {[(x.t, x.sql) for x in ps][:2]}")
expect([(x.t, x.sql) for x in rs] == [(1000000000006500, "INSERT INTO tt_1_v VALUES (2)")],
       "history: runner lines with -- t=, a statement followed by # ERROR dropped")
sel = Hi.select(ps + rs, "tt_1_v", 10**18)
expect([x.sql for x in sel] == ["CREATE TABLE tt_1_v (ipkey INT)", "INSERT INTO tt_1_v VALUES (2)",
                                "SELECT ipkey FROM tt_1_v LIMIT 1", "START TRANSACTION"],
       f"history: select keeps the table's statements in time order plus the thread's transaction: {[x.sql for x in sel]}")
c = [10_000_000 + i for i in range(0, 900_000, 1000)] + [10_000_000 - 19_800_000_000]   # one line 5.5 h off
expect(abs(Hi._estimate_start(c) - 10_400_000) < 600_000, "history: start estimate ignores a line with a wrong wall clock")
hc = tempfile.mkdtemp()
os.makedirs(os.path.join(hc, "features"))
with open(os.path.join(hc, "x_step_2_thread-0.sql"), "w") as f:
    f.write("2026-11-20T10:00:00 5000=>10ms  F SELECT 1 /* fx:fulltext:3 */ /*fx:step*/ SELECT 2\n"
            "Error Lost connection to MySQL server during query\n")
with open(os.path.join(hc, "x_step_2_thread-1.sql"), "w") as f:
    f.write("2026-11-20T10:00:00 5000=>10ms  F SELECT 3\nError Duplicate entry\n"
            "2026-11-20T10:00:00 6000=>10ms  S SELECT 4 rows:1\n")
with open(os.path.join(hc, "features", "thread-0.sql"), "w") as f:
    f.write("SELECT 5; -- t=1000000000006500\n# ERROR 2013: Lost connection\n")
fl = Hi.inflight(hc)
expect(fl == {"pstress-0": ["SELECT 1", "SELECT 2"], "runner-thread-0": ["SELECT 5"]},
       f"history: inflight takes the statements cut off by the crash, steps split, other failures not: {fl}")


# ----- timeline: one list from every log
import importlib.util as _ilu
_spec = _ilu.spec_from_file_location("timeline", os.path.join(HERE, "..", "timeline.py")); TL = _ilu.module_from_spec(_spec); _spec.loader.exec_module(TL)
expect(TL.shorten("SELECT STRING_TO_VECTOR('[" + ",".join(["0.1234"] * 20) + "]'), x'" + "ab" * 40 + "'") ==
       "SELECT STRING_TO_VECTOR('[…20 values…]'), x'…40 bytes…'", "timeline: long vectors and hex shortened")
with open(os.path.join(hd, "x_step_1_thread-1.sql"), "w") as f:
    f.write("- Query start offsets count from 1000000000000000 microseconds since the epoch\n"
            "2026-11-20T10:00:00 5000=>2500ms  F SELECT 1 FROM tt_1_v /* fx:vector_pstress:6 */\nError Key 'k' doesn't exist\n")
te = [e for e in TL.pstress_entries(hd) if e.thread == "pstress-1"]
expect(len(te) == 1 and te[0].status == "F" and te[0].dur == 2500 and te[0].error == "Key 'k' doesn't exist"
       and te[0].note == "[fx:vector_pstress:6]" and te[0].sql == "SELECT 1 FROM tt_1_v",
       "timeline: pstress line with outcome, duration (us), error and fed tag")


# ----- live feed: NEXT -> a line filled now; DONE -> exact outcome in the statistics
import socket as _socket
from pstress_ext.live import LiveFeed
from pstress_ext.stats import Stats

class _FakeSchema:
    def __init__(self, tabs): self.tabs = tabs
    def tables(self, prefix=None): return [t for t in self.tabs if prefix is None or t.name.startswith(prefix)]

lst = Stats()
vpf = Feature(os.path.join(HERE, "..", "..", "features", "vector_hnsw"))
sock_path = os.path.join(tempfile.mkdtemp(), "live.sock")
lf = LiveFeed(sock_path, [vpf], _FakeSchema([tv]), lst, "7-1")
lf.start()
c = _socket.socket(_socket.AF_UNIX); c.connect(sock_path); cf = c.makefile("rwb")
got = []
for _ in range(3):
    cf.write(b"NEXT 0\n"); cf.flush(); got.append(cf.readline().decode().strip())
    cf.write(b"DONE 0 1176:50\n"); cf.flush()
c.close()
lf2 = LiveFeed(sock_path + "2", [vpf], _FakeSchema([tv]), Stats(), "7-1")
lf2.start()
c2 = _socket.socket(_socket.AF_UNIX); c2.connect(sock_path + "2"); cf2 = c2.makefile("rwb")
again = []
for _ in range(3):
    cf2.write(b"NEXT 0\n"); cf2.flush(); again.append(cf2.readline().decode().strip())
c2.close()
import time as _t; _t.sleep(0.2)
lf.stop(); lf2.stop()
expect(all("/* fx:vector_hnsw:" in g for g in got if g) and any("tt_5_v" in g for g in got),
       f"live feed: NEXT gets a tagged line on the table: {got[0][:80]!r}")
expect(got == again, "live feed: the same seed gives the same lines for the same thread")
expect(lst.expected_n["vector_hnsw"].get(1176, 0) >= 1, "live feed: DONE 1176 is counted as an expected error, by its code")
expect(not os.path.exists(sock_path), "live feed: the socket is removed at the end")


# ----- vector checks: the dimension of a column pstress just renamed
from pstress_ext.feature import NoVerdict as _NV
sys.path.insert(0, os.path.join(HERE, "..", "..", "features"))
from vector_hnsw import hnsw_checks as HC
class _DimCtx:
    def __init__(self, ddl): self.ddl = ddl
    def query(self, sql): return [("t", self.ddl)]
    def no_verdict(self, why): raise _NV(why)
tr = Table("tt_10_v"); tr.columns = {"ipkey": ("bigint", "bigint unsigned"), "evec": ("vector", "vector(63)")}
expect(HC.column_dim(_DimCtx(""), tr, "evec") == 63, "vector check: dimension from the snapshot")
expect(HC.column_dim(_DimCtx("  `evec_rename` vector(63) NOT NULL,"), tr, "evec_rename") == 63,
       "vector check: a renamed column's dimension from SHOW CREATE TABLE")
try:
    HC.column_dim(_DimCtx("  `other` int,"), tr, "gone"); expect(False, "vector check: unknown column gives no verdict")
except _NV:
    expect(True, "vector check: unknown column gives no verdict, not a 0-value vector")


# ----- live feed: at most one schema change per table at a time
ftf = Feature(os.path.join(HERE, "..", "..", "features", "fulltext"))
fts_own = Table("fx_fts1"); fts_own.columns = {"id": ("bigint", "bigint unsigned"), "title": ("varchar", "varchar(200)"), "body": ("text", "text")}
fts_own.indexes = {"PRIMARY": ("btree", ["id"]), "ftb": ("fulltext", ["title", "body"])}; fts_own.max_id = 100
lf3 = LiveFeed(os.path.join(tempfile.mkdtemp(), "l.sock"), [ftf], _FakeSchema([fts_own, t1, t2]), Stats(), "9-1")
held_all, ddl_lines = [], 0
for i in range(300):            # no DONE comes back: every schema change stays in flight
    text, f_, t_, k_, changes = lf3.next_line(str(i % 6))
    if changes:
        ddl_lines += 1
        held_all += list(changes)
expect(ddl_lines >= 1 and len(held_all) == len(set(held_all)),
       f"live feed: no table gets a second schema change while one is in flight ({ddl_lines} handed out: {sorted(set(held_all))})")
lf3.release(set(held_all))
expect(not lf3.busy, "live feed: a DONE frees the table again")

# ----- T<digit>: pstress-ps rewrites it in a fed line, so such a line is refused at load
p_bad = guard("SELECT T1.c FROM {table} AS T1")
expect(p_bad and "placeholder" in p_bad, f"guard: a fed line with T1 is refused at load: {p_bad}")
expect(guard("SELECT T1.c FROM {table} AS T1", "runner") is None, "guard: T1 is fine on the runner's connections")
expect(guard("SELECT t1.c FROM {table} AS t1") is None and guard("SELECT {column:TEXT} FROM {table}") is None,
       "guard: lower case t1 and blanks such as {column:TEXT} are not placeholders")
_ps = Stats(); _ps.dropped_placeholder("fulltext:12"); _ps.dropped_placeholder("fulltext:12")
expect("dropped, a value held T<digit>" in _ps.cost_report(1, 10) and "fulltext:12 x2" in _ps.cost_report(1, 10),
       "summary: fed lines dropped for T<digit> are reported with their line")
expect("dropped" not in Stats().cost_report(1, 10), "summary: no T<digit> line when nothing was dropped")

# ----- history.py --crash/--repro from data.template: the scratch datadir gets the trial's keyring files
import importlib.util as _hilu, tempfile as _htf, json as _hjson
_hspec = _hilu.spec_from_file_location("history_script", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "history.py"))
_hs = _hilu.module_from_spec(_hspec); _hspec.loader.exec_module(_hs)
with _htf.TemporaryDirectory() as _hd:
    _run = os.path.join(_hd, "run"); _tr = os.path.join(_run, "2")
    os.makedirs(os.path.join(_tr, "data")); os.makedirs(os.path.join(_tr, "log"))
    for _k, _v in (("mysqld.my", '{"components": "file://component_keyring_file"}'),
                   ("component_keyring_file.cnf", '{"path": "/old/place/component_keyring_file", "read_only": false}')):
        open(os.path.join(_tr, "data", _k), "w").write(_v)
    _s1 = os.path.join(_hd, "s1"); os.makedirs(_s1)
    _n1 = _hs.add_keyring_files(_s1, _tr)
    expect(_n1 and "copied" in _n1 and all(os.path.exists(os.path.join(_s1, k)) for k in _hs.KEYRING_FILES),
           f"history: a scratch datadir from data.template gets the trial's keyring files ({_n1})")
    expect(_hs.add_keyring_files(_s1, _tr) is None, "history: a datadir that already has mysqld.my is left as it is")
    for _k in _hs.KEYRING_FILES:
        os.remove(os.path.join(_tr, "data", _k))
    open(os.path.join(_tr, "log", "master.err"), "w").write("Component component_keyring_file reported: 'Keyring component initialized successfully.'")
    _s2 = os.path.join(_hd, "s2"); os.makedirs(_s2)
    _n2 = _hs.add_keyring_files(_s2, _tr)
    _cnf = _hjson.load(open(os.path.join(_s2, "component_keyring_file.cnf"))) if _n2 else {}
    expect(_n2 and "written" in _n2 and _cnf.get("path") == os.path.join(_s2, "component_keyring_file")
           and "component_keyring_file" in open(os.path.join(_s2, "mysqld.my")).read(),
           "history: with no datadir left, the keyring files are written when the error log shows component_keyring_file")
    open(os.path.join(_tr, "log", "master.err"), "w").write("ready for connections")
    _s3 = os.path.join(_hd, "s3"); os.makedirs(_s3)
    expect(_hs.add_keyring_files(_s3, _tr) is None and not os.listdir(_s3),
           "history: a trial without a keyring gets no keyring files")

# after a check, ROLLBACK only when the server says a transaction is open
class _StatusConn:
    def __init__(self, status): self.server_status = status
class _RbDb:
    def __init__(self, status): self.conn = _StatusConn(status) if status is not None else None; self.ran = []
    def try_run(self, sql, feature="-"): self.ran.append(sql); return []
_rb = _RbDb(0x0002)                     # autocommit on, no transaction (after a plain SELECT)
runner.end_open_transaction(_rb, "acid")
expect(_rb.ran == [], "check end: no ROLLBACK after a plain autocommit read")
_rb = _RbDb(0x0002 | 0x0001)            # SERVER_STATUS_IN_TRANS still set
runner.end_open_transaction(_rb, "acid")
expect(_rb.ran == ["ROLLBACK"], "check end: ROLLBACK when a transaction is left open")
_rb = _RbDb(None)                       # connection lost: nothing to roll back
runner.end_open_transaction(_rb, "acid")
expect(_rb.ran == [], "check end: no ROLLBACK on a lost connection")

print("ALL PASS" if ok else "SOME FAILED")
