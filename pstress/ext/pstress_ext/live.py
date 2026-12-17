"""Live feed: pstress-ps asks for each fed line when it runs it
(pstress-ps --grammar-socket), instead of reading a feed file.

Protocol, one text line each way, one connection per pstress thread:
    pstress  -> NEXT <thread>
    runner   -> <line>              (empty: nothing to run now)
    pstress  -> DONE <thread> <errno>:<microseconds> ...   (one pair per step run)

A table gets at most one schema change at a time: while a line that changes
a table's schema (ALTER TABLE, CREATE/DROP INDEX, OPTIMIZE, TRUNCATE,
RENAME) is out and its DONE has not come back, no other such line is handed
out for that table; another line is drawn instead. Without this, slow index
builds on one table queued behind each other and held up pstress's own
statements on it.

Each line is filled when it is asked for, from the latest schema snapshot,
with a random generator seeded by (seed and step, thread, line number): the
same thread asking for its k-th line gets the same choices in every run with
that seed. With schema_per_line (single-threaded runs) the schema is read
again just before each line, so the snapshot a line is filled from depends
only on the statements run before it, not on when the 1-second reader last
ran: a same-seed single-threaded run then hands out the same lines. The DONE line carries each step's exact error code, so the
statistics need no read-back of pstress's logs and no perror matching.
"""

import os
import random
import socketserver
import threading
import time

from .feature import expected_errors_by_name, stats_name
from .feed import PLACEHOLDER_RE, STEP_MARKER, TRY_MARKER, schema_change_tables
from .schema import PSTRESS_PREFIX
from .template import steps

CONNECTION_LOST = {2006, 2013}


class LiveFeed:
    def __init__(self, path, features, schema, stats, seed, schema_per_line=False, stop=None):
        self.path = path
        self.schema_per_line = schema_per_line
        self.stop_event = stop if stop is not None else threading.Event()
        self.schema = schema
        self.stats = stats
        self.seed = seed
        self.pool = [(f, t) for f in features for t in features_queries(f)]
        self.weights = [t.eff for _, t in self.pool]
        self.expected = expected_errors_by_name(features)
        self.counters = {}              # pstress thread -> lines handed out
        self.busy = {}                  # table -> schema-changing lines out (not DONE yet)
        self.lock = threading.Lock()
        self.server = None

    def release(self, tables):
        """A line that changed these tables came back (DONE, or its connection went)."""
        with self.lock:
            for t in tables:
                if self.busy.get(t, 0) > 1:
                    self.busy[t] -= 1
                else:
                    self.busy.pop(t, None)

    def next_line(self, thread):
        """(line text, feature, template, step kinds, tables it changes) or
        (None, ...) if nothing fits."""
        with self.lock:
            k = self.counters.get(thread, 0)
            self.counters[thread] = k + 1
            if self.schema_per_line:
                # the schema as the statements before this line left it
                self.schema.read_now(self.stop_event, self.stats)
        began = time.monotonic()
        for attempt in range(10):     # a line no table fits: draw another
            rng = random.Random(f"{self.seed}-live-{thread}-{k}-{attempt}")
            feature, template = rng.choices(self.pool, self.weights)[0]
            sql = template.fill(rng, self.schema.tables(feature.table_prefix), feature.isolated,
                                self.schema.tables(PSTRESS_PREFIX) if feature.pstress_tables else ())
            name = stats_name(feature, template)
            if sql is None or PLACEHOLDER_RE.search(sql) or "\n" in sql:
                if sql is not None and PLACEHOLDER_RE.search(sql):
                    self.stats.dropped_placeholder(f"{feature.name}:{template.where.rsplit(':', 1)[1]}")
                self.stats.skipped(name)
                continue
            changes = schema_change_tables(sql)
            with self.lock:
                if any(self.busy.get(t) for t in changes):
                    clash = True        # that table already has a schema change running
                else:
                    clash = False
                    for t in changes:
                        self.busy[t] = self.busy.get(t, 0) + 1
            if clash:
                self.stats.skipped(name)
                continue
            line_no = template.where.rsplit(":", 1)[1]
            parts = steps(sql) if template.multi else [(sql, False)]
            text = ""
            for i, (step, may_fail) in enumerate(parts, 1):
                tag = (f"{feature.name}:{line_no}:{i}/{len(parts)}{':try' if may_fail else ''}"
                       if len(parts) > 1 else f"{feature.name}:{line_no}")
                text += f"{step} /* fx:{tag} */"
                if i < len(parts):
                    text += TRY_MARKER if may_fail else STEP_MARKER
            self.stats.timed("live: fill a line", time.monotonic() - began)
            return text, feature, template, [m for _, m in parts], changes
        self.stats.timed("live: fill a line", time.monotonic() - began)
        return None, None, None, None, set()

    def done(self, feature, template, kinds, results):
        """Count one line's outcome: results = [(errno, microseconds)] per step run."""
        name = stats_name(feature, template)
        ok = True
        for i, (code, _us) in enumerate(results):
            may_fail = kinds[i] if i < len(kinds) else False
            if code == 0:
                self.stats.ok(name)
            elif code in CONNECTION_LOST:
                self.stats.lost(name)
            elif code in self.expected.get(name, ()):
                self.stats.expected(name, code)
            else:
                self.stats.unexpected(name, code, template.text, f"error {code} (from pstress-ps)")
            if code and not may_fail:
                ok = False
        # a line whose steps did not all run (an earlier step failed) is not ok either
        if len(results) < len(kinds) and ok:
            ok = False
        self.stats.line(name, template.where, ok)

    def start(self):
        feed = self
        if os.path.exists(self.path):
            os.unlink(self.path)

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                last, held = None, set()    # the line out on this connection; tables it changes
                try:
                    for raw in self.rfile:
                        words = raw.decode(errors="replace").split()
                        if not words:
                            continue
                        if words[0] == "NEXT" and len(words) >= 2:
                            feed.release(held)      # a line without DONE (not run): free its tables
                            text, feature, template, kinds, held = feed.next_line(words[1])
                            last = (feature, template, kinds) if text else None
                            try:
                                self.wfile.write(((text or "") + "\n").encode())
                                self.wfile.flush()
                            except OSError:
                                return
                        elif words[0] == "DONE" and last:
                            results = []
                            for w in words[2:]:
                                code, _, us = w.partition(":")
                                results.append((int(code or 0), int(us or 0)))
                            feed.done(*last, results)
                            feed.release(held)
                            last, held = None, set()
                finally:
                    feed.release(held)      # the connection went (pstress or the server died)

        class Server(socketserver.ThreadingUnixStreamServer):
            daemon_threads = True

        self.server = Server(self.path, Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
        if os.path.exists(self.path):
            os.unlink(self.path)


def features_queries(feature):
    return [t for t in feature.queries if t.eff > 0]
