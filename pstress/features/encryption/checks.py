"""Result checks for the encryption feature.

encryption_flag_matches_tablespace
    A table carries ENCRYPTION='Y' in its options exactly when its tablespace
    is encrypted (INFORMATION_SCHEMA.INNODB_TABLESPACES.ENCRYPTION = 'Y').
    Tried by hand: a table in a general tablespace follows the tablespace
    (ALTER TABLESPACE ... ENCRYPTION='N' removes the table's option). A DDL in
    progress may show the two halfway, so a mismatch must persist over three
    readings one second apart.

indexes_agree_in_snapshot
    In one consistent snapshot, the row count through the primary key equals
    the row count through the secondary index kn. Pages lost or misread around
    an encryption change or a key rotation would make them differ.

check_table_ok
    CHECK TABLE says OK.

pstress_flag_matches_tablespace (prototype)
    encryption_flag_matches_tablespace on pstress's own tables (tt_N, partitions
    included). pstress changes their encryption itself (ALTER TABLE ...
    ENCRYPTION, tablespace moves, ALTER DATABASE ... ENCRYPTION) and nothing
    checked the outcome. Read only.

encrypted_files_hide_rows (prototype)
    queries.sql writes a marker string into the feature's tables. A tablespace
    that says it is encrypted must not show that marker in plain text in its
    file on disk. Pages reach the disk later than the INSERT, so a missing
    marker proves nothing; only a marker found in an encrypted tablespace's
    file counts, and only if it is still there, still flagged encrypted, 3 s
    later. No verdict while an ALTER TABLESPACE runs (or ran) in that window:
    during ALTER TABLESPACE ... ENCRYPTION='N' InnoDB writes every page in
    plain text from the start, but INNODB_TABLESPACES (read from the data
    dictionary) says 'Y' until the statement ends, which can take a minute
    under load. Tried on 9.7.4 (Dec 2026): all hits were inside such a window;
    with no decryption running, a finished ENCRYPTION='Y' leaves no plain text,
    free pages included.

encrypted_logs_hide_rows (prototype)
    The check writes a fresh token on its own connection (INSERT, then an UPDATE
    so the old value goes to the undo log) and looks for it in plain text in the
    redo log files, the current binlog file and the undo tablespaces. A log is
    judged only when its encryption was ON before and after the write (for the
    binlog: the same current file, which says Encrypted = Yes). The token is new,
    so plain text written before encryption was switched on cannot match. A leak
    must repeat with a second token before it counts. Undo pages reach the disk
    late, so for undo only a leak means anything.
"""

import glob
import os
import time

from pstress_ext.feature import check

FLAGS_SQL = (
    "SELECT t.table_name, t.create_options, s.name, s.encryption "
    "FROM information_schema.tables t "
    "JOIN information_schema.innodb_tables it ON it.name = CONCAT(t.table_schema, '/', t.table_name) "
    "JOIN information_schema.innodb_tablespaces s ON s.space = it.space "
    "WHERE t.table_schema = DATABASE() AND t.table_name LIKE '{like}'")

# partitions: one InnoDB table, and tablespace, per partition (tt_1#p#p0 ...)
PART_FLAGS_SQL = (
    "SELECT CONCAT(t.table_name, ' ', SUBSTRING_INDEX(it.name, '#', -2)), t.create_options, s.name, s.encryption "
    "FROM information_schema.tables t "
    "JOIN information_schema.innodb_tables it ON it.name LIKE CONCAT(t.table_schema, '/', t.table_name, '#p#%') "
    "JOIN information_schema.innodb_tablespaces s ON s.space = it.space "
    "WHERE t.table_schema = DATABASE() AND t.table_name LIKE '{like}' AND s.state = 'normal'")


