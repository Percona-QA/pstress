"""Blanks of the json_mvi feature: JSON documents and search values.

Tags are small numbers (0-30) so that searches hit rows; a few searches use
31-40, which no document holds. Names are short words. The [odd] documents
put $.tags in shapes the index must also handle (or refuse with an error).
"""

import json

from pstress_ext.template import blank

NAMES = ["fox", "dog", "owl", "sky", "red", "sun", "cup", "box", "Fox", "tree", "a", ""]


def _tags(rng, k=None):
    k = rng.randint(1, 6) if k is None else k
    return [rng.randint(0, 30) for _ in range(k)]


def _doc(rng, odd):
    d = {"tags": _tags(rng), "names": rng.sample(NAMES, rng.randint(0, 3)),
         "n": rng.randint(1, 100)}
    if odd:
        shape = rng.random()
        if shape < 0.20:
            d["tags"] = rng.randint(0, 30)                 # a scalar
        elif shape < 0.35:
            d["tags"] = []
        elif shape < 0.50:
            del d["tags"]
        elif shape < 0.60:
            d["tags"] = None                               # JSON null
        elif shape < 0.70:
            d["tags"] = _tags(rng, rng.randint(100, 400))  # long, with duplicates
        elif shape < 0.78:
            d["tags"] = [rng.randint(0, 30), str(rng.randint(0, 30))]   # a string in an UNSIGNED array
        elif shape < 0.86:
            d["tags"] = [rng.randint(0, 30), -rng.randint(1, 5)]        # negative
        elif shape < 0.93:
            d["tags"] = [rng.randint(0, 30), [rng.randint(0, 30)]]      # nested array
        else:
            d["names"] = ["x" * rng.randint(21, 40)]       # longer than CHAR(20)
    return d


def _sql_json(value):
    return "'" + json.dumps(value).replace("\\", "\\\\").replace("'", "''") + "'"


@blank("json_doc")
def json_doc(b):
    """{json_doc}: a document with $.tags (numbers), $.names (words) and $.n;
    {json_doc:odd}: one with $.tags or $.names in an unusual shape."""
    return _sql_json(_doc(b.rng, b.arg == "odd"))


@blank("tag")
def tag(b):
    """{tag}: a number for $.tags, usually present in some rows (0-30),
    sometimes in none (31-40)."""
    return str(b.rng.randint(0, 30) if b.rng.random() < 0.9 else b.rng.randint(31, 40))


@blank("tag_list")
def tag_list(b):
    """{tag_list}: CAST('[a, b]' AS JSON), 1 to 3 numbers, for JSON_CONTAINS / JSON_OVERLAPS."""
    return "CAST(" + _sql_json(_tags(b.rng, b.rng.randint(1, 3))) + " AS JSON)"


@blank("name")
def name(b):
    """{name}: a word for $.names (quoted)."""
    return "'" + b.rng.choice(NAMES) + "'"


@blank("free_mv", per_line=True)
def free_mv(b):
    """{free_mv}: 1-3 such that mv_x<number> is not an index of the line's table yet."""
    taken = set(b.table.indexes) if b.table else set()
    free = [n for n in (1, 2, 3) if f"mv_x{n}" not in taken]
    return str(b.rng.choice(free or [1, 2, 3]))
