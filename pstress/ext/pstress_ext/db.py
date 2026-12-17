"""One database connection for one runner thread.

Every statement goes through Db.run(), which
  - writes the statement to this thread's log (so a crash can be replayed),
  - sorts any error into "expected" (listed in feature.yaml) or "unexpected",
  - reconnects after the server went away (it is killed at the end of
    every trial, and may crash in the middle of one).
"""

import time

import pymysql
import pymysql.connections

# pymysql does not know the VECTOR column type (242) and decodes its bytes as
# ASCII text, which fails and leaves the connection out of step. Treated as a
# text type with the binary character set, it comes back as bytes.
MYSQL_TYPE_VECTOR = 242
pymysql.connections.TEXT_TYPES.add(MYSQL_TYPE_VECTOR)

# Errors that mean "the connection is gone", not "the statement is wrong".
CONNECTION_LOST = {2006, 2013, 2003, 2002, 2055, 0}


class StatementError(Exception):
    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class Db:
    def __init__(self, socket, database, log_file, stats, expected_errors,
                 session_sql=(), user="root"):
        self.socket = socket
        self.database = database
        self.user = user
        self.log = log_file
        self.stats = stats
        # feature name -> set of error codes that are normal for it
        self.expected_errors = {f: set(c) for f, c in expected_errors.items()}
        self.session_sql = list(session_sql)
        self.conn = None
        self._last_stamp = 0

    # -- connection -------------------------------------------------------
    def connect(self, stop_event, wait_seconds=30):
        """Connect, retrying while the server is (re)starting. Returns False
        if stop_event is set or the server never answers."""
        deadline = time.time() + wait_seconds
        while not stop_event.is_set() and time.time() < deadline:
            try:
                self.conn = pymysql.connect(
                    unix_socket=self.socket, user=self.user,
                    database=self.database, autocommit=True,
                    connect_timeout=5, charset="utf8mb4")
                for sql in self.session_sql:
                    self.run(sql)
                return True
            except (pymysql.err.OperationalError, StatementError):
                self.close()
                time.sleep(0.5)
        return False

    def close(self):
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = None

    # -- statements -------------------------------------------------------
    def run(self, sql, feature="-"):
        """Run one statement. Returns the rows (a list of tuples, empty for
        statements without a result) or raises StatementError."""
        if self.conn is None:
            raise StatementError(2006, "not connected")
        now = int(time.time())
        if now != self._last_stamp:     # a time comment once a second, to line logs up
            self._last_stamp = now
            self.log.write(time.strftime("# time %H:%M:%S\n", time.localtime(now)))
        # microseconds since the epoch, so the history replay (ext/history.py)
        # can put this statement in order with pstress's own (its thread logs
        # give each query's start the same way)
        self.log.write(f"{sql}; -- t={time.time_ns() // 1000}\n")
        try:
            with self.conn.cursor() as cur:
                cur.execute(sql)
                rows = list(cur.fetchall())
            self.stats.ok(feature)
            return rows
        except (pymysql.err.MySQLError) as e:
            code = e.args[0] if e.args and isinstance(e.args[0], int) else 0
            message = str(e.args[1]) if len(e.args) > 1 else str(e)
            self.log.write(f"# ERROR {code}: {message[:200]}\n")
            if code in CONNECTION_LOST:
                self.stats.lost(feature)
                self.close()
            elif code in self.expected_errors.get(feature, ()):
                self.stats.expected(feature, code)
            else:
                self.stats.unexpected(feature, code, sql, message)
            raise StatementError(code, message)
        except Exception as e:
            # not a server error: a client-side failure (decoding a result,
            # a broken packet). It must never kill the runner thread: count it,
            # drop the connection (its state is unknown) and go on.
            message = f"{type(e).__name__}: {e}"
            self.log.write(f"# RUNNER ERROR {message[:200]}\n")
            self.stats.unexpected(feature, f"runner {type(e).__name__}", sql, message)
            self.close()
            raise StatementError(-1, message)

    def try_run(self, sql, feature="-"):
        """Like run(), but returns None instead of raising."""
        try:
            return self.run(sql, feature)
        except StatementError:
            return None

    def value(self, sql, feature="-"):
        """First column of the first row, or None."""
        rows = self.try_run(sql, feature)
        return rows[0][0] if rows else None