def mismatches(ctx, like="fx_enc%", partitions=False):
    """Tables (or partitions) whose ENCRYPTION option disagrees with their tablespace."""
    bad = {}
    rows = list(ctx.query(FLAGS_SQL.format(like=like)))
    if partitions:
        rows += list(ctx.query(PART_FLAGS_SQL.format(like=like)))
    for table, options, space, encrypted in rows:
        says_yes = "ENCRYPTION='Y'" in (options or "")
        if says_yes != (encrypted == "Y"):
            bad[table] = f"options [{options}], tablespace {space} encryption={encrypted}"
    return bad


@check(every=5)
def encryption_flag_matches_tablespace(ctx):
    bad = mismatches(ctx)
    for _ in range(2):
        if not bad:
            return
        time.sleep(1)
        now = mismatches(ctx)
        bad = {t: why for t, why in bad.items() if t in now}
    for table, why in bad.items():
        ctx.fail("table ENCRYPTION option disagrees with its tablespace for 3 s", table=table, state=why)


@check(every=5)
def pstress_flag_matches_tablespace(ctx):
    if not ctx.pstress_tables():
        ctx.no_verdict("no pstress tables")
    bad = mismatches(ctx, "tt\\_%", partitions=True)
    for _ in range(2):
        if not bad:
            return
        time.sleep(1)
        now = mismatches(ctx, "tt\\_%", partitions=True)
        bad = {t: why for t, why in bad.items() if now.get(t) == why}
    for table, why in sorted(bad.items())[:5]:
        ctx.fail("pstress table's ENCRYPTION option disagrees with its tablespace for 3 s", table=table, state=why)


# --- data at rest -------------------------------------------------------------
MARKER = b"FXPLAINMARK7Q"     # written by a [rows] INSERT in queries.sql
FILES_SQL = (
    "SELECT t.table_name, s.name, s.encryption, s.state, d.path "
    "FROM information_schema.tables t "
    "JOIN information_schema.innodb_tables it ON it.name = CONCAT(t.table_schema, '/', t.table_name) "
    "JOIN information_schema.innodb_tablespaces s ON s.space = it.space "
    "JOIN information_schema.innodb_datafiles d ON d.space = s.space "
    "WHERE t.table_schema = DATABASE() AND t.table_name LIKE 'fx_enc%'")
PAGE_TYPES = {0: "ALLOCATED", 2: "UNDO_LOG", 3: "INODE", 5: "SYS", 8: "FSP_HDR", 10: "BLOB",
              15: "ENCRYPTED", 16: "COMPRESSED_AND_ENCRYPTED", 14: "COMPRESSED",
              17855: "INDEX", 20: "SDI"}


def plaintext_pages(path, marker=MARKER, page_size=16384):
    """[(page number, page type name)] of the pages of a tablespace file that
    hold `marker` in plain text."""
    hits = []
    with open(path, "rb") as f:
        n = 0
        while True:
            page = f.read(page_size)
            if not page:
                break
            if marker in page:
                kind = int.from_bytes(page[24:26], "big") if len(page) >= 26 else -1
                hits.append((n, PAGE_TYPES.get(kind, str(kind))))
            n += 1
    return hits


def leaks(ctx, datadir, page_size):
    """{tablespace: (tables, path, pages)} for encrypted tablespaces whose file shows the marker."""
    out = {}
    for table, space, encrypted, state, path in ctx.query(FILES_SQL):
        if encrypted != "Y" or state != "normal":
            continue
        full = path if os.path.isabs(path) else os.path.normpath(os.path.join(datadir, path))
        try:
            pages = plaintext_pages(full, MARKER, page_size)
        except OSError:
            continue        # dropped or rebuilt meanwhile
        if pages:
            tables, _, _ = out.get(space, ([], full, None))
            out[space] = (tables + [table], full, pages)
    return out


# ALTER TABLESPACE statements running now (any session but this one)
ALTER_TS_RUNNING_SQL = (
    "SELECT COUNT(*) FROM performance_schema.processlist "
    "WHERE command = 'Query' AND id <> CONNECTION_ID() "
    "AND info REGEXP '^[[:space:]]*ALTER[[:space:]]+TABLESPACE'")
