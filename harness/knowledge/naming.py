"""Column names across naming styles: ``fc_code``, ``fcCode``, ``FC_CODE`` and ``fccode`` are the
same name.

Warehouses mix conventions: one table says ``fc_code``, a raw copy of the same data says
``fccode``. Two tools make them comparable:

- ``match_key(name)``: lower-case letters and digits only, so separators and case stop
  mattering. Join inference compares names by it.
- ``Vocabulary``: the words of a source, learned from its names that do show their word
  boundaries (separators or camelCase) plus the words the grouping rules know. It splits a
  glued name back into words (``appstatuscode`` -> app, status, code), so the grouping rules,
  which read words, see ``fccode`` as ``fc_code``.

Splitting is a shortest-path search over the name: known words are cheap (common ones
cheaper), unknown stretches expensive by length, so ``prnumber`` becomes pr + number rather
than eight single letters, and a name with no known words is left whole.
"""

import math
import re
from collections import Counter
from collections.abc import Iterable, Sequence

_SEPARATORS = re.compile(r"[^A-Za-z0-9]+")
_CAMEL_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
MIN_GLUED = 4
"""Shorter single words are left alone (``fc``, ``qty``); known words never split (``city``)."""
UNKNOWN_BASE = 8.0
UNKNOWN_PER_CHAR = 2.0
"""Cost of an unknown stretch: high enough that known words win, by length so that a short
unknown prefix (``pr`` + number) beats one long unknown word."""


def match_key(name: str) -> str:
    """``fc_code``, ``fcCode``, ``FC-Code`` and ``fccode`` all give ``fccode``."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def split_words(name: str) -> list[str]:
    """Words a name shows on its own: split on separators and camelCase, lower-cased."""
    return [w.lower() for part in _SEPARATORS.split(name) for w in _CAMEL_WORDS.findall(part)]


def has_boundaries(name: str) -> bool:
    """Whether the name shows where its words are (a separator or a case change)."""
    return len(split_words(name)) > 1


class Vocabulary:
    def __init__(self, counts: Counter[str]) -> None:
        self._counts = counts
        total = sum(counts.values()) or 1
        self._cost = {w: math.log(total / n) for w, n in counts.items() if n > 0}
        self._longest = max((len(w) for w in counts), default=0)

    @classmethod
    def learn(cls, names: Iterable[str], known: Iterable[str] = ()) -> Vocabulary:
        """Words from names that show their boundaries, plus ``known`` words (each counted
        once, so a source's own usage outweighs them)."""
        counts: Counter[str] = Counter()
        for name in names:
            if has_boundaries(name):
                counts.update(w for w in split_words(name) if len(w) > 1 and not w.isdigit())
        protected = {w for w in known if len(w) > 1}
        counts.update(protected)
        return cls(_without_compounds(counts, protected))

    def __contains__(self, word: str) -> bool:
        return word in self._cost

    def segment(self, word: str) -> list[str]:
        """The cheapest split of a lower-case word into known words (unknown stretches
        allowed, at a price). A word with no better split comes back whole."""
        n = len(word)
        best: list[float] = [0.0] + [math.inf] * n
        back: list[int] = [0] * (n + 1)
        for end in range(1, n + 1):
            for start in range(max(0, end - max(self._longest, n)), end):
                piece = word[start:end]
                cost = self._cost.get(piece)
                if cost is None:
                    cost = UNKNOWN_BASE + UNKNOWN_PER_CHAR * len(piece)
                if best[start] + cost < best[end]:
                    best[end], back[end] = best[start] + cost, start
        pieces: list[str] = []
        end = n
        while end > 0:
            pieces.append(word[back[end] : end])
            end = back[end]
        pieces.reverse()
        if not any(p in self._cost for p in pieces):
            return [word]
        return _merge_unknown(pieces, self)

    def words(self, name: str) -> list[str]:
        """The name's words: its own boundaries, and glued parts split by the vocabulary."""
        found: list[str] = []
        for word in split_words(name):
            plural = word.endswith("s") and word[:-1] in self  # "thresholds": one word
            if len(word) < MIN_GLUED or word in self or word.isdigit() or plural:
                found.append(word)
            else:
                found.extend(self.segment(word))
        return found

    def canonical(self, name: str) -> str:
        """The name in snake_case, as the grouping rules read it: ``fccode`` -> ``fc_code``."""
        return "_".join(self.words(name)) or name.lower()


def _merge_unknown(pieces: Sequence[str], vocabulary: Vocabulary) -> list[str]:
    """Adjacent unknown pieces read as one word (``p`` + ``r`` -> ``pr``)."""
    merged: list[str] = []
    for piece in pieces:
        if merged and piece not in vocabulary and merged[-1] not in vocabulary:
            merged[-1] += piece
        else:
            merged.append(piece)
    return merged


COMPOUND_MIN = 7
"""Learned words this long are checked for being two or more known words glued together."""
COMPOUND_PIECE = 3


def _without_compounds(counts: Counter[str], protected: set[str]) -> Counter[str]:
    """Drops learned words that are other known words glued together: a name like
    ``pickup_vehicletype`` teaches "vehicletype", which would stop ``deliveryvehicletype``
    from splitting into delivery, vehicle, type. Longest first, so a compound is judged by
    the words that remain. ``protected`` words (the rules' own: payload, pincode) stay."""
    kept = Counter(counts)
    for word in sorted(counts, key=len, reverse=True):
        if len(word) < COMPOUND_MIN:
            break
        if word in protected:
            continue
        without = Counter(kept)
        del without[word]
        pieces = Vocabulary(without).segment(word)
        # pieces of 3+ letters only: "delivered" is not deliver + ed
        if len(pieces) > 1 and all(p in without and len(p) >= COMPOUND_PIECE for p in pieces):
            del kept[word]
    return kept
