"""Business-description similarity. Pure python, no network, no sklearn.

similarity(target_key, docs) compares the target summary with every shortlisted candidate summary.
The corpus is exactly: target + shortlisted candidates (7-13 documents).

  token   : lower-case, split on non-alphanumerics, drop stopwords / 1-char tokens / pure numbers,
            drop the tokens of the document's OWN company name and ticker, naive plural strip
  vector  : unigrams only; a term found in ONLY ONE document of the corpus is dropped (brand names,
            city names, product codes - they only inflate the norm);  tf = 1 + ln(count);
            idf = ln((1 + N) / (1 + df)) + 1   (smoothed: a term present in every document keeps weight 1,
            so homogeneous groups such as banks still score high)
  cosine  : dot / (|a| * |b|), 0.0 when either vector is empty
  reason  : up to 3 shared terms, shared bigrams first (rarest first), then shared unigrams by weight product

Calibration on real Yahoo summaries (2026-11-15): direct competitors score 0.30-0.70, same-industry
non-competitors 0.07-0.28 (see spec section C).
"""
from __future__ import annotations

import math
import re
from collections import Counter

STOPWORDS = set("""
a an and are as at be by for from has have in into is it its of on or that the their this to was were which with
also other others such various well including include includes through under over between among within across
company companies corporation inc incorporated ltd limited plc co corp group holdings holding
founded headquartered based formerly known name changed operates operate operating operation operations
engages engaged engage provides provide providing offers offer offering offerings sells sell selling
products product services service solutions solution related segment segments business businesses
united states u s us canada canadian america american north international internationally worldwide global globally
countries regions region markets market customers customer primarily principally approximately directly indirectly
subsidiaries subsidiary together addition additionally further number
january february march april may june july august september october november december
one two three four five six seven eight nine ten first second third new
california texas york washington ontario toronto alberta calgary quebec montreal vancouver british columbia
santa clara san jose francisco seattle chicago boston atlanta dallas houston
""".split())


def _stem(tok: str) -> str:
    if len(tok) > 4 and tok.endswith("ies"):
        return tok[:-3] + "y"
    if len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss"):
        return tok[:-1]          # consistency matters, not linguistic correctness ("gpus" -> "gpu", "status" -> "statu")
    return tok


def tokenize(text: str, own_name: str = "") -> list[str]:
    name_toks = {_stem(t) for t in re.split(r"[^a-z0-9]+", (own_name or "").lower()) if t}
    out = []
    for raw in re.split(r"[^a-z0-9]+", (text or "").lower()):
        if len(raw) < 2 or raw.isdigit() or raw in STOPWORDS:
            continue
        t = _stem(raw)
        if t in STOPWORDS or t in name_toks:
            continue
        out.append(t)
    return out


def similarity(target_key: str, docs: dict[str, tuple[str, str]]) -> dict[str, tuple[float | None, list[str]]]:
    """docs: {key: (summary, 'company name + ticker')}. Returns {key: (cosine or None, reason_terms)} for every
    key except the target. cosine is None when the target or that document has no summary."""
    toks = {k: tokenize(text, name) for k, (text, name) in docs.items()}
    uni = {k: Counter(t) for k, t in toks.items()}
    big = {k: Counter(f"{a} {b}" for a, b in zip(t, t[1:])) for k, t in toks.items()}
    n = len(docs)
    df = Counter()
    for c in uni.values():
        df.update(c.keys())
    dfb = Counter()
    for c in big.values():
        dfb.update(c.keys())
    idf = {t: math.log((1 + n) / (1 + d)) + 1.0 for t, d in df.items()}
    vec = {k: {t: (1.0 + math.log(v)) * idf[t] for t, v in c.items() if df[t] >= 2} for k, c in uni.items()}

    def cos(a: dict, b: dict) -> float:
        dot = sum(w * b.get(t, 0.0) for t, w in a.items())
        na, nb = math.sqrt(sum(w * w for w in a.values())), math.sqrt(sum(w * w for w in b.values()))
        return dot / (na * nb) if na > 0 and nb > 0 else 0.0

    out = {}
    tv = vec[target_key]
    for k in docs:
        if k == target_key:
            continue
        if not toks[target_key] or not toks[k]:
            out[k] = (None, [])
            continue
        # Reason terms are shown to people: a bigram counts only if both descriptions contain it word for word
        # (tokenising drops stopwords and punctuation, so "financial services, healthcare" would otherwise
        # yield "financial healthcare"), and every term is shown as written in the target's text.
        terms: list[str] = []
        shown: list[str] = []
        target_text, other_text = docs[target_key][0], docs[k][0]
        for _, t in sorted(((dfb[t], t) for t in big[target_key].keys() & big[k].keys())):      # rarest bigram first
            if len(terms) < 3 and not any(set(t.split()) & set(o.split()) for o in terms):
                words = surface(t, target_text)
                if words and surface(t, other_text):
                    terms.append(t)
                    shown.append(words)
        for _, t in sorted(((tv[t] * vec[k][t], t) for t in tv.keys() & vec[k].keys()), reverse=True):
            if len(terms) < 3 and not any(t in o.split() for o in terms):
                words = surface(t, target_text)
                if words:
                    terms.append(t)
                    shown.append(words)
        out[k] = (cos(tv, vec[k]), shown)
    return out


def _word_pattern(stem: str) -> str:
    if stem.endswith("y"):
        return re.escape(stem[:-1]) + r"(?:y|ies)"
    return re.escape(stem) + r"(?:s|es)?"


def surface(term: str, text: str) -> str | None:
    """The words of a (stemmed) term as they appear, adjacent, in ``text`` - lower-case - or None."""
    pattern = r"\b" + r"[\s\-]+".join(_word_pattern(w) for w in term.split()) + r"\b"
    match = re.search(pattern, text or "", re.IGNORECASE)
    return match.group(0).lower() if match else None
