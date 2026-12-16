"""Lettres spéciales dans les recherches : « Sundfør », « Sundfor » et « Sundfoer » (écriture des noms scene) se
trouvent l'un l'autre. Les accents simples (é, ö) sont réduits par Unicode ; ø, æ, ß, ł… n'y ont pas d'équivalent."""
import re
import unicodedata

LETTERS = {"ø": "o", "œ": "oe", "æ": "ae", "ß": "ss", "đ": "d", "ð": "d", "þ": "th", "ł": "l", "ı": "i"}
_TABLE = str.maketrans({**LETTERS, **{k.upper(): v for k, v in LETTERS.items() if len(k.upper()) == 1 and k.upper() not in "I"}})
# une lettre écrite à deux dans les noms scene : « Roeyksopp », « Sundfoer », « Tiefschwaerz »
PAIRS = {"oe": "øöœ", "ae": "æäå", "ue": "ü"}


def plain(s: str) -> str:
    """Sans accents ni lettres spéciales, en minuscules : « Sundfør » -> « sundfor »."""
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    return s.translate(_TABLE).casefold()


def _classes() -> dict[str, str]:
    out = {chr(c): chr(c) + chr(c).upper() for c in range(ord("a"), ord("z") + 1)}
    for c in map(chr, [*range(0xC0, 0x250), *range(0x1E00, 0x1F00)]):
        p = plain(c)
        if c.isalpha() and len(p) == 1 and p in out:
            out[p] += c
    return out


_CLASS = _classes()


def globs(word: str) -> list[str]:
    """Motifs GLOB (SQLite) d'un texte qui contient ce mot, quelle que soit l'écriture de ses lettres. `word` n'a que des
    lettres et des chiffres."""
    word = unicodedata.normalize("NFC", word)
    pattern = lambda s: "".join(f"[{_CLASS[c]}]" if c in _CLASS else f"[{c}{c.upper()}]" if len(c.upper()) == 1 and c != c.upper() else c for c in s)
    out = [pattern(plain(word))]
    low, expanded = word.casefold(), word.casefold()
    for pair, specials in PAIRS.items():
        expanded = re.sub(f"[{specials}]", pair, expanded)  # « sundfør » trouve « Sundfoer »
    out.append(pattern(plain(expanded)))
    for pair, specials in PAIRS.items():  # « sundfoer » trouve « Sundfør », mais « blue » ne trouve pas « Blur »
        if pair in low:
            out.append(f"[{specials}{specials.upper()}]".join(pattern(plain(x)) for x in low.split(pair)))
    return [f"*{p}*" for p in dict.fromkeys(out)]


def index_sql(col: str) -> str:
    """Expression SQL du texte indexé d'un nom (déclencheurs de releases_fts) : le nom aux lettres spéciales réduites,
    suivi s'il y a lieu de ses écritures à deux lettres et à une seule. En SQL pur : une version antérieure de
    l'application peut encore écrire dans la base."""
    def swap(expr, pairs):
        for a, b in pairs:
            expr = f"replace({expr}, '{a}', '{b}')"
        return expr
    both = lambda pairs: [(x, b) for a, b in pairs for x in dict.fromkeys((a, a.upper() if len(a.upper()) == 1 else a))]
    simple = swap(col, both((k, v) for k, v in LETTERS.items() if k != "ı"))
    wide = swap(col, both((c, pair) for pair, cs in PAIRS.items() for c in cs))
    narrow = swap(f"lower({simple})", [(pair, pair[0]) for pair in PAIRS])
    return f"{simple} || CASE WHEN {wide}<>{col} THEN ' ' || {wide} ELSE '' END || CASE WHEN {narrow}<>lower({simple}) THEN ' ' || {narrow} ELSE '' END"
