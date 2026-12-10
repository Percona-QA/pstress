"""mysqld startup options that features ask for (`mysqld:` in feature.yaml).

    mysqld:
      - --innodb-ft-min-token-size=2          # fixed, every trial
      - --ngram-token-size={choice:1|2|3}     # one value per trial
      - --innodb-ft-cache-size={int:1600000-80000000}

pstress-run.py calls choose() before each trial's mysqld start and adds the
result to that trial's MYEXTRA. Rules:
  - the run config wins: an option already in MYEXTRA is left out (and said so)
  - one option may come from one feature only; two features naming the same
    option stop the run before trial 1
  - options the server does not know, and options that only work on a fresh
    datadir (trials reuse the datadir), stop the run before trial 1
  - values are drawn from SEED and the trial number, so a re-run repeats them
The values a trial used go to <trial>/features/mysqld.txt (history.py and
repro files read them from there).
"""

import random
import re

import yaml

OPTION = re.compile(r"^--([A-Za-z0-9][A-Za-z0-9_-]*)(?:=(.*))?$")
CHOICE = re.compile(r"\{choice:([^}]*)\}")
INT = re.compile(r"\{int:(-?\d+)-(-?\d+)\}")
# trials reuse the datadir: these would break the next trial, or the harness's own setup
FORBIDDEN = {
    "innodb-page-size", "lower-case-table-names", "innodb-data-file-path", "innodb-data-home-dir",
    "datadir", "basedir", "socket", "port", "pid-file", "log-error", "tmpdir", "initialize",
    "initialize-insecure", "innodb-undo-directory", "innodb-log-group-home-dir", "defaults-file",
    "no-defaults", "user",
}


def norm(name):
    return name.strip().lower().replace("_", "-")


def load(features_dir, names):
    """[(feature, line)] for every `mysqld:` line of the enabled features."""
    out = []
    for name in names:
        with open(f"{features_dir}/{name}/feature.yaml") as f:
            cfg = yaml.safe_load(f) or {}
        for line in cfg.get("mysqld") or []:
            out.append((name, str(line).strip()))
    return out


def parse(line):
    """(normalized option name, value template) or raise ValueError."""
    m = OPTION.match(line)
    if not m:
        raise ValueError(f"not a mysqld option: {line!r} (write --name=value)")
    return norm(m.group(1)), m.group(2)


def problems(entries, known=None):
    """Messages that must stop the run: bad syntax, unknown or forbidden
    options, one option from two features. `known`: the server's option names
    (normalized), or None to skip that check."""
    out, owner = [], {}
    for feature, line in entries:
        try:
            name, value = parse(line)
        except ValueError as e:
            out.append(f"{feature}: {e}")
            continue
        if name in FORBIDDEN:
            out.append(f"{feature}: {line} only works on a fresh datadir or belongs to the harness; "
                       f"set it in the run config instead")
        elif known is not None and name not in known and not name.startswith("loose-"):
            out.append(f"{feature}: the server does not know {line.split('=')[0]}")
        if name in owner and owner[name] != feature:
            out.append(f"--{name} is asked for by both {owner[name]} and {feature}; "
                       f"set it once in the run config (MYEXTRA) instead")
        owner.setdefault(name, feature)
        if value is not None:
            for m in INT.finditer(value):
                if int(m.group(1)) > int(m.group(2)):
                    out.append(f"{feature}: {line}: {{int:A-B}} needs A <= B")
            for m in CHOICE.finditer(value):
                if not [c for c in m.group(1).split("|") if c != ""]:
                    out.append(f"{feature}: {line}: empty {{choice:}}")
    return out


def names_in(myextra):
    """Normalized option names already set in a MYEXTRA string."""
    return {norm(m.group(1)) for m in re.finditer(r"(?:^|\s)--(?:loose-)?([A-Za-z0-9][A-Za-z0-9_-]*)", myextra or "")}


def fill(value, rng):
    value = CHOICE.sub(lambda m: rng.choice([c for c in m.group(1).split("|") if c != ""]), value)
    return INT.sub(lambda m: str(rng.randint(int(m.group(1)), int(m.group(2)))), value)


def choose(entries, seed, step, myextra=""):
    """(options for this trial, notes for the log). Assumes problems() is empty."""
    rng = random.Random(f"{seed}-{step}-mysqld")
    taken = names_in(myextra)
    opts, notes = [], []
    for feature, line in entries:
        name, value = parse(line)
        if name in taken:
            notes.append(f"{feature}: --{name} left out, the run config (MYEXTRA) sets it")
            continue
        opts.append(f"--{name}" + ("" if value is None else "=" + fill(value, rng)))
    return opts, notes


def known_options(help_text):
    """Option names from `mysqld --no-defaults --verbose --help`."""
    return {norm(m.group(1)) for m in re.finditer(r"^\s{2}--([a-z0-9][a-z0-9_-]*)", help_text, re.M)}


def read_trial(trial_dir):
    """The options a trial ran with (features/mysqld.txt), or []."""
    try:
        with open(f"{trial_dir}/features/mysqld.txt") as f:
            return [l.strip() for l in f if l.strip().startswith("--")]
    except OSError:
        return []
