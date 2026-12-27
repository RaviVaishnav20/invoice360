"""One traveller, however a ticket spells the name (S-34.28, architecture §11).

`VAISHNAV/RAVIDAS MR`, `Mr Ravi Das Vaishnav` and `Ravidas Vaishnav` are one person, and so are
`Priyadarshini` and `Priyadharshini`. `person_key` leaves out what airlines change: titles,
capitals, spaces, which name comes first, and the usual ways one Indian or Arabic name is written
in English (dh/d, sh/s, ee/i, oo/u, w/v, double letters). It compares by these rules only, never
by "one letter apart": Priyanshi and Priyanshu may be sisters.
"""

import re
from collections import Counter
from collections.abc import Iterable

_TITLES = frozenset({"MR", "MRS", "MS", "MISS", "MSTR", "MASTER", "DR", "PROF", "CHD", "INF"})
_SPELLINGS = (
    (re.compile(r"(?<=[bcdgjkpst])h"), ""),
    (re.compile(r"ee"), "i"),
    (re.compile(r"oo"), "u"),
    (re.compile(r"w"), "v"),
    (re.compile(r"(.)\1+"), r"\1"),
)


def person(name: str) -> str:
    """A passenger name as "First Last": `SHARMA/ASHA MS` → `Asha Sharma`."""
    text = " ".join(name.replace(".", " ").split())
    if "/" in text:
        last, _, first = text.partition("/")
        text = " ".join(f"{first} {last}".split())
    words = [w for w in text.split() if w.upper() not in _TITLES]
    joined = " ".join(words) or text
    return joined.title() if joined.isupper() or joined.islower() else joined


def person_key(name: str) -> str:
    """The same for every spelling of one person's name; not for showing."""
    words = []
    for word in person(name).casefold().split():
        letters = "".join(c for c in word if c.isalnum())
        for pattern, plain in _SPELLINGS:
            letters = pattern.sub(plain, letters)
        words.append(letters)
    joined = "".join(words)
    # "Last First" is "First Last" turned round, wherever the spaces are: take the turn that
    # sorts first.
    return min((joined[i:] + joined[:i] for i in range(len(joined))), default="")


def spellings(names: Iterable[str]) -> dict[str, str]:
    """For each person among `names` (by `person_key`), the spelling to show: the most used one,
    then the one with more words."""
    counts: dict[str, Counter[str]] = {}
    for name in names:
        counts.setdefault(person_key(name), Counter())[person(name)] += 1
    return {
        key: min(found, key=lambda n: (-found[n], -len(n.split()), -len(n), n))
        for key, found in counts.items()
    }
