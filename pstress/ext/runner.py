#!/usr/bin/env python3
"""pstress feature runner.

Runs next to pstress-ps during one trial, on the same server, and drives the
feature folders in pstress/features/. pstress-run.py starts it after the
server is up and stops it (SIGTERM) before the server is killed.

Output, in <trial-dir>/features/:
  thread-N.sql    every statement a worker ran, errors as comments (replayable)
  checks.sql      every statement the checks ran
  summary.txt     per feature: statements, error codes, check results
  FAILED          one JSON line per failed check (only if a check failed);
                  pstress-run.py keeps the trial when this file exists

Run by hand against any server:
  python3 pstress/ext/runner.py --socket /tmp/mysql.sock --features vector_hnsw \\
      --trial-dir /tmp/fx --seconds 60
"""

import argparse
import os
import random
import resource
import re
import signal
import sys
import threading
import time

from pymysql.constants import SERVER_STATUS

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pstress_ext import caps, feed, server                      # noqa: E402
from pstress_ext.db import Db, StatementError  # noqa: E402
from pstress_ext.feature import (Feature, CheckContext, NoVerdict,  # noqa: E402
                                 stats_name, expected_errors_by_name, stats_names,
                                 known_bugs_by_name)
from pstress_ext.live import LiveFeed  # noqa: E402
from pstress_ext.schema import PSTRESS_PREFIX, Schema           # noqa: E402
from pstress_ext.stats import Stats                             # noqa: E402
from pstress_ext.template import steps                          # noqa: E402

DEFAULT_SESSION = [
    # keep a blocked statement from holding a worker for the whole trial
    "SET SESSION lock_wait_timeout = 5",
    "SET SESSION innodb_lock_wait_timeout = 5",
]
# Checks read in one consistent snapshot, which only holds in REPEATABLE READ;
# the server's default may be READ COMMITTED (--transaction-isolation). Only the
# check connection is pinned: feature lines keep the server's own level.
CHECK_SESSION = DEFAULT_SESSION + ["SET SESSION transaction_isolation = 'REPEATABLE-READ'"]
FEATURES_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "features")


def parse_args():
    p = argparse.ArgumentParser(description="pstress feature runner")
    p.add_argument("--socket")
    p.add_argument("--database", default="test")
    p.add_argument("--user", default="root")
    p.add_argument("--features", help="comma separated folder names")
    p.add_argument("--features-dir", default=FEATURES_DIR)
    p.add_argument("--threads", type=int, default=4)
    p.add_argument("--seconds", type=int, default=60)
    p.add_argument("--seed", default="1")
    p.add_argument("--step", default="1")
    p.add_argument("--trial-dir")
    p.add_argument("--feed-file", help="statement feed for run_in: pstress features "
                   "(pstress-ps --grammar-file); required when such a feature is enabled")
    p.add_argument("--run-in", action="append", default=[], metavar="FEATURE=runner|pstress",
                   help="run a feature's lines in the runner or in pstress's threads, whatever "
                        "its feature.yaml says (repeatable)")
    p.add_argument("--live-socket", help="live feed: serve run_in: pstress lines on this unix "
                   "socket, one at a time when pstress-ps (--grammar-socket) asks, instead of "
                   "writing --feed-file")
    p.add_argument("--feed-lines", type=int, default=0,
                   help="statements per feed file; 0 (default): automatic, about as many "
                        "as pstress ran from the previous file")
    p.add_argument("--pstress-logdir", help="where pstress-ps writes its thread logs "
                   "(default: --trial-dir)")
    p.add_argument("--perror", help="the server's perror binary, to match the error "
                   "messages in pstress's logs to the codes in expected_errors")
    p.add_argument("--weight", "--option", dest="weight", action="append", default=[],
                   metavar="FEATURE.TAG=VALUE",
                   help="set a tag weight (see --list-weights); repeatable. --option is its old name")
    p.add_argument("--no-pstress-tables", action="store_true",
                   help="keep every feature off pstress's tables: {pstress_table} lines "
                        "and checks on them stop (to narrow a failure)")
    p.add_argument("--no-checks", action="store_true",
                   help="run no checks and no max_rows trimming, so the runner opens no "
                        "connection of its own besides setup and the schema reader "
                        "(a single-threaded repro: pstress's one session does all the work)")
    p.add_argument("--schema-per-line", action="store_true",
                   help="live feed: read the schema again just before each fed line, "
                        "instead of every second, so a same-seed single-threaded run hands "
                        "out the same lines (slower: one schema read per line)")
    p.add_argument("--list-weights", "--list-options", dest="list_weights", action="store_true",
                   help="print the tag weights of the --features (or of all features) and exit")
    args = p.parse_args()
    if not args.list_weights:
        missing = [o for o, v in (("--socket", args.socket), ("--features", args.features),
                                  ("--trial-dir", args.trial_dir)) if not v]
        if missing:
            p.error("the following arguments are required: " + ", ".join(missing))
    return args


