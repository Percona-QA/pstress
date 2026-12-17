"""The server a trial runs on, as the runner sees it at the start of the trial.

pstress-run reuses one datadir across the trials of a run, and the server can
start with different options each trial (MYEXTRA, ADD_RANDOM_OPTIONS, a
feature's mysqld: lines). pstress copes by looking at the server again every
trial and adapting; the runner does the same:

  health()     a server that refuses writes (read-only, forced recovery) makes
               every feature line fail: the runner steps aside for the trial
  snapshot()   every global variable, saved to features/server.txt
  changed()    what differs from the previous trial (logged)

and keeps one small table in the datadir, like pstress keeps step_N.dll next
to it, so a feature can tell when a setting its stored data depends on
(depends_on: in feature.yaml) changed since that data was written.
"""

from .db import StatementError

STATE_TABLE = "pstress_ext_state"
SERVER_SCOPE = "server"

# a server in one of these states rejects writes: feature lines would all fail
HEALTH = [
    ("innodb_read_only", lambda v: v in ("1", "ON"), "InnoDB is read-only (--innodb-read-only)"),
    ("innodb_force_recovery", lambda v: v not in ("0", ""), "InnoDB is in forced recovery (--innodb-force-recovery)"),
    ("read_only", lambda v: v in ("1", "ON"), "the server is read-only (--read-only)"),
    ("super_read_only", lambda v: v in ("1", "ON"), "the server is super-read-only"),
    ("offline_mode", lambda v: v in ("1", "ON"), "the server is in offline mode"),
]

# values that differ every start for reasons that are not settings
NOISE = {"gtid_executed", "gtid_purged", "port", "report_port", "mysqlx_port", "admin_port", "pid_file",
         "socket", "mysqlx_socket", "hostname", "server_uuid", "timestamp", "general_log_file",
         "slow_query_log_file", "log_error", "relay_log", "relay_log_index", "relay_log_basename",
         "log_bin_basename", "log_bin_index", "datadir", "tmpdir", "innodb_data_home_dir",
         "secure_file_priv", "keyring_file_data", "plugin_dir", "basedir", "character_sets_dir",
         "lc_messages_dir", "replica_load_tmpdir", "innodb_redo_log_archive_dirs"}


def health(db):
    """Reasons the server would reject every feature statement ([] if fine)."""
    out = []
    for name, bad, why in HEALTH:
        try:
            rows = db.run(f"SELECT @@GLOBAL.{name}", "server")
        except StatementError:
            continue                        # this server has no such variable
        if rows and bad(str(rows[0][0]).upper()):
            out.append(f"{why} ({name}={rows[0][0]})")
    return out


def snapshot(db):
    """{variable: value} of every global variable."""
    return {name.lower(): "" if value is None else str(value)
            for name, value in db.run("SHOW GLOBAL VARIABLES", "server")}


def write_snapshot(path, snap):
    with open(path, "w") as f:
        for name in sorted(snap):
            f.write(f"{name}={snap[name]}\n")


def load_state(db):
    """{(scope, name): value} from the datadir; {} the first time (or unreadable)."""
    try:
        db.run(f"CREATE TABLE IF NOT EXISTS {STATE_TABLE} (scope VARCHAR(64) NOT NULL, "
               f"name VARCHAR(128) NOT NULL, value TEXT, PRIMARY KEY (scope, name))", "server")
        return {(s, n): v for s, n, v in db.run(f"SELECT scope, name, value FROM {STATE_TABLE}", "server")}
    except StatementError:
        return {}


def save_state(db, scope, values):
    """Replace one scope's values in the datadir table."""
    db.run(f"DELETE FROM {STATE_TABLE} WHERE scope = %s" % quote(scope), "server")
    items = sorted(values.items())
    for i in range(0, len(items), 200):
        chunk = items[i:i + 200]
        db.run(f"INSERT INTO {STATE_TABLE} (scope, name, value) VALUES "
               + ", ".join(f"({quote(scope)}, {quote(n)}, {quote(v)})" for n, v in chunk), "server")


def quote(s):
    return "'" + str(s).replace("\\", "\\\\").replace("'", "''") + "'"


def changed(before, after):
    """[(variable, old, new)] that differ, leaving out NOISE and paths."""
    out = []
    for name in sorted(set(before) & set(after)):
        old, new = before[name], after[name]
        if old == new or name in NOISE or "/" in old or "/" in new:
            continue
        out.append((name, old, new))
    return out
