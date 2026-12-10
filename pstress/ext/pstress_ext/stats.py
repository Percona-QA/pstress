"""Counters shared by all runner threads, written to summary.txt at the end."""

import threading
from collections import defaultdict


class Stats:
    def __init__(self):
        self._lock = threading.Lock()
        self.ok_n = defaultdict(int)
        self.lost_n = defaultdict(int)
        self.skipped_n = defaultdict(int)
        self.expected_n = defaultdict(lambda: defaultdict(int))
        # feature -> code -> [count, first statement, first message]
        self.unexpected_n = defaultdict(dict)
        # feature -> code -> bug name (feature.yaml known_bugs), and their counts
        self.known_bugs = {}
        self.known_n = defaultdict(lambda: defaultdict(int))
        # feature -> check -> {"runs", "verdicts", "fails"} and no-verdict reasons
        self.checks = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
        # feature -> "file:line" -> [runs, ok]
        self.lines = defaultdict(lambda: defaultdict(lambda: [0, 0]))
        # feature -> [trim statements, rows deleted]
        self.trims = defaultdict(lambda: [0, 0])
        # what the runner itself costs: name -> [count, total seconds, max seconds]
        self.cost = defaultdict(lambda: [0, 0.0, 0.0])
        # feed: files written, statements written, and each file's size
        self.feed_files = 0
        self.feed_written = 0
        self.feed_sizes = []
        # filled lines not fed because a value held T<digit> (pstress's placeholder)
        self.placeholder_dropped = defaultdict(int)     # "feature:line" -> count

    def dropped_placeholder(self, where):
        with self._lock:
            self.placeholder_dropped[where] += 1

    def timed(self, name, seconds):
        """Count one run of something the runner does (a schema read, a check)."""
        with self._lock:
            c = self.cost[name]
            c[0] += 1
            c[1] += seconds
            c[2] = max(c[2], seconds)

    def fed(self, lines):
        """One feed file of `lines` statements was written."""
        with self._lock:
            self.feed_files += 1
            self.feed_written += lines
            self.feed_sizes.append(lines)

    def cost_report(self, cpu_seconds, wall_seconds, fed_read_back=None):
        """The '== runner cost' section of summary.txt."""
        with self._lock:
            out = ["== runner cost",
                   f"cpu: {cpu_seconds:.1f} s over {wall_seconds:.0f} s "
                   f"({100.0 * cpu_seconds / max(1.0, wall_seconds):.1f}% of one core)"]
            for name, (n, total, mx) in sorted(self.cost.items()):
                out.append(f"  {name}: {n} runs, {total:.1f} s in all, "
                           f"{1000.0 * total / max(1, n):.0f} ms average, {1000.0 * mx:.0f} ms slowest")
            if self.feed_files:
                sizes = self.feed_sizes
                line = (f"  feed: {self.feed_files} files, {self.feed_written} statements written "
                        f"(file size {min(sizes)}-{max(sizes)}, average {sum(sizes) / len(sizes):.0f})")
                if fed_read_back is not None:
                    line += (f"; pstress ran {fed_read_back} fed lines = "
                             f"{100.0 * fed_read_back / max(1, self.feed_written):.0f}% of those written")
                out.append(line)
            if self.placeholder_dropped:
                top = sorted(self.placeholder_dropped.items(), key=lambda kv: -kv[1])[:5]
                out.append(f"  fed lines dropped, a value held T<digit> (pstress's table placeholder): "
                           f"{sum(self.placeholder_dropped.values())} ("
                           + ", ".join(f"{w} x{n}" for w, n in top) + ")")
            return "\n".join(out) + "\n"

    def ok(self, feature):
        with self._lock:
            self.ok_n[feature] += 1

    def lost(self, feature):
        with self._lock:
            self.lost_n[feature] += 1

    def skipped(self, feature):
        with self._lock:
            self.skipped_n[feature] += 1

    def expected(self, feature, code):
        with self._lock:
            self.expected_n[feature][code] += 1

    def unexpected(self, feature, code, sql, message):
        with self._lock:
            if code in self.known_bugs.get(feature, ()):
                self.known_n[feature][code] += 1
                return
            entry = self.unexpected_n[feature].get(code)
            if entry is None:
                self.unexpected_n[feature][code] = [1, sql[:300], message[:200]]
            else:
                entry[0] += 1

    def line(self, feature, where, ok):
        with self._lock:
            entry = self.lines[feature][where]
            entry[0] += 1
            entry[1] += 1 if ok else 0

    def trim(self, feature, deleted):
        with self._lock:
            self.trims[feature][0] += 1
            self.trims[feature][1] += deleted

    def check(self, feature, check, outcome):
        """outcome: 'verdict', 'fail', or a no-verdict reason."""
        with self._lock:
            self.checks[feature][check]["runs"] += 1
            if outcome == "verdict":
                self.checks[feature][check]["verdicts"] += 1
            elif outcome == "fail":
                self.checks[feature][check]["verdicts"] += 1
                self.checks[feature][check]["fails"] += 1
            else:
                self.checks[feature][check]["no verdict: " + outcome] += 1

    def repro(self, feature, check, reproduced):
        """One repro file written for a failure of this check: reproduced is
        True, False (not from a snapshot) or None (could not be verified)."""
        with self._lock:
            c = self.checks[feature][check]
            c["repro written"] += 1
            if reproduced:
                c["repro reproduces"] += 1

    def repros_written(self, feature, check):
        with self._lock:
            return self.checks[feature][check]["repro written"]

    def report(self, features):
        with self._lock:
            out = []
            for f in features:
                ok = self.ok_n[f]
                exp = sum(self.expected_n[f].values())
                unexp = sum(e[0] for e in self.unexpected_n[f].values())
                known = sum(self.known_n[f].values())
                total = ok + exp + unexp + known
                pct = (100.0 * ok / total) if total else 0.0
                out.append(f"== feature {f}")
                out.append(f"statements: {total} ({ok} ok = {pct:.1f}%), "
                           f"{exp} expected errors, {unexp} unexpected errors, "
                           + (f"{known} known-bug errors, " if known else "") +
                           f"{self.lost_n[f]} lost connection, "
                           f"{self.skipped_n[f]} skipped (no matching table, or a second schema change to one table in a feed file)")
                if self.trims[f][0]:
                    out.append(f"  max_rows: {self.trims[f][1]} rows trimmed in {self.trims[f][0]} deletes")
                for code, n in sorted(self.expected_n[f].items(), key=lambda x: -x[1]):
                    out.append(f"  expected   {code}: {n}")
                for code, n in sorted(self.known_n[f].items(), key=lambda x: -x[1]):
                    out.append(f"  KNOWN BUG  {code}: {n}  {self.known_bugs[f][code]}")
                for code, (n, sql, msg) in sorted(self.unexpected_n[f].items(), key=lambda x: -x[1][0]):
                    out.append(f"  UNEXPECTED {code}: {n}  e.g. {msg}")
                    out.append(f"             in: {sql}")
                if self.lines[f]:
                    out.append("  per line of queries.sql (runs, ok%):")
                    for where, (runs, ok_n) in sorted(self.lines[f].items(),
                                                      key=lambda x: int(x[0].rsplit(":", 1)[1])):
                        out.append(f"    line {where.rsplit(':', 1)[1]:>3}: {runs:>7} runs, "
                                   f"{100.0 * ok_n / runs:5.1f}% ok")
                for check, c in self.checks[f].items():
                    extra = ", ".join(f"{k} {v}" for k, v in c.items()
                                      if k not in ("runs", "verdicts", "fails"))
                    out.append(f"  check {check}: {c['runs']} runs, {c['verdicts']} verdicts, "
                               f"{c['fails']} FAILED" + (f"; {extra}" if extra else ""))
            return "\n".join(out) + "\n"