def list_weights(args):
    names = ([n.strip() for n in args.features.split(",") if n.strip()] if args.features
             else sorted(d for d in os.listdir(args.features_dir)
                         if os.path.exists(os.path.join(args.features_dir, d, "feature.yaml"))))
    for name in names:
        f = Feature(os.path.join(args.features_dir, name))
        print(f"{f.name}: {f.description}")
        if not f.weights:
            print("    (no tag weights)")
        for o, spec in sorted(f.weights.items()):
            lines = [t.where.rsplit(":", 1)[1] for t in f.queries if o in t.groups]
            print(f"    {f.name}.{o}={spec['default']:g}  {spec['help']}")
            print(f"        multiplies queries.sql lines {', '.join(lines) or '(none)'}")


def choose_weights(args, features):
    """Tag weights for this trial: the defaults, then --weight."""
    chosen = {f.name: {} for f in features}
    by_name = {f.name: f for f in features}
    for item in args.weight:
        m = re.fullmatch(r"([\w-]+)\.(\w+)=([0-9.]+)", item.strip())
        if not m:
            raise ValueError(f"--weight {item!r}: write FEATURE.TAG=VALUE, e.g. fulltext.ddl=2")
        fname, oname, value = m.groups()
        if fname not in by_name:
            raise ValueError(f"--weight {item!r}: feature {fname} is not enabled")
        chosen[fname][oname] = float(value)
    for f in features:
        f.apply_weights(chosen[f.name])
        # run-wide: every feature stays off pstress's tables (to narrow a failure)
        if getattr(args, "no_pstress_tables", False):
            f.keep_off_pstress_tables()
    return {f.name: dict(f.weight_values) for f in features}


def settings_changed(args, active, schema, stats, out_dir, stop):
    """Save this trial's server settings (features/server.txt), log what changed
    since the previous trial, and handle depends_on: a feature whose data was
    written under other values gets its @on_change functions run; without them
    (or if they fail) its checks are off, until they run successfully."""
    with open(os.path.join(out_dir, "setup.sql"), "a", buffering=1) as state_log:
        db = Db(args.socket, args.database, state_log, Stats(), {}, DEFAULT_SESSION, args.user)
        if not db.connect(stop):
            return
        try:
            snap = server.snapshot(db)
            server.write_snapshot(os.path.join(out_dir, "server.txt"), snap)
            state = server.load_state(db)
            before = {n: v for (sc, n), v in state.items() if sc == server.SERVER_SCOPE}
            if before:
                diff = server.changed(before, snap)
                if diff:
                    shown = ", ".join(f"{n} {o}→{v}" for n, o, v in diff[:15])
                    more = f" (and {len(diff) - 15} more, see features/server.txt)" if len(diff) > 15 else ""
                    log(f"server settings changed since the previous trial: {shown}{more}")
            for f in active:
                if not f.depends_on:
                    continue
                unknown = [v for v in f.depends_on if v not in snap]
                if unknown:
                    log(f"feature {f.name}: depends_on names unknown variable(s) {', '.join(unknown)}; ignored")
                now = {v: snap[v] for v in f.depends_on if v in snap}
                was = {v: state[(f.name, v)] for v in now if (f.name, v) in state}
                diff = {v: (was[v], now[v]) for v in was if was[v] != now[v]}
                if diff:
                    what = ", ".join(f"{v} {o}→{n}" for v, (o, n) in diff.items())
                    ok = bool(f.on_change)
                    for fn in f.on_change:
                        try:
                            fn(CheckContext(f, fn.__name__, db, schema, random.Random(0), stats, None))
                            schema.refresh()
                        except Exception as e:      # an on_change failure keeps the checks off
                            ok = False
                            log(f"feature {f.name}: on_change {fn.__name__} failed: {type(e).__name__}: {e}")
                    if not ok:
                        f.checks_off = (f"its data was written with {what}; checks are off "
                                        + ("until its on_change succeeds" if f.on_change
                                           else "for the rest of this run (no @on_change in checks.py)"))
                        log(f"feature {f.name}: {f.checks_off}")
                        continue                    # keep the old values: the data still has them
                    log(f"feature {f.name}: {what} since its data was written; ran "
                        + ", ".join(fn.__name__ for fn in f.on_change))
                server.save_state(db, f.name, now)
            server.save_state(db, server.SERVER_SCOPE, snap)
        except StatementError as e:
            log(f"server settings: could not read or save them ({e}); depends_on not checked this trial")
        finally:
            db.close()


