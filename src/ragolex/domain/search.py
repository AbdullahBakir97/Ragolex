"""How hybrid search ranks, and which words of a query are exact terms such as ids.

Hybrid search merges ranked lists by reciprocal rank fusion: each list
gives a chunk ``weight / (60 + rank)``. The lists are the chunks closest in
meaning (vector), the chunks sharing the query's words (text), and, when
its weight is above 0, the chunks holding the query's exact terms (exact):
ids such as ``U544``, ``O-128`` or ``L-10``, matched as whole phrases.

The exact list exists because full-text search splits a hyphenated id
into its parts: ``O-128`` becomes the words ``o`` and ``-128``, and a
query matching any of its words then finds every chunk with a lone "o" or
with "C-128". Matched as a phrase, ``O-128`` finds only "O-128".
"""

import re
from dataclasses import dataclass

# A term with letters and digits, optionally joined by hyphens: U544, O-128, v2-rc1.
_EXACT_TERM = re.compile(r"(?<![\w-])(?=[\w-]*[A-Za-z])(?=[\w-]*\d)[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*(?![\w-])")
MAX_EXACT_TERMS = 10


@dataclass(frozen=True)
class HybridSettings:
    """The full-text configuration and the weight of each list in hybrid search.

    The defaults rank as before: vector and text lists weigh the same, and
    the exact list is off.
    """

    text_config: str = "english"
    vector_weight: float = 1.0
    text_weight: float = 1.0
    exact_weight: float = 0.0


def exact_terms(query: str) -> list[str]:
    """The query's terms that mix letters and digits, such as ids; at most 10, in order."""
    found: list[str] = []
    for match in _EXACT_TERM.finditer(query):
        if match.group() not in found:
            found.append(match.group())
    return found[:MAX_EXACT_TERMS]
