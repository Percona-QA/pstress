#!/usr/bin/env python3
"""What share of a trial's work was feature lines, and which
FEATURE_FEED_WEIGHT gives another share. Reads pstress's logs only.

    python3 ext/mix.py <trial_dir> [--feed-weight 300] [--feed-threads 0]

pstress-run.py adds this block to <trial>/features/summary.txt after each
trial. pstress runs every statement, so its thread logs are the one source:

  - always: the "<action>, total=>N, success=> N, skipped=> N" lines each
    pstress thread writes as it exits. Statements run = total - skipped;
    "grammar sql" is pstress taking a feature line, everything else is
    pstress's own work. A thread without them has not finished (still
    running, killed, or crashed): then no share is given, since a partial
    count would be wrong.
  - with pstress's --log-all-queries --log-query-duration: every statement
    with its duration and, on feature lines, the /* fx:<feature>:<line> */
    tag. That adds the share of execution time, the busy sessions, the share
    per feature and the busiest feature lines.
"""

import argparse
import glob
import os
import re
import sys

GRAMMAR = "grammar sql"
STATS = re.compile(r"^(.*), total=>(\d+), success=> \d+, skipped=> (\d+)\s*$")
THREAD_NO = re.compile(r"_thread-(\d+)\.sql$")
# --log-query-duration: "<local time> <us since start>=><us>ms  S|F <statement>"
# (pstress writes "ms" but the number is microseconds)
TIMED = re.compile(r"^\S+T\S+ (\d+)=>(\d+)ms\s+[SF] (.*)$")
TAG = re.compile(r"/\* fx:([A-Za-z0-9_\-]+):(\d+)")


class Thread:
    """What one pstress thread log says."""

    def __init__(self, no):
        self.no = no
        self.counts = {}            # action -> statements run (end-of-run lines)
        self.timed = 0              # statements with a duration
        self.fed_n = self.own_n = 0
        self.fed_us = self.own_us = 0
        self.first = self.last = None
        self.by_feature = {}        # feature -> statements
        self.by_line = {}           # (feature, line) -> statements

    @property
    def finished(self):
        return bool(self.counts)


def read_threads(trial_dir):
    """[Thread] for every *_thread-N.sql in trial_dir, by thread number."""
    out = []
    for path in glob.glob(os.path.join(trial_dir, "*_thread-*.sql")):
        m = THREAD_NO.search(path)
        t = Thread(int(m.group(1)) if m else -1)
        with open(path, errors="replace") as f:
            for line in f:
                m = TIMED.match(line)
                if m:
                    start, us = int(m.group(1)), int(m.group(2))
                    t.timed += 1
                    t.first = start if t.first is None else min(t.first, start)
                    t.last = max(t.last or 0, start + us)
                    tag = TAG.search(m.group(3))
                    if tag:
                        t.fed_n += 1
                        t.fed_us += us
                        feat, ln = tag.group(1), int(tag.group(2))
                        t.by_feature[feat] = t.by_feature.get(feat, 0) + 1
                        t.by_line[(feat, ln)] = t.by_line.get((feat, ln), 0) + 1
                    else:
                        t.own_n += 1
                        t.own_us += us
                    continue
                m = STATS.match(line)
                if m:
                    # a failed fetch can glue a message in front of the action name
                    name = GRAMMAR if m.group(1).endswith(GRAMMAR) else m.group(1)
                    t.counts[name] = t.counts.get(name, 0) + int(m.group(2)) - int(m.group(3))
        out.append(t)
    return sorted(out, key=lambda t: t.no)


def pstress_counts(trial_dir, only=None):
    """{action: statements run} over the pstress threads (or only those whose
    number `only` accepts), or None if no thread wrote its end-of-run counts."""
    counts = {}
    for t in read_threads(trial_dir):
        if only is None or only(t.no):
            for a, n in t.counts.items():
                counts[a] = counts.get(a, 0) + n
    return counts or None


def weight_for(share, feed_weight, fed, own):
    """FEATURE_FEED_WEIGHT that gives about `share` (0..1) feature lines,
    from what this trial measured at feed_weight: pstress's own work is
    worth feed_weight * own / fed weight units."""
    pstress_weight = feed_weight * own / fed
    return pstress_weight * share / (1 - share)


def round2(x):
    """Two significant figures, at least 1: 2099 -> 2100, 6296 -> 6300, 4.6 -> 5."""
    if x < 10:
        return max(1, round(x))
    digits = len(str(int(x)))
    return int(round(x, 2 - digits))


def _pct(a, b):
    return f"{100 * a / b:.1f}%" if b else "-"


def _group_lines(threads, wall_us):
    """One line per thread group: actions, feature share, and time if logged."""
    fed = sum(t.counts.get(GRAMMAR, 0) for t in threads)
    alls = sum(sum(t.counts.values()) for t in threads)
    s = f"{alls:,} pstress actions, {fed:,} feature lines ({_pct(fed, alls)})"
    fus = sum(t.fed_us for t in threads)
    ous = sum(t.own_us for t in threads)
    if fus + ous and wall_us:
        s += f"; time: {_pct(fus, fus + ous)} feature, {(fus + ous) / wall_us:.1f} sessions busy"
    return s