ALTER_TS_COUNT_SQL = "SHOW GLOBAL STATUS LIKE 'Com_alter_tablespace'"


def tablespace_alters(ctx):
    """(ALTER TABLESPACE statements running now, ALTER TABLESPACE statements
    started since the server started)."""
    running = int(ctx.value(ALTER_TS_RUNNING_SQL) or 0)
    rows = ctx.query(ALTER_TS_COUNT_SQL)
    return running, int(rows[0][1]) if rows else 0


@check(every=15)
def encrypted_files_hide_rows(ctx):
    datadir = ctx.value("SELECT @@datadir")
    page_size = int(ctx.value("SELECT @@innodb_page_size") or 16384)
    running0, started0 = tablespace_alters(ctx)
    found = leaks(ctx, datadir, page_size)
    if not found:
        return
    if running0:
        ctx.no_verdict("ALTER TABLESPACE running (pages go out in plain text while decrypting)")
    time.sleep(3)
    again = leaks(ctx, datadir, page_size)
    running1, started1 = tablespace_alters(ctx)
    if running1 or started1 != started0:
        ctx.no_verdict("ALTER TABLESPACE ran during the check (pages go out in plain text while decrypting)")
    for space, (tables, path, pages) in sorted(found.items()):
        if space not in again:
            ctx.no_verdict("plain text gone 3 s later (re-encryption in progress)")
        _, _, pages2 = again[space]
        ctx.fail("an encrypted tablespace's file holds a row's text in plain text",
                 table=tables[0], tablespace=space, tables=",".join(sorted(set(tables))), file=path,
                 pages=" ".join(f"{p}:{k}" for p, k in pages2[:10]), page_count=len(pages2))


LOG_VARS_SQL = ("SELECT @@innodb_redo_log_encrypt, @@innodb_undo_log_encrypt, "
                "@@binlog_encryption, @@log_bin")
UNDO_FILES_SQL = ("SELECT d.path FROM information_schema.innodb_tablespaces s "
                  "JOIN information_schema.innodb_datafiles d ON d.space = s.space "
                  "WHERE s.space_type = 'Undo'")


def current_binlog(ctx):
    """(file name, encrypted) of the binlog file being written, or (None, None)."""
    rows = ctx.db.try_run("SHOW BINARY LOG STATUS", ctx.feature.name) or \
        ctx.db.try_run("SHOW MASTER STATUS", ctx.feature.name)
    if not rows:
        return None, None
    name = rows[0][0]
    for r in ctx.query("SHOW BINARY LOGS"):
        if r[0] == name:
            return name, (str(r[2]).lower() == "yes") if len(r) > 2 else None
    return name, None


def files_with(paths, token):
    """The paths whose contents hold `token` in plain text."""
    out = []
    for p in paths:
        try:
            with open(p, "rb") as f:
                if token in f.read():
                    out.append(p)
        except OSError:
            pass
    return out


def note(ctx, label):
    """Count a label for this check; summary.txt prints it next to the verdicts."""
    with ctx.stats._lock:
        ctx.stats.checks[ctx.feature.name][ctx.check_name][label] += 1


