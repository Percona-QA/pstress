"""Blanks of the fulltext feature: words to store, and search strings.

CHECK_WORDS are the words checks.py searches for. They are chosen so that a
plain scan finds exactly what the FULLTEXT parsers index:
  - 3 letters or more and not an InnoDB stopword (default parser);
  - none of their 2-letter pieces is a stopword and they contain no "a" or
    "i" (single-letter stopwords), so the ngram parser keeps every bigram.
"""

from pstress_ext.template import blank

CHECK_WORDS = ["fox", "dog", "owl", "sky", "red", "sun", "cup", "box"]
OTHER_WORDS = ["jumps", "green", "tree", "quick", "brown", "whale", "river", "stone",
               "cloud", "light", "search", "index", "token", "parser", "ranking", "the",
               "and", "of", "zebra", "yellow"]
CJK_WORDS = ["全文", "搜索", "索引", "数据库", "查询"]
ALL_WORDS = CHECK_WORDS + OTHER_WORDS


def _pick_words(rng, room, cjk=False):
    """Words joined by spaces, at most `room` characters (None: 3 to 8 words)."""
    pool = ALL_WORDS + (CJK_WORDS if cjk else [])
    target = rng.randint(3, 8)
    out = []
    while len(out) < target:
        w = rng.choice(pool)
        if room is not None and len(" ".join(out + [w])) > room:
            break
        out.append(w)
    if not out:                 # a very short column: part of a word
        out = [rng.choice(CHECK_WORDS)[:max(1, room or 1)]]
    return " ".join(out)


@blank("words")
def words(b):
    """{words}: words for the line's {column:text} (sized to it), else 3-8
    words; {words:cjk} sometimes adds Chinese words (for the ngram parser)."""
    return "'" + _pick_words(b.rng, b.char_length("text"), cjk=b.arg == "cjk") + "'"


@blank("ft_query")
def ft_query(b):
    """{ft_query:boolean} a boolean-mode search string with operators,
    {ft_query:natural} one to three plain words."""
    rng = b.rng
    if b.arg != "boolean":
        return "'" + " ".join(rng.choice(ALL_WORDS) for _ in range(rng.randint(1, 3))) + "'"
    terms = []
    for _ in range(rng.randint(1, 3)):
        w = rng.choice(ALL_WORDS)
        form = rng.random()
        if form < 0.30:
            terms.append("+" + w)
        elif form < 0.40:
            terms.append("-" + w)
        elif form < 0.55:
            terms.append(w[:rng.randint(2, max(2, len(w) - 1))] + "*")
        elif form < 0.70:
            terms.append('"' + w + " " + rng.choice(ALL_WORDS) + '"')
        elif form < 0.78:
            terms.append(rng.choice([">", "<", "~"]) + w)
        elif form < 0.85:
            terms.append("+(" + w + " " + rng.choice(ALL_WORDS) + ")")
        else:
            terms.append(w)
    return "'" + " ".join(terms) + "'"


@blank("free_suffix", per_line=True)
def free_suffix(b):
    """{free_suffix:PREFIX}: a number 1-3 such that PREFIX<number> is not an
    index of the line's table yet (any number 1-3 if all are taken), so that
    ADD INDEX fx_ft{free_suffix:fx_ft} rarely fails on a name that is in use.
    Drawn once per line: a DROP and an ADD in one line name the same index."""
    taken = set(b.table.indexes) if b.table else set()
    free = [n for n in (1, 2, 3) if f"{b.arg}{n}" not in taken]
    return str(b.rng.choice(free or [1, 2, 3]))
