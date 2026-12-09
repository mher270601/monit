import re

_STOP = {"the", "and", "for", "with", "that", "this", "from", "after", "over", "into", "says", "said", "new", "has", "have", "will", "are", "was", "its"}


def tokens(title: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", title.lower()) if len(w) > 2 and w not in _STOP}


def similarity(a: str, b: str) -> float:
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)