def report(trial_dir, feed_weight, feed_threads=0):
    """(lines for summary.txt, one line for the run log)."""
    out = ["== mix (from pstress's thread logs)"]
    threads = read_threads(trial_dir)
    done = [t for t in threads if t.finished]
    if not done:
        msg = "no mix numbers: pstress did not finish on its own (a crash, or the trial timed out)"
        return out + [msg], msg
    if len(done) < len(threads):
        missing = ", ".join(str(t.no) for t in threads if not t.finished)
        msg = (f"no mix numbers: only {len(done)} of {len(threads)} pstress threads wrote their "
               f"end-of-run counts (missing: thread {missing}); a share from part of the threads would be wrong")
        return out + [msg], msg

    own = sum(n for t in threads for a, n in t.counts.items() if a != GRAMMAR)
    fed = sum(t.counts.get(GRAMMAR, 0) for t in threads)
    total = own + fed
    if total == 0:
        return out + ["no statements"], "no statements"
    pct = 100 * fed / total
    out.append(f"feature lines: {pct:.1f}% of {total:,} pstress actions (pstress's own work: {100 * own / total:.1f}%)")

    timed = sum(t.timed for t in threads)
    fus = sum(t.fed_us for t in threads)
    ous = sum(t.own_us for t in threads)
    firsts = [t.first for t in threads if t.first is not None]
    wall = (max(t.last or 0 for t in threads) - min(firsts)) if firsts else 0
    tpct = None
    if timed and fus + ous and wall:
        tpct = 100 * fus / (fus + ous)
        out.append(f"time: feature lines {tpct:.1f}% of statement time; busy sessions: "
                   f"{fus / wall:.1f} feature, {ous / wall:.1f} pstress's own (of {len(threads)} threads)")
        feats, lines = {}, {}
        for t in threads:
            for k, n in t.by_feature.items():
                feats[k] = feats.get(k, 0) + n
            for k, n in t.by_line.items():
                lines[k] = lines.get(k, 0) + n
        steps = sum(t.fed_n + t.own_n for t in threads)
        if len(feats) > 1:
            out.append("  per feature (statements): " + ", ".join(
                f"{k} {_pct(n, steps)}" for k, n in sorted(feats.items(), key=lambda kv: -kv[1])))
        top = sorted(lines.items(), key=lambda kv: -kv[1])[:3]
        if top:
            out.append("busiest feature lines (statements): " + ", ".join(
                f"{f} line {ln} {_pct(n, steps)}" for (f, ln), n in top))
    else:
        out.append("time share, per feature and busiest lines: add --log-all-queries "
                   "--log-query-duration to pstress (DYNAMIC_QUERY_PARAMETER)")
    tshow = f", {tpct:.0f}% of statement time" if tpct is not None else ""

    if feed_threads > 0:
        # EXPERIMENT (FEATURE_FEED_THREADS): threads 0..N-1 run only feature
        # lines, so the weight table does not apply; show each group instead
        out.append("")
        out.append(f"feature threads 0-{feed_threads - 1}: "
                   + _group_lines([t for t in threads if t.no < feed_threads], wall))
        out.append(f"other threads {feed_threads}+: "
                   + _group_lines([t for t in threads if t.no >= feed_threads], wall))
        return out, (f"{pct:.0f}% of pstress actions were feature lines{tshow} "
                     f"(FEATURE_FEED_THREADS={feed_threads})")
    if not (fed and own):
        why = ("pstress ran no feature lines" if not fed else "pstress did none of its own work")
        out.append(f"({why}, so FEATURE_FEED_WEIGHT has nothing to balance)")
        return out, f"{pct:.0f}% of pstress actions were feature lines{tshow}"
    hints = [(s, round2(weight_for(s, feed_weight, fed, own))) for s in (0.25, 0.5, 0.75)]
    w = f"{feed_weight:g}"
    out += ["", "FEATURE_FEED_WEIGHT   feature lines",
            f"{w:>6} (this run)  {pct:>8.0f}%"]
    out += [f"{h:>6}             {'~' + str(int(s * 100)):>8}%" for s, h in hints]
    log = (f"{pct:.0f}% of pstress actions were feature lines{tshow} (FEATURE_FEED_WEIGHT={w}). "
           + ", ".join(f"For ~{int(s * 100)}% set {h}" if i == 0 else f"~{int(s * 100)}% set {h}"
                       for i, (s, h) in enumerate(hints)) + ".")
    return out, log


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("trial_dir")
    p.add_argument("--feed-weight", type=float, default=300,
                   help="the FEATURE_FEED_WEIGHT the trial ran with (default 300)")
    p.add_argument("--feed-threads", type=int, default=0,
                   help="the FEATURE_FEED_THREADS the trial ran with (default 0)")
    a = p.parse_args()
    lines, _ = report(a.trial_dir, a.feed_weight, a.feed_threads)
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
