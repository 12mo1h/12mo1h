"""Shared ranking helpers (no network, no model): Arabic-aware tokens, chunking, BM25, rank fusion,
and picking the relevant part of the people memory. Used by notebooks, research and the memory."""
import math
import re

_DIAC = re.compile(r"[\u064B-\u0652\u0670\u0640]")
_MAP = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه"})
_PREFIX = re.compile(r"^(?:وال|بال|فال|كال|لل|ال)(?=\w{3,})")


def norm(t: str) -> str:
    return _DIAC.sub("", t.lower()).translate(_MAP)


def tokens(t: str):
    return {w for w in re.findall(r"\w+", norm(t)) if len(w) > 1}


def token_list(t: str):
    """Tokens with repeats, light Arabic prefix stripping (الكتاب = كتاب) so BM25 matches inflections."""
    out = []
    for w in re.findall(r"\w+", norm(t)):
        if len(w) > 1:
            out.append(_PREFIX.sub("", w))
    return out


def chunk_text(text, target=900, hard=1400, tail=150):
    """Split into ~target-char chunks on paragraph boundaries (small overlap). Nothing is dropped."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text.replace("\r\n", "\n")) if p.strip()]
    pieces = []
    for p in paras:
        while len(p) > hard:
            cut = max(p.rfind(". ", 0, hard), p.rfind("؟ ", 0, hard), p.rfind("\n", 0, hard), p.rfind(" ", 0, hard))
            if cut < hard // 2:
                cut = hard - 1
            pieces.append(p[:cut + 1].strip())
            p = p[cut + 1:].strip()
        if p:
            pieces.append(p)
    chunks, cur = [], ""
    for p in pieces:
        if cur and len(cur) + len(p) + 2 > target:
            chunks.append(cur)
            cur = (cur[-tail:] + "\n" + p) if tail else p
        else:
            cur = (cur + "\n\n" + p) if cur else p
    if cur.strip():
        chunks.append(cur)
    return chunks


def bm25(query, docs, k1=1.5, b=0.75):
    """BM25 score of each doc (string) for the query. Pure python, fine for a few thousand chunks."""
    qt = set(token_list(query))
    toks = [token_list(d) for d in docs]
    n = len(docs)
    if not n or not qt:
        return [0.0] * n
    avg = sum(len(t) for t in toks) / n or 1.0
    df = {w: sum(1 for t in toks if w in t) for w in qt}
    out = []
    for t in toks:
        tf = {}
        for w in t:
            if w in qt:
                tf[w] = tf.get(w, 0) + 1
        s = 0.0
        for w, f in tf.items():
            idf = math.log(1 + (n - df[w] + 0.5) / (df[w] + 0.5))
            s += idf * f * (k1 + 1) / (f + k1 * (1 - b + b * len(t) / avg))
        out.append(s)
    return out


def cosine(a, b):
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(x * x for x in b)) or 1.0
    return sum(x * y for x, y in zip(a, b)) / (na * nb)


def rrf(*score_lists, k=60):
    """Reciprocal-rank fusion: merges several score lists (higher = better) into one score per item.
    Items with score 0 in a list (no signal) don't get credit from that list."""
    n = len(score_lists[0]) if score_lists else 0
    fused = [0.0] * n
    for scores in score_lists:
        order = sorted((i for i in range(n) if scores[i] > 0), key=lambda i: -scores[i])
        for rank, i in enumerate(order):
            fused[i] += 1.0 / (k + rank + 1)
    return fused


def jaccard(a, b):
    a, b = set(token_list(a)), set(token_list(b))
    return len(a & b) / (len(a | b) or 1)


def select_people(text, query, budget=3000):
    """People memory can grow big. If it fits, send all of it. Otherwise send the people the
    conversation is about (best BM25 match, or by name mentioned) and say how many were left out."""
    text = text.strip()
    if len(text) <= budget:
        return text
    parts = re.split(r"(?m)^(?=## )", text)
    head = [p for p in parts if not p.startswith("## ")]
    people = [p for p in parts if p.startswith("## ")]
    if len(people) < 2:
        return text[:budget]
    names = [p.split("\n", 1)[0][3:].strip() for p in people]
    scores = bm25(query, people)
    qn = norm(query)
    for i, nm in enumerate(names):
        if nm and norm(nm) in qn:
            scores[i] += 100.0        # a person named in the message always wins
    order = sorted(range(len(people)), key=lambda i: (-scores[i], i))
    chosen, used = [], sum(len(h) for h in head)
    for i in order:
        if scores[i] <= 0 and chosen:
            break
        if used + len(people[i]) > budget and chosen:
            continue
        chosen.append(i)
        used += len(people[i])
    chosen.sort()
    left = len(people) - len(chosen)
    out = "".join(head) + "".join(people[i] for i in chosen)
    if left:
        out += f"\n(فيه {left} أشخاص تانيين في الملف مش مذكورين دلوقتي. اسألني عن أي حد وهفتكره.)\n"
    return out
