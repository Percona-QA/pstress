# pstress features

A feature is a folder here. pstress-run.py runs the enabled features next to
pstress-ps during every trial, on the same server, through
`ext/runner.py`. A feature needs no C++ (pstress-ps itself needs the
`--grammar-socket` build, see "How to run it").

```
features/<name>/
  feature.yaml   settings: what the server must support, which tables, expected errors
  queries.sql    random statements, one per line, with {blanks}
  checks.py      optional: checks that a result is right (Python)
```

## How to run it

There's no new tool to learn: add a few lines to the usual pstress-run config
file and run `pstress-run.py` as today.

pstress-ps must be a build with the live-feed option `--grammar-socket`, from
the `grammar-file-reload` C++ branch. With an older pstress-ps, set
`FEATURE_FEED=file`, which needs `--grammar-file-reload` from the same branch.

```
# pstress-run.conf: the usual settings, plus
PSTRESS_BIN=/path/to/pstress-ps     # a build with --grammar-socket
FEATURES=fulltext,vector_hnsw       # feature folders to run, comma separated
FEATURE_FEED_WEIGHT=300             # how often pstress runs a feature line (default 300)
FEATURE_WEIGHTS=fulltext.ddl=3      # optional: tune a feature without editing it
```

```bash
cd pstress
./pstress-run.py pstress-run.conf
```

