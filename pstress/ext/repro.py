#!/usr/bin/env python3
"""Check a repro file written by a failed check (features/repro/*.sql), on any
server: load it, run its query and its expect, and say whether they differ.

    python3 ext/repro.py <trial>/features/repro/vector_pstress.index_returns_all_rows.1.sql --socket /path/mysqld.sock
    python3 ext/repro.py <trial>              # every repro file of a trial (needs --socket)

    python3 ext/repro.py <file> --socket ... --shrink   # also write <file>.min.sql

--shrink drops rows (delta debugging), then secondary indexes and columns the
query does not name, keeping each change only while the failure still shows
(in at least 1 of 3 loads), within --budget seconds. Run it on a scratch server.

The file is plain SQL as well: mysql -uroot < file.sql prints both results.
"""
import argparse
import glob
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pstress_ext import repro  # noqa: E402


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("path", help="a repro .sql file, or a trial directory")
    p.add_argument("--socket", required=True, help="socket of the server to run it on")
    p.add_argument("--runs", type=int, default=3, help="loads per file (default 3)")
    p.add_argument("--shrink", action="store_true", help="also write a smaller <file>.min.sql that still fails")
    p.add_argument("--budget", type=float, default=120, help="seconds of shrinking per file (default 120)")
    a = p.parse_args()
    files = ([a.path] if os.path.isfile(a.path) else
             sorted(f for f in glob.glob(os.path.join(a.path, "features", "repro", "*.sql"))
                    if not f.endswith(".min.sql")))
    if not files:
        sys.exit(f"no repro files in {a.path}")
    bad = 0
    for f in files:
        failed, done, detail = repro.verify(a.socket, open(f).read(), a.runs)
        bad += bool(failed)
        print(f"{os.path.basename(f)}: {repro.verdict(failed, done, detail)}")
        if a.shrink and failed and not f.endswith(".min.sql"):
            shrink(f, a)
    sys.exit(1 if bad else 0)


def shrink(path, a):
    text = open(path).read()
    p = repro.parse_parts(text)
    before = (len(p.rows), len(p.cols), len(text))
    small, tries = repro.shrink(a.socket, p, a.budget, log=lambda m: print("  " + m))
    failed, done, detail = repro.verify(a.socket, repro.render(small), a.runs)
    small.header = [h for h in small.header if not h.startswith("verified on")]
    small.header.insert(3, f"shrunk from {before[0]} rows and {before[1]} columns "
                           f"({tries} loads tried); verified: {repro.verdict(failed, done, detail)}")
    out = path[:-4] + ".min.sql"
    text_small = repro.render(small)
    with open(out, "w") as f:
        f.write(text_small)
    print(f"  -> {os.path.basename(out)}: {len(small.rows)} rows, {len(small.cols)} columns, "
          f"{len(text_small) // 1024 + 1} KB (was {before[2] // 1024 + 1} KB); "
          f"{repro.verdict(failed, done, detail)}")


if __name__ == "__main__":
    main()