def log_leaks(ctx, datadir):
    """One round: write a fresh token and look for it in each log.
    Returns ({kind: [files]} for logs encrypted the whole round that hold the
    token in plain text, [kinds judged], {kind: found?} for logs OFF the whole
    round (the control: the token should show there), table)."""
    t = ctx.rng.choice([t.name for t in ctx.tables()] or ctx.no_verdict("no table"))
    token = f"FXLOGTOK{ctx.rng.randrange(10**12):012d}"
    v1 = ctx.query(LOG_VARS_SQL)[0]
    b1 = current_binlog(ctx)
    ctx.query(f"INSERT INTO {t} (c, n) VALUES ('{token}A', 0)")
    rid = ctx.value("SELECT LAST_INSERT_ID()")
    ctx.query(f"UPDATE {t} SET c = 'fxlogtok-done' WHERE id = {rid}")    # old value -> undo
    v2 = ctx.query(LOG_VARS_SQL)[0]
    b2 = current_binlog(ctx)
    is_on = lambda v: str(v) in ("1", "ON")
    tok = token.encode()
    redo = sorted(glob.glob(os.path.join(datadir, "#innodb_redo", "#ib_redo*")))
    undo = [p if os.path.isabs(p) else os.path.normpath(os.path.join(datadir, p))
            for (p,) in ctx.query(UNDO_FILES_SQL)]
    binlog = [os.path.join(datadir, b1[0])] if b1[0] else []
    # state of each log over the whole round: True on, False off, None changed
    def state(i):
        return is_on(v1[i]) if is_on(v1[i]) == is_on(v2[i]) else None
    states = {"redo": state(0), "undo": state(1)}
    if not is_on(v1[3]) or not b1[0] or b1 != b2:
        states["binlog"] = None                 # off, or the file rotated
    else:
        states["binlog"] = b1[1]                # the file's own Encrypted flag
    files = {"redo": redo, "undo": undo, "binlog": binlog}
    judged, leaks, control = [], {}, {}
    for kind in ("redo", "undo", "binlog"):
        if states[kind] is None:
            continue
        hit = files_with(files[kind], tok)
        if states[kind]:
            judged.append(kind)
            if hit:
                leaks[kind] = hit
        else:
            control[kind] = bool(hit)
    ctx.db.try_run(f"DELETE FROM {t} WHERE id = {rid}", ctx.feature.name)
    return leaks, judged, control, t


@check(every=20)
def encrypted_logs_hide_rows(ctx):
    datadir = ctx.value("SELECT @@datadir")
    leaks, judged, control, table = log_leaks(ctx, datadir)
    for kind in judged:
        note(ctx, f"judged {kind}")
    for kind, seen in control.items():
        note(ctx, f"control {kind} off: token {'seen' if seen else 'not seen'}")
    if not judged:
        ctx.no_verdict("no log encrypted for the whole round")
    if not leaks:
        return
    leaks2, _, _, _ = log_leaks(ctx, datadir)
    for kind in sorted(leaks):
        if kind in leaks2:
            ctx.fail(f"{kind} log encryption is ON but a fresh row's text is in plain text in it",
                     table=table, log=kind, files=" ".join(os.path.basename(p) for p in leaks2[kind][:5]))
    if not any(k in leaks2 for k in leaks):
        ctx.no_verdict("a leak did not repeat with a second token")


@check(every=5)
def indexes_agree_in_snapshot(ctx):
    tables = ctx.tables()
    if not tables:
        ctx.no_verdict("no table")
    t = ctx.rng.choice(tables)
    if "kn" not in t.indexes:
        ctx.no_verdict("no kn index")
    ctx.query("START TRANSACTION WITH CONSISTENT SNAPSHOT")
    try:
        by_pk = ctx.value(f"SELECT COUNT(*) FROM {t.name} FORCE INDEX (PRIMARY)")
        by_kn = ctx.value(f"SELECT COUNT(*) FROM {t.name} FORCE INDEX (kn)")
    finally:
        ctx.db.try_run("COMMIT")
    if by_pk != by_kn:
        ctx.fail("row count differs between the primary key and the secondary index in one snapshot",
                 table=t.name, primary=by_pk, kn=by_kn)


@check(every=10)
def check_table_ok(ctx):
    tables = ctx.tables()
    if not tables:
        ctx.no_verdict("no table")
    t = ctx.rng.choice(tables)
    bad = ctx.check_table(t.name)
    if bad:
        ctx.fail("CHECK TABLE did not return OK", table=t.name, result=" | ".join(bad)[:500])