def log(msg):
    print(time.strftime("[%H:%M:%S] ") + msg, flush=True)


def worker(n, args, features, schema, stats, stop, out_dir):
    rng = random.Random(f"{args.seed}-{args.step}-{n}")
    pool = [(f, t) for f in features for t in f.queries if t.eff > 0]
    if not pool:
        return
    weights = [t.eff for _, t in pool]
    session = DEFAULT_SESSION + [s for f in features for s in f.session]
    with open(os.path.join(out_dir, f"thread-{n}.sql"), "w", buffering=1) as sql_log:
        db = Db(args.socket, args.database, sql_log, stats,
                expected_errors_by_name(features), session, args.user)
        while not stop.is_set():
            if db.conn is None and not db.connect(stop):
                continue
            feature, template = rng.choices(pool, weights)[0]
            name = stats_name(feature, template)
            sql = template.fill(rng, schema.tables(feature.table_prefix), feature.isolated,
                                  schema.tables(PSTRESS_PREFIX) if feature.pstress_tables else ())
            if sql is None:
                stats.skipped(name)
                stop.wait(0.05)
                continue
            try:
                # a line with several statements runs them in order on this
                # session; the first error ends the line, unless the step was
                # written /*try*/
                for step, may_fail in (steps(sql) if template.multi else [(sql, False)]):
                    try:
                        db.run(step, name)
                    except StatementError:
                        if not may_fail:
                            raise
                stats.line(name, template.where, True)
            except StatementError:
                stats.line(name, template.where, False)
        db.close()


def checker(feature, args, schema, stats, stop, out_dir, fail_file):
    rng = random.Random(f"{args.seed}-{args.step}-check-{feature.name}")
    with open(os.path.join(out_dir, f"checks-{feature.name}.sql"), "w", buffering=1) as sql_log:
        db = Db(args.socket, args.database, sql_log, stats,
                {feature.name: feature.expected_errors}, CHECK_SESSION + feature.session, args.user)
        # first round after a short warm-up, so tables have rows
        due = {c: time.time() + min(10, c.every) for c in feature.checks}
        while not stop.is_set():
            if db.conn is None and not db.connect(stop):
                continue
            c = min(due, key=due.get)
            if stop.wait(max(0.0, due[c] - time.time())):
                break
            due[c] = time.time() + c.every
            ctx = CheckContext(feature, c.__name__, db, schema, rng, stats, fail_file)
            sql_log.write(f"# check {c.__name__}\n")
            began = time.monotonic()
            try:
                c(ctx)
                outcome = "fail" if ctx.failed else "verdict"
            except NoVerdict as e:
                outcome = str(e)
            except Exception as e:  # a bug in checks.py must not stop the run
                outcome = f"check raised {type(e).__name__}"
                log(f"{feature.name}.{c.__name__} raised {type(e).__name__}: {e}")
            if ctx.failed:
                outcome = "fail"
                log(f"CHECK FAILED: {feature.name}.{c.__name__} (see FAILED)")
            stats.check(feature.name, c.__name__, outcome)
            stats.timed(f"check {feature.name}.{c.__name__}", time.monotonic() - began)
            end_open_transaction(db, feature.name)
        db.close()


def end_open_transaction(db, feature_name):
    """After a check: roll back only if a transaction is still open (the
    check raised inside ctx.consistent(), or ran its own START TRANSACTION),
    so the next check does not run in a stale snapshot or keep row locks.
    The server says so in every reply's status flags; a plain autocommit read
    or a COMMIT clears it, so the checks log shows a ROLLBACK only when one
    undid something. A failed statement's reply carries no status, so the
    flag keeps its last value: an open transaction still gets its ROLLBACK."""
    if db.conn is not None and db.conn.server_status & SERVER_STATUS.SERVER_STATUS_IN_TRANS:
        db.try_run("ROLLBACK", feature_name)