- **Results:** each trial writes `<WORKDIR>/<trial>/features/summary.txt`,
  plus a repro `.sql` file for each failure (see "What a trial leaves in
  `<trial>/features/`" below).
- **`FEATURES` is the only required line.** If it's empty, the run is plain
  pstress, unchanged. Every key is listed in "Turning features on" below.
- **`FEATURE_FEED_WEIGHT`** is one number for all features, passed to
  pstress-ps as `--grammar-sql`. It is pstress's weight for "run a feature line"
  against its own actions: 300 is about 13% of pstress's picks, and 0 turns
  feature lines off. The `w=` values in `queries.sql` only choose between a
  feature's own lines.
- **Load cost.** Measured with 3-check compare lines, 3 trials of 90 s each.
  At 300, pstress keeps about 80–90% of its own statements. Weight 300 checks
  three times as many lines as weight 100 for about 8% more of pstress's own
  work, so 300 is the default.
- **Changing the weight for one run.** Config files are real bash, so
  `FEATURE_FEED_WEIGHT=${FEATURE_FEED_WEIGHT:-300}` in the config lets
  `FEATURE_FEED_WEIGHT=100 ./pstress-run.py pstress-run.conf` override it.
- **Feature lines on threads of their own (optional).** `FEATURE_FEED_THREADS=N`
  adds N pstress threads that run only feature lines, on top of `THREADS`,
  which then run none (`FEATURE_FEED_WEIGHT` is not used). pstress keeps its
  own load and feature lines get a steady load of their own: in our 3-trial
  runs, THREADS=10 plus N=5 kept 9.0–9.6 busy sessions of pstress's own work
  and added 4.4–4.7 of feature lines. Default 0 (shared threads, by weight).
  Ignored when `THREADS=1`, so a single-threaded repro stays one session.
  Needs a pstress-ps with `--grammar-threads` (the `pstress-features-cpp`
  branch).

## Turning features on

In the pstress-run config file:

```
FEATURES=vector_hnsw          # comma separated folder names
FEATURE_THREADS=4             # runner threads (default 4)
FEATURE_FEED_WEIGHT=300       # pstress-ps --grammar-sql: the share of pstress's actions that run feature lines
FEATURE_FEED_THREADS=0        # optional: N extra pstress threads that run only feature lines (default 0: share by weight)
FEATURE_RUN_IN=vector_hnsw=runner  # where a feature's lines run, whatever its feature.yaml says (pstress or runner)
FEATURE_FEED=file             # run_in: pstress lines from a feed file instead of the live feed (default: live)
FEATURE_FEED_LINES=400        # file feed: fixed statements per feed file; unset: automatic (about what pstress ran from the last file)
FEATURE_WEIGHTS=fulltext.ddl=3,vector_hnsw.dup=17   # tag weights, see below
FEATURE_PSTRESS_TABLES=0      # every feature stays off pstress's tables ({pstress_table} lines and checks); to narrow a failure
```

A feature whose `requires:` the server lacks is skipped with a message;
the trial still runs.

### Single-threaded repro

With `THREADS=1` and the same `SEED`, a trial repeats statement for statement
(pstress's own statements and the feature lines), up to where one run ends:

```
THREADS=1
SEED=4242
FEATURE_CHECKS=0              # no checks, no max_rows trimming: pstress's one session does all the work
```

For this, a single-threaded run reads the schema just before each feature line
instead of once a second, so each line is filled from the state the statements
before it left. That costs about 12 ms per feature line, so far fewer feature
lines run per second (raise `FEATURE_FEED_WEIGHT` for more). With several
threads the schema is read once a second: their timing differs from run to
run anyway.

### Tag weights

The framework's counterpart of a C++ weight flag such as `--select-fulltext N`.
Tags are optional: a `[tag]` on a `queries.sql` line is a weight by itself
(default 1), and it multiplies the `w=` of its lines (0 turns them off,
2 doubles them). So a line runs in proportion to `w=` × its tags' weights.
Checks read them with `ctx.weight("name")`.

Like `DYNAMIC_QUERY_PARAMETER` for C++ pstress: defaults live with the
feature, per-run changes go in the config (`FEATURE_WEIGHTS=fulltext.ddl=3`).
List a tag under `weights:` in `feature.yaml` only to give it another default
or a help text:

```yaml
weights:
  ddl:    {default: 1, help: "index add/drop"}         # optional: only adds help
  risky:  {default: 0, help: "off unless a run turns it on"}
```
```
w=0.4  [ddl]        ALTER TABLE {table} ADD FULLTEXT INDEX ...
w=10   [search]     SELECT ... MATCH(...) AGAINST(...)
w=1    [ddl,risky]  ...                       -- weight 0.4 x ddl x risky
```

`ext/runner.py --list-weights [--features a,b]` prints every tag weight with its
help and the lines it controls. The values a trial used are in
`<trial>/features/weights.txt` and in `features_runner.log` (which also lists
every feature's tags at the start, so a mistyped tag shows there). An unknown
tag in `FEATURE_WEIGHTS` is an error.

Old names still work: `options:` in `feature.yaml`, `FEATURE_OPTIONS`,
runner `--option` / `--list-options`, and `ctx.option()`. Random tag weights
(`FEATURE_RANDOM_WEIGHTS` / `FEATURE_RANDOM_OPTIONS`) and `choices:` were
removed: the harness says so and ignores the setting, and a `feature.yaml`
with `choices:` is refused with a message.

There is no per-feature switch for pstress's tables: `FEATURE_PSTRESS_TABLES=0`
(runner `--no-pstress-tables`) keeps every feature off them for a run, lines and
checks, and is recorded in `weights.txt`.

### How much of the run is feature lines

Each trial's `features/summary.txt` ends with a `== mix` block: the share of
all statements that were feature lines, the busiest feature lines, and the
`FEATURE_FEED_WEIGHT` that would give about 25%, 50% or 75% feature lines
(the run log prints the main lines too). To aim for a share, run one short
trial and set the weight it suggests. For an older trial:
`python3 ext/mix.py <trial> --feed-weight N`.

## Trying a feature without the harness

```
python3 pstress/ext/runner.py --socket /path/to/mysqld.sock --features vector_hnsw \
    --trial-dir /tmp/try --seconds 60
cat /tmp/try/features/summary.txt
```

## feature.yaml

| key | meaning |
|---|---|
| `description` | one line |
| `requires` | named capabilities, e.g. `[hnsw]` or `[keyring]`; probes live in `ext/pstress_ext/caps.py` |
| `requires_sql` | optional: the feature's own probes, a list of statements that must each return a row; no framework edit needed |
| `table_prefix` | the feature's tables; `{table}` picks among tables with this prefix. Not needed by a feature that only uses pstress's tables (`pstress_tables: true`) |
| `setup` | statements run at the start of each trial; use `IF NOT EXISTS`, tables survive between trials |
| `session` | statements run on every new connection |
| `run_in` | optional: `pstress` (default) runs queries.sql in pstress-ps's own threads, as pstress's own statements run; `runner` runs them on the runner's own sessions instead. See below |
| `isolated_tables` | optional: `name: reason` for tables that some lines damage on purpose; only lines naming them (`{table:NAME}`) use them, the checks never do, and their statements are counted as `<feature>/isolated` |
| `isolated_expected_errors` | optional: extra expected codes for statements on isolated tables only |
| `max_rows` | optional: keep each table near this many rows; the runner deletes the oldest rows of a larger table every 2 s (counts are InnoDB estimates) |
| `expected_errors` | `code: reason` for errors that are normal for this feature; the framework already expects the common ones (below) |
| `known_bugs` | optional: `code: "which bug"` for errors a known server bug causes; counted on their own `KNOWN BUG` line in summary.txt, not as unexpected |
| `pstress_tables` | optional: `true` lets lines use pstress's own tables (`tt_N`) through `{pstress_table}`; see "pstress's own tables" below |
| `pstress_indexes` | optional, with `pstress_tables: true`: read-only lines may also use pstress's own indexes (e.g. search through the HNSW index of `tt_N_v`); see "pstress's own tables" below |
| `weights` | optional: the feature's tag weights, see "Tag weights" above (`options` is the old name) |

Every error not listed is counted as UNEXPECTED in `summary.txt`. Start with
an empty list, run, and add codes only once you know why they happen.

Expected without listing them:

| when | codes |
|---|---|
| always | 1205 lock wait timeout, 1213 deadlock |
| the feature uses pstress's tables or runs in pstress | 1146 table dropped, 1054 column dropped, 1072 key column dropped, 1814 tablespace discarded, 1412 table altered under a transaction |
| it has index DDL lines (repeat-safe, below) | 1091 index not there, 1061 index name in use, 1176 FORCE/USE INDEX names an index dropped meanwhile |

## run_in: runner or pstress

| | `pstress` (default) | `runner` |
|---|---|---|
| who runs queries.sql | pstress-ps's own threads, like pstress's own statements | the runner's FEATURE_THREADS sessions |
| inside pstress's transactions | yes (84% of statements in a test) | no |
| logs | pstress's thread logs, each statement tagged `/* fx:<feature>:<line> */` | `features/thread-N.sql` |
| extra connections on the server | none | FEATURE_THREADS |
| how much | the share FEATURE_FEED_WEIGHT gives of pstress's actions, like a C++ option's probability | as fast as FEATURE_THREADS sessions go |
| values | live feed (default): filled when a pstress thread asks for its next line; file feed (FEATURE_FEED=file): `features/feed.sql` rewritten every 2 s | fresh for every statement |

Measured, 6 trials each, 10 server connections in both: `vector_hnsw` in
pstress's threads ran half the statements of runner mode at weight 300 and
found about as many wrong answers (12 against 14); `encryption` in runner mode
held pstress's own throughput down to 62k statements a trial with its table
rebuilds, against 104k in pstress's threads. `runner` stays for hammering one
feature on its own connections.

pstress-run.py adds `--grammar-sql FEATURE_FEED_WEIGHT` (default 300, the
share of pstress's actions that run fed statements) to pstress-ps, and one of:

**Live feed (default):** `--grammar-socket <trial>/features/live.sock`. When a
pstress thread picks the grammar action it asks the runner `NEXT <thread>`;
the runner fills a line at that moment, from the latest schema snapshot, and
sends it; the thread runs it and answers `DONE <thread> <errno>:<µs>` for each
step. So a line is never older than the snapshot (at most 1 s), the
statistics get exact error codes with no log reading, and thread N's k-th
line comes from a seed of its own (seed, step, N, k). Measured against the
file feed on the same setup: 95.2% of fed statements ok instead of 90.2%,
stale-index errors (1176) 3.6 per 100 instead of 7.7, same throughput. Needs a
pstress-ps with `--grammar-socket`.

**File feed** (`FEATURE_FEED=file`, for a pstress-ps without
`--grammar-socket`): `--grammar-file <trial>/features/feed.sql
--grammar-file-reload 1`. The runner rewrites the file every 2 s, sized
automatically to about what pstress ran from the previous file
(FEATURE_FEED_LINES fixes it); after the trial it reads pstress's thread logs
back and counts every fed statement, matching error messages to
`expected_errors` codes with the server's `perror`.

With the file feed, all lines of one feed file are filled from the same schema snapshot, so a
file holds at most one schema-changing statement (ALTER TABLE, CREATE/DROP
INDEX, OPTIMIZE, TRUNCATE, RENAME) per table; otherwise the same change would
appear several times and all but the first would fail. The next file may
change that table again.

### Repeat-safe index DDL

pstress may run a fed line twice, and the line was filled from a schema
snapshot that may be 2 s old. So the framework turns a one-statement index
line into one that works whatever state it finds; write it plainly:

    ALTER TABLE {pstress_table} ADD FULLTEXT INDEX fx_ft1 ({column:text})
      runs as  /*try*/ DROP INDEX fx_ft1; ADD FULLTEXT INDEX fx_ft1 (...)
    ALTER TABLE {pstress_table:has=fulltext} DROP INDEX {index:fulltext}
      runs as  /*try*/ ADD FULLTEXT INDEX <it> (<its columns>); DROP INDEX <it>

(the second form for FULLTEXT and plain indexes the snapshot knows; others run
as written). Such lines are exempt from the one-change-per-table limit.

The same works by hand for any statement, with a `/*try*/` step: a step that
may fail without ending the line.

    /*try*/ ALTER TABLE {pstress_table} DROP INDEX fx_ft{free_suffix:fx_ft}; ALTER TABLE {pstress_table} ADD FULLTEXT INDEX fx_ft{free_suffix:fx_ft} ({column:text})

adds the index, or rebuilds it if it is already there (pstress runs a feed
line more than once). Lines with a `/*try*/` step are exempt from the limit
above. In the feed the step is followed by `/*fx:try*/`, which pstress-ps
treats like `/*fx:step*/` except that a failure does not end the line.
`{free_suffix}` is drawn once per line (a blank defined with
`@blank(name, per_line=True)`), so both steps name the same index.

Limits of `pstress`: each line runs on whichever pstress thread picks it, so
a statement that relies on an earlier *line* on the same session does not
work; put such statements on one line (see "several statements" below). A
fed statement must not contain `T` followed by a digit (pstress's grammar
placeholders); such lines are skipped. Checks always run on the runner.

## queries.sql

```
w=60   INSERT INTO {table} (v, n) VALUES ({vector}, {int:1-100})
w=0.02 TRUNCATE TABLE {table}
```

`w=` is a weight relative to the other lines (decimals are fine); an optional
`[group,...]` after it names the option groups that multiply it. Blanks:

| blank | becomes |
|---|---|
| `{table}` | a table of this feature, never an isolated one |
| `{table:NAME}` | exactly that table (typically an isolated one) |
| `{other_table}` | another table of this feature, or the same (joins) |
| `{index:vector}` | a vector index on that table; the line only runs on tables that have one |
| `{index_hint}` | usually nothing; sometimes `FORCE` / `USE` / `IGNORE INDEX (<vector index>)` |
| `{column:vector}` | a column of that type; the indexed one if the line also has `{index:...}` |
| `{vector}` | a vector literal of the right size, uniform in [-1, 1] (`TO_VECTOR` 1 time in 10) |
| `{vector:SHAPE}` | `zero`, `normal`, `cluster` (4 shared centres), `dup` (repeats a recent vector), `row` (an existing row, as a subquery), `extreme` (up to 1e30), `wrongdim`, `null` |
| `{metric}` / `{metric:bare}` | a DISTANCE metric (euclidean, euclidean_squared, cosine, dot, manhattan), quoted / unquoted |
| `{limit}` | `LIMIT n` with the C++ engine's distribution, sometimes `LIMIT offset, n` |
| `{id}` | a random id up to the table's highest |
| `{int:A-B}` | a random integer |
| `{columns:TYPE:A-B}` | A to B different columns of that type, comma separated (`{columns:TYPE}`: 1 to 3) |
| `{index_columns:TYPE}` | the column list of an index of that type (the same index as `{index:TYPE}`), e.g. for `MATCH(...)` |
| `{pk}` | the table's primary key column (the first, if several) |
| `{pstress_table}` / `{pstress_table:COND,...}` | one of pstress's tables instead of the feature's. Conditions: `has=X` (a column of type X or one of our indexes of type X; `has=generated`: a generated column), `no=X` (the opposite), `not=partitioned`, `is=partitioned`; e.g. `{pstress_table:no=fulltext,not=partitioned}` |
| `{yourname}` / `{yourname:ARG}` | a blank defined in the feature's `blanks.py` |

Type `text` (in `{column:text}`, `{columns:text}`) means any character column:
char, varchar, tinytext ... longtext.

### blanks.py: blanks of the feature's own

Values only one feature needs (FULLTEXT search words, a JSON document, ...)
belong in the feature folder, not in the framework:

```python
from pstress_ext.template import blank

@blank("words")
def words(b):                         # {words} or {words:ARG}
    room = b.char_length("text") or 60   # length of the line's {column:text}
    return "'" + " ".join(b.rng.choice(["red", "fox"]) for _ in range(3))[:room] + "'"
```

`b` gives `rng`, `arg` (the text after the colon), `table` (the line's table),
`column(type)` (the column the line's `{column:type}` chose) and
`char_length(type)`.
| `{choice:a\|b\|c}` | one of the words |

Blanks cannot be nested (`{vector:{choice:...}}`); write one line per variant.
A line with several statements separated by `;` (for example `SET @q = ...;
PREPARE ...; EXECUTE ...`) runs them in order on one session and stops at
the first one that fails, in both modes. In the feed (`run_in: pstress`) the
steps are joined by `/*fx:step*/` and pstress-ps runs them on one connection,
inside whatever transaction that thread has open. Every step counts as a
statement in `summary.txt`; the line counts once, as OK when all steps were.

pstress-ps treats an upper-case `T` followed by a digit (`T1`, `T2`) anywhere
in a fed line as its own table placeholder and rewrites it. So a `run_in:
pstress` line that has one in its text is refused when the feature loads
(write `t1`), and a filled line whose value happens to contain one is dropped
and counted in `summary.txt` under the runner cost.

A statement that leaves a table broken for everything else (for example a
shorter vector in a `VECTOR(n)` column, extreme values, a dimension change
with rows in place) belongs on an isolated table, so it cannot hide results
on the normal ones.

A typo in a blank stops the runner at start-up and names the file and line.

## pstress's own tables

With `pstress_tables: true` a feature can also work on the tables pstress
created (`tt_1`, `tt_2_p`, ...), through `{pstress_table}`. pstress builds
every statement from its own in-memory picture of those tables, so a feature
must never change anything pstress knows about. The loader refuses any line
that could (rules in `ext/pstress_ext/guard.py`). On a pstress table a line may:

- read: `SELECT ...`, `EXPLAIN ...`, `CHECK TABLE`
- add or drop **its own** indexes, named `fx_...`:
  `ALTER TABLE {pstress_table} ADD FULLTEXT INDEX fx_ft1 ({columns:text:1-2})`,
  `... DROP INDEX {index:fulltext}`, `CREATE INDEX fx_... ON ...`, `DROP INDEX fx_... ON ...`
  (with optional `ALGORITHM=` / `LOCK=` / `WITH PARSER`)
- update character columns: `UPDATE {pstress_table} SET {column:text} = {words} WHERE {pk} = ...`
- `OPTIMIZE TABLE`, `ANALYZE TABLE`

Every write must run in pstress's threads: `run_in: pstress`. Reads may also
run on the runner. A literal pstress table name (`tt_3`) is refused in any line.

What the blanks see on a pstress table: `{index:TYPE}` and `{index_columns:TYPE}`
only ever mean one of our `fx_` indexes, never pstress's; `{column:...}` and
`{columns:...}` never offer a generated column (it cannot be written), and in
a line that creates an index (`ADD ... INDEX/KEY`, `CREATE ... INDEX`) never a
Percona compressed column (it cannot be indexed; read from `SHOW CREATE TABLE`,
which is the only place the server shows it).

With `pstress_indexes: true`, a line that only reads (every step `SELECT`,
`EXPLAIN`, `WITH` or `SET`) is offered pstress's own indexes too, through
`{index:TYPE}`, `{index_columns:TYPE}` and `{index_hint}`. That is how
`vector_hnsw`'s `{pstress_table:has=vector}` lines search through the HNSW index pstress made
on its vector tables (`tt_N_vhnsw...`), while pstress keeps doing the rows and
the index DDL. A line that changes something never gets pstress's indexes. In a check,
`t.indexes_of_type("vector", theirs=True)` does the same.

Features can share Python: the features folder is importable, so one
feature's checks can use another's helpers (`from vector_hnsw import hnsw_checks`).

The picture is at most a second old: pstress renames and drops columns and tables
all the time, so expect errors such as 1054, 1072, 1146 and 1091.

`ctx.pstress_tables()` in a check returns them (read them, never change them).

## checks.py

Why checks: pstress (and the rest of this framework) only notices a crash, an
assertion or an error code. Many feature bugs are silent instead: a statement
succeeds and returns the wrong rows, such as an HNSW index that no longer
reaches some rows, or a FULLTEXT index that misses a word. A check finds those
by computing the same answer two ways and comparing them (index vs exact scan,
MATCH vs a plain scan, a row's own vector finds the row, CHECK TABLE). A check
failure is a wrong answer from the server, so the trial is kept, like a crash.

```python
from pstress_ext.feature import check

@check(every=10)                      # seconds
def my_check(ctx):
    t = ctx.rng.choice(ctx.tables())
    n = ctx.value(f"SELECT COUNT(*) FROM {t.name}")
    if n < 0:
        ctx.fail("negative row count", table=t.name)
```

`ctx` gives: `tables()`, `pstress_tables()` (with `pstress_tables: true`), `query(sql)` (rows), `value(sql)` (first value), `check_table(name)` (CHECK TABLE's problems, [] if none; a busy table gives no verdict),
`vector(dim)`, `rng`, `no_verdict(reason)` (cannot decide this time, not a
failure), `fail(message, **details)` (a wrong result: the trial is kept, like
a crash). A check must only fail when the answer is certainly wrong; anything
concurrency could explain is `no_verdict`. See `vector_hnsw/checks.py`.

## Repro files

A check that passes `repro=` to `ctx.fail()` gets a SQL file that reproduces
the failure, written and verified by the framework:

```python
ctx.fail("the index returned 179 of 377 rows", table=t.name,
         repro=dict(table=t.name,
                    query="SELECT COUNT(*) FROM (SELECT ... FORCE INDEX (vk) ...) x",
                    expect=f"SELECT COUNT(*) FROM {t.name}",   # must return the same rows
                    session=["SET SESSION innodb_hnsw_ef_search = 100000"]))
```

Call it inside `with ctx.consistent():` (one consistent snapshot for the
whole block, committed at its end): the rows are then read in the same
snapshot the check judged. Outside it they are read just after the failure,
in a new snapshot. The file's header says which.

The file holds the table (`SHOW CREATE TABLE`, foreign keys left out), all its
rows in primary key order with exact bytes, the session settings, the query
and the expect query. The framework loads it 3 times into a scratch database
`fx_repro` on the trial's server and writes the verdict into its header:
`REPRODUCES (n of 3 loads)` or `does not reproduce from a snapshot` (the
history leading to the failure matters). Run it anywhere with
`mysql -uroot < file.sql` (prints both results), or check it with
`python3 ext/repro.py <file or trial dir> --socket <socket>` (exit 1 if it
reproduces).

Make it smaller with `--shrink` (on a scratch server; `--budget` seconds per
file, default 120): it drops rows, then secondary indexes and columns the
query does not name, keeping each change only while the failure still shows
in at least 1 of 3 loads, and writes `<file>.min.sql`. An 80-row, 7-column
HNSW failure on a pstress table came down to 8 rows and 2 columns this way.

### What happened before a failure: the timeline

```
python3 ext/timeline.py runs/<id>/<n> --failure 1 --writes --before 30
```

One list from every log of the trial (pstress's threads, the runner, the
checks), in local time to the microsecond: thread, S/F, duration, the
statement (long vectors shortened), the error of a failed one, and failed
checks as "── FAILED". `--failure N` takes the Nth failure's table and stops at
its check's snapshot; `--table`, `--around HH:MM:SS`, `--before/--after`,
`--writes` (only changes and transactions), `--errors`, `--full`.

### When a snapshot does not reproduce: history replay

Some failures depend on how the table got there (rows added one at a time,
deleted, rebuilt while other threads worked), not only on its rows. For those:

```
python3 ext/history.py runs/<id>/<n> --repro runs/<id>/<n>/features/repro/<file>.sql \
    --basedir <mysql build> [--attempts 3] [--speed 1]
```

It starts a scratch mysqld on a copy of the data the trial started from (the
previous trial's datadir), takes the statements that touched the failing table
from pstress's thread logs and the runner's logs, up to the moment the check's
snapshot began, and replays them with one connection per original thread at
their original times; then it runs the repro file's query and expect. Both
logs give every statement's start in microseconds (pstress: its
`--log-query-duration` offsets and the start time at the top of each thread
log; the runner: `-- t=` after each statement). The statements and the verdict
go to `<file>.history.tsv`. A failure that no snapshot reproduced came back 3
of 3 times this way (4986 statements, 6 threads, 71 s).

After a server crash, `--crash` (instead of `--repro`) replays every table's
statements up to the crash in `log/master.err`; it reproduces if the scratch
server crashes too. A crash also depends on server state the logs don't hold
(which tables are cached), so two options help:

```
python3 ext/history.py runs/<id>/<n> --crash --basedir <mysql build> \
    [--mysqld-opt=--table-definition-cache=400] [--hammer 60]
```

`--mysqld-opt` (repeatable) passes an option to the scratch mysqld.
`--hammer SECONDS` then loops the statements that were running at the crash
(the ones that got "Lost connection"), each original thread on its own
connection. A replay that crashes keeps the server's log as
`crash.history.attemptN.err.log`. For run 853480/2 (FULLTEXT
`pars0pars.cc:745`): 0 of 3 plain, 0 of 3 with `--hammer 60`, 4 of 4 with
`--table-definition-cache=400`.

## What a trial leaves in `<trial>/features/`

| file | content |
|---|---|
| `summary.txt` | statements and success rate, errors by code, runs and success per line of queries.sql, check results |
| `thread-N.sql` | every statement a worker ran, each followed by `-- t=<microseconds since the epoch>`; errors and a time stamp each second as comments |
| `checks-<feature>.sql` | every statement the checks ran |
| `FAILED` | one JSON line per failed check; its presence makes pstress-run keep the trial |
| `repro/<feature>.<check>.<n>.sql` | a repro of a failed check (at most 3 per check per trial): the table and the failing query, see "Repro files" |
