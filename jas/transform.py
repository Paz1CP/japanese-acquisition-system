"""Mechanical normalization and exact consolidation; no sense selection."""
from collections import defaultdict
from .model import Unit, kana, nfc, plain
from .sources import rank_for

LEXICAL = {"vocabulary", "expression"}

def key(u):
    return u.kind, nfc(u.word), kana(u.reading)

def cue(u):
    return nfc(u.word), kana(u.reading), nfc(u.context)

def gloss(s, language):
    value=" ".join(s.casefold().split()).rstrip(".;")
    return value.removeprefix("to ") if language=="en" else value

def sentence(s):
    return nfc(s).rstrip("。")

def is_editorial(u):
    return not u.id.startswith("src-")

def priority(u):
    return (not is_editorial(u), u.order or 999999999, u.rank, u.id)

def exact_match(a,b):
    if a.kind not in LEXICAL or key(a)!=key(b) or not a.reading:
        return False
    if a.context and b.context and a.context!=b.context:
        return False
    # Identical source sentence permits combining complementary language fields.
    # Contradictory definitions are not interpreted by Python.
    same_sentence=bool(a.example and b.example and sentence(a.example)==sentence(b.example))
    same_gloss=any(getattr(a,f) and getattr(b,f) and gloss(getattr(a,f),f)==gloss(getattr(b,f),f)
                   for f in ("en","es"))
    conflict=any(getattr(a,f) and getattr(b,f) and gloss(getattr(a,f),f)!=gloss(getattr(b,f),f)
                 for f in ("en","es"))
    if conflict or not (same_sentence or same_gloss):
        return False
    return a.context==b.context or same_sentence

def merge(a,b):
    # The survivor retains its ID. Example, translations and media travel together.
    for f in ("es","en","pos","pattern","collocations","pitch","intent","speech_register",
              "variant","nuance","context","audio"):
        if not getattr(a,f):
            setattr(a,f,getattr(b,f))
    same=bool(a.example and b.example and sentence(a.example)==sentence(b.example))
    if same:
        for f in ("example_es","example_en","example_audio","image"):
            if not getattr(a,f):
                setattr(a,f,getattr(b,f))
    elif not a.example or (not is_editorial(a) and b.example and
            (bool(b.example_es),bool(b.example_audio),bool(b.example_en)) >
            (bool(a.example_es),bool(a.example_audio),bool(a.example_en))):
        for f in ("example","example_es","example_en","example_audio","image"):
            setattr(a,f,getattr(b,f))
    a.sources=sorted(set(a.sources+b.sources))
    a.issues=sorted(set(a.issues+b.issues))
    a.rank=min(a.rank,b.rank)
    for f in ("frequency_jiten","frequency_jpdb","frequency_bccwj"):
        if getattr(a,f) is None:
            setattr(a,f,getattr(b,f))
    if not is_editorial(a):
        a.level=min(a.level,b.level)
        a.order=min(a.order,b.order)
    return a

def normalize(u):
    u.word=nfc(plain(u.word))
    u.reading=kana(u.reading)
    for f in ("es","en","example","example_es","example_en","context","pos"):
        setattr(u,f,nfc(plain(getattr(u,f))))
    # Only explicit semantic flags survive. Required fields are checked on demand.
    u.issues=[p for p in u.issues if p.startswith("review:")]
    return u

def consolidate(raw, authored, lex, ranks):
    """Return (unit, family) pairs, with all exact source provenance preserved."""
    all_units=[normalize(u.model_copy(deep=True)) for u in authored+raw]
    by_key=defaultdict(list)
    by_id={}
    seen_ids=set()
    aliases={}
    for u in sorted(all_units,key=priority):
        if u.id in seen_ids:
            raise ValueError("Duplicate input ID: "+u.id)
        seen_ids.add(u.id)
        lex.complete(u)
        if u.kind in LEXICAL:
            for name,table in ranks.items():
                val=rank_for(table,u)
                if val!=999999:
                    setattr(u,"frequency_"+name,val)
                    if name=="jiten":
                        u.rank=max(1,int(val))
            # Source rank is a soft ordering signal, never a corpus-size cap.
            if not is_editorial(u) and u.rank!=999999:
                u.level=1 if u.rank<=1500 else 2 if u.rank<=5000 else 3 if u.rank<=10000 else 4
        existing=next((v for v in by_key[key(u)] if exact_match(v,u)),None)
        if existing:
            merge(existing,u)
            aliases[u.id]=existing.id
        else:
            by_key[key(u)].append(u)
            by_id[u.id]=u
    for u in by_id.values():
        u.prerequisites=list(dict.fromkeys(aliases.get(p,p) for p in u.prerequisites))
    return [(u,lex.family(u)) for u in by_id.values()]