def trimmer(feature, args, stats, stop, out_dir, every=2.0, batch=1000):
    """Keep each table of a feature with max_rows near that size: delete the
    oldest rows (primary key order) of any table above it. Row counts are
    InnoDB's estimates, so the size is approximate."""
    with open(os.path.join(out_dir, f"trim-{feature.name}.sql"), "w", buffering=1) as sql_log:
        db = Db(args.socket, args.database, sql_log, Stats(),
                {feature.name: feature.expected_errors},
                DEFAULT_SESSION + ["SET SESSION information_schema_stats_expiry = 0"], args.user)
        while not stop.wait(every):
            if db.conn is None and not db.connect(stop):
                continue
            rows = db.try_run(
                "SELECT table_name, table_rows FROM information_schema.tables "
                f"WHERE table_schema = '{args.database}' AND table_name LIKE '{feature.table_prefix}%'")
            for table, n in rows or ():
                over = (n or 0) - feature.max_rows
                if over > 0:
                    k = min(over + feature.max_rows // 10, batch)
                    if db.try_run(f"DELETE FROM {table} LIMIT {k}", feature.name) is not None:
                        stats.trim(feature.name, db.conn.affected_rows() if db.conn else 0)
        db.close()


def main():
    args = parse_args()
    if args.list_weights:
        list_weights(args)
        return 0
    out_dir = os.path.join(args.trial_dir, "features")
    os.makedirs(out_dir, exist_ok=True)
    fail_file = os.path.join(out_dir, "FAILED")
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())

    features = [Feature(os.path.join(args.features_dir, name.strip()))
                for name in args.features.split(",") if name.strip()]
    try:
        chosen = choose_weights(args, features)
    except ValueError as e:
        log(str(e))
        return 1
    if args.no_pstress_tables:
        log("--no-pstress-tables: lines and checks on pstress's tables are off")
    if args.no_checks:
        log("--no-checks: no checks and no max_rows trimming this trial (FEATURE_CHECKS=0)")
    with open(os.path.join(out_dir, "weights.txt"), "w") as f:
        if args.no_pstress_tables:
            f.write("# --no-pstress-tables (FEATURE_PSTRESS_TABLES=0)\n")
        if args.no_checks:
            f.write("# --no-checks (FEATURE_CHECKS=0): no checks, no max_rows trimming\n")
        for fname, values in chosen.items():
            for oname, v in sorted(values.items()):
                f.write(f"{fname}.{oname}={v:g}\n")
    for fname, values in chosen.items():
        if values:
            log(f"feature {fname} weights: " + " ".join(f"{k}={v:g}" for k, v in sorted(values.items())))
    stats = Stats()
    stats.known_bugs = known_bugs_by_name(features)

    # capability probes and one-time setup, on one connection
    with open(os.path.join(out_dir, "setup.sql"), "w", buffering=1) as setup_log:
        db = Db(args.socket, args.database, setup_log, stats,
                expected_errors_by_name(features), DEFAULT_SESSION, args.user)
        if not db.connect(stop):
            log("cannot connect to the server, giving up")
            return 1
        # like pstress, look at the server again every trial: one that rejects
        # writes would fail every feature line, so step aside for this trial
        unhealthy = server.health(db)
        if unhealthy:
            log("server rejects writes this trial: " + "; ".join(unhealthy)
                + ". Feature lines and checks are off for this trial; pstress runs alone")
            db.close()
            return 0
        active = []
        for f in features:
            absent = caps.missing(db, f.requires) + caps.missing_sql(db, f.requires_sql)
            if absent:
                log(f"feature {f.name}: skipped, server lacks {', '.join(absent)}")
                continue
            for sql in f.setup:
                db.try_run(sql, f.name)
            active.append(f)
            log(f"feature {f.name}: {len(f.queries)} statement lines, "
                f"{len(f.checks)} checks")
        db.close()
    if not active:
        log("no feature can run on this server")
        return 0

    schema_log = open(os.path.join(out_dir, "schema.sql"), "w", buffering=1)
    schema_db = Db(args.socket, args.database, schema_log, Stats(), {},
                   ["SET SESSION information_schema_stats_expiry = 0",
                    "SET SESSION lock_wait_timeout = 1"], args.user)
    schema = Schema(schema_db, args.database, [f.table_prefix for f in active]
                    + ([PSTRESS_PREFIX] if any(f.pstress_tables for f in active) else []))
    schema_db.connect(stop)
    schema.refresh()
    settings_changed(args, active, schema, stats, out_dir, stop)

    for item in args.run_in:
        name, _, mode = item.partition("=")
        for f in active:
            if f.name == name.strip():
                f.set_run_in(mode.strip())
                log(f"feature {f.name}: run_in {f.run_in} (--run-in)")
    own = [f for f in active if f.run_in == "runner"]
    fed = [f for f in active if f.run_in == "pstress"]
    live = None
    if fed and args.live_socket:
        live = LiveFeed(args.live_socket, fed, schema, stats, f"{args.seed}-{args.step}",
                        schema_per_line=args.schema_per_line, stop=stop)
        if args.schema_per_line:
            log("--schema-per-line: the schema is read again before each fed line, "
                "not every second (single-threaded repro)")
        live.start()
    elif fed and not args.feed_file:
        names = ', '.join(f.name for f in fed)
        log(f"no pstress to run {names}'s lines (run_in: pstress): give --live-socket or --feed-file, "
            f"or --run-in {fed[0].name}=runner to run them here; not running them")
        fed = []

    # with --schema-per-line the live feed reads the schema itself; a second
    # reader on the same connection would clash with it
    threads = ([] if live is not None and live.schema_per_line else
               [threading.Thread(target=schema.keep_fresh, args=(stop, 1.0, stats), daemon=True)])
    if own:
        threads += [threading.Thread(target=worker, args=(n, args, own, schema, stats, stop, out_dir), daemon=True)
                    for n in range(args.threads)]
    if fed and not live:
        threads += [threading.Thread(target=feed.feeder, args=(fed, schema, stats, stop, args.feed_file, f"{args.seed}-{args.step}", 2.0, args.feed_lines,
                                           args.pstress_logdir or args.trial_dir),
                                     daemon=True)]
    threads += [threading.Thread(target=checker, args=(f, args, schema, stats, stop, out_dir, fail_file), daemon=True)
                for f in active if f.checks and not getattr(f, "checks_off", None) and not args.no_checks]
    threads += [threading.Thread(target=trimmer, args=(f, args, stats, stop, out_dir), daemon=True)
                for f in active if f.max_rows and not args.no_checks]
    started = time.time()
    for t in threads:
        t.start()
    log(f"running {args.threads if own else 0} workers"
        + (f", feeding {', '.join(f.name for f in fed)} to pstress via "
           + (f"the live socket {args.live_socket}" if live else args.feed_file) if fed else "")
        + f" for up to {args.seconds}s")

    stop.wait(args.seconds)
    stop.set()
    deadline = time.time() + 10
    for t in threads:
        t.join(max(0.0, deadline - time.time()))

    if live:
        live.stop()     # its statistics came with each DONE: nothing to read back
    elif fed:
        patterns = {}
        for f in fed:
            for key, codes in expected_errors_by_name([f]).items():
                patterns[key] = feed.error_patterns(codes, args.perror) if args.perror else {}
            if f.expected_errors and not patterns[f.name]:
                log(f"feature {f.name}: no --perror, so all its errors in pstress's logs count as unexpected")
        n = feed.count_from_pstress_logs(fed, args.pstress_logdir or args.trial_dir, stats, patterns,
                                         lambda f: f.folder.rstrip("/"))
        log(f"read {n} fed statements back from pstress's thread logs")

    usage = resource.getrusage(resource.RUSAGE_SELF)
    fed_lines = (sum(runs for name in stats_names(fed) for runs, _ in stats.lines[name].values())
                 if fed else None)
    summary = ("checks: off (--no-checks, FEATURE_CHECKS=0); no max_rows trimming\n" if args.no_checks else "") \
        + stats.report(stats_names(active)) + stats.cost_report(
        usage.ru_utime + usage.ru_stime, time.time() - started, fed_lines)
    with open(os.path.join(out_dir, "summary.txt"), "w") as f:
        f.write(summary)
    print(summary, end="", flush=True)
    if os.path.exists(fail_file):
        log(f"one or more checks FAILED, see {fail_file}")
        return 3
    return 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)   # do not wait for workers stuck in a long statement
