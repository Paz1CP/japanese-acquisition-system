"""Global, deterministic preparation. No TTS, Anki export, or LLM calls."""
from __future__ import annotations

import csv
import json
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from .model import Unit, kana, nfc, plain, is_reading, stable_id, digest, dump_jsonl, read_jsonl, sha_file
from .sources import download, load_jmdict, pos_label, bz_rows
from .curation import load_kaishi_es, exact_spanish_match, git_blob_sha
from .coverage import load_decisions, verify_decisions, decision_targets

ALL_URL = "https://github.com/scriptin/jmdict-simplified/releases/download/3.6.2%2B20261208010459/jmdict-all-3.6.2%2B20261208010459.json.zip"
ALL_SHA = "59762ba67125498d8d8a46d33302f3fc5d401263e2048cdbdf6790d10cc81d8d"
RARE = {"arch", "obs", "rare", "obsc", "hist", "chn"}
LEX = {"vocabulary", "expression"}
GRAMMATICAL = {"prt", "aux", "aux-v", "aux-adj", "cop", "pref", "suf"}
VERSION = 1

def norm(s):
    return " ".join(unicodedata.normalize("NFKC", plain(s or "")).casefold().split()).rstrip("。.!！？?")

def sent(s):
    # Do not normalize away punctuation or distinguishable Japanese spellings.
    return nfc(plain(s or "")).rstrip("。")

def key(u):
    return nfc(u.word), kana(u.reading)

def terms(s):
    return {norm(t) for t in re.split(r"[;\n]", s or "") if norm(t)}

def equivalent_gloss(a,b):
    return bool(terms(a)) and terms(a) == terms(b)

def fits_gloss(value, glosses):
    v=terms(value)
    g={norm(x) for x in glosses if norm(x)}
    return bool(v and g and v <= g)

def deck(u):
    return any(s.startswith("deck:") for s in u.sources)

def source_score(u):
    return (not deck(u), not bool(u.audio and u.example_audio), not bool(u.example),
            not bool(u.example_es), not bool(u.audio), u.rank, u.id)

class Lexicon:
    """Original multilingual sense index; language-specific arrays are never zipped."""
    def __init__(self, entries, wanted):
        self.index=defaultdict(list)
        self.forms={}
        for e in entries:
            forms={nfc(x["text"]):x for x in e.get("kanji", [])+e.get("kana", [])}
            if not wanted.intersection(forms):
                continue
            for r in e.get("kana", []):
                reading=kana(r["text"])
                permitted=r.get("appliesToKanji", ["*"])
                kanji=[k["text"] for k in e.get("kanji", []) if "*" in permitted or k["text"] in permitted]
                for word in [r["text"], *kanji]:
                    word=nfc(word)
                    if word not in wanted:
                        continue
                    k=(word,reading)
                    self.forms[k]=(self.forms.get(k,False) or bool(forms[word].get("common")))
                    for i,s in enumerate(e.get("sense", []),1):
                        kr=s.get("appliesToKanji", ["*"])
                        rr=s.get("appliesToKana", ["*"])
                        if "*" not in rr and reading not in {kana(x) for x in rr}:
                            continue
                        # Kana spelling can represent any permitted written form,
                        # so keep all applicable readings/senses rather than guessing.
                        if "*" not in kr and word not in kr and not (
                            word==nfc(r["text"]) and set(kanji).intersection(kr)
                        ):
                            continue
                        gloss=defaultdict(list)
                        for g in s.get("gloss", []):
                            if g.get("text"):
                                gloss[g.get("lang","eng")].append(g["text"])
                        row={"id":f"{e['id']}:{i}", "entry":str(e["id"]),
                             "en":gloss["eng"], "es":gloss["spa"],
                             "pos":s.get("partOfSpeech",[]), "misc":s.get("misc",[]),
                             "field":s.get("field",[])}
                        if row not in self.index[k]:
                            self.index[k].append(row)
        self.readings=defaultdict(set)
        for (w,r), ss in self.index.items():
            if ss:
                self.readings[w].add(r)

    def senses(self,u):
        return self.index.get(key(u),[])

    def modern(self,u):
        return [s for s in self.senses(u) if not RARE.intersection(s["misc"])]

    def signature(self,u):
        ss=self.senses(u)
        # Only exact full sense-set equivalence within a single dictionary entry.
        if ss and len({s["entry"] for s in ss})==1 and is_reading(u.reading):
            return (kana(u.reading),tuple(sorted(s["id"] for s in ss)))
        return None

    def match(self,u):
        ss=self.senses(u)
        matches=[s for s in ss if fits_gloss(u.en,s["en"])]
        # Spanish is additional positive evidence, never a guessed array index.
        if len(matches)>1 and u.es:
            matches=[s for s in matches if fits_gloss(u.es,s["es"])]
        # Only the authored bilingual content and explicitly Spanish source
        # decks can supply independent Spanish evidence. Old dictionary-derived
        # Spanish fields may have been selected from a separate sense array.
        trusted_es=any(s.startswith("JAS:") or s.startswith("Kaishi ESP") for s in u.sources)
        if not matches and u.es and (not u.en or trusted_es):
            matches=[s for s in ss if fits_gloss(u.es,s["es"])] if trusted_es else []
        return matches[0] if len(matches)==1 else None

def snapshot(root):
    review=root/"review"
    m=json.loads((review/"manifest.json").read_text(encoding="utf-8"))
    rows=[Unit.model_validate(x) for p in sorted(review.glob("units-*.jsonl")) for x in read_jsonl(p)]
    ids=[u.id for u in rows]
    if ids!=m["candidate_ids"] or len(ids)!=m["candidate_count"] or len(set(ids))!=len(ids):
        raise ValueError("Source candidate snapshot has changed")
    if digest([u.model_dump() for u in rows])!=m["candidate_digest"]:
        raise ValueError("Source candidate digest mismatch")
    return rows,m

def authored(root,original):
    review=root/"review"
    result={}
    orig_index=defaultdict(list)
    for u in original:
        if u.kind in LEX:
            orig_index[key(u)].append(u)
        else:
            result[u.id]=u.model_copy(deep=True)
    # The original expression seeds must also be carried forward.
    for u in original:
        if u.kind=="expression":
            result[u.id]=u.model_copy(deep=True)
    for name in ("curated-grammar.jsonl","curated-expressions.jsonl","curated-vocabulary.jsonl"):
        p=review/name
        if not p.exists():
            continue
        for i,row in enumerate(read_jsonl(p),1):
            row=dict(row)
            if name=="curated-vocabulary.jsonl":
                row.setdefault("id","sv-"+stable_id(row["word"],kana(row["reading"]),row.get("context","")))
                row.setdefault("order",100+i*12)
                row.setdefault("sources",["JAS:curación léxica existente"])
            u=Unit.model_validate(row)
            if u.kind in LEX:
                matches=orig_index.get(key(u),[])
                if matches:
                    u.rank=min(x.rank for x in matches)
                    same=[x for x in matches if x.example==u.example]
                    if same:
                        b=min(same,key=source_score)
                        for f in ("audio","example_audio","image","example_en"):
                            if not getattr(u,f):
                                setattr(u,f,getattr(b,f))
                        u.sources=sorted(set(u.sources+b.sources))
            if u.id in result and u.model_dump()!=result[u.id].model_dump():
                raise ValueError("Conflicting authored identifier: "+u.id)
            result[u.id]=u
    # These are the 69 explicitly reviewed units from Codex; preserve their IDs
    # and their decisions, rather than re-generating them from older drafts.
    p=review/"learning-units.jsonl"
    if p.exists():
        for row in read_jsonl(p):
            u=Unit.model_validate(row)
            result[u.id]=u
    for u in result.values():
        u.issues=u.problems()
        u.status="candidate" if u.issues else "accept"
    return result

def exact_examples(original,cache):
    """Index existing translations, then recover exact Japanese sentences from cached Tatoeba."""
    wanted={sent(u.example) for u in original if u.example}
    found=defaultdict(dict)
    def add(ja,es,source):
        if ja and es:
            found[sent(ja)].setdefault(norm(es),(es,source))
    for u in original:
        if u.example_es:
            add(u.example,u.example_es,"; ".join(u.sources))
        for c in u.candidates:
            if c.get("kind")=="alternative_example":
                add(c.get("example",""),c.get("example_es",""),c.get("source",""))
    jp=cache/"tatoeba-jpn.bz2"
    links=cache/"tatoeba-jpn-spa.bz2"
    spa=cache/"tatoeba-spa.bz2"
    if all(p.exists() for p in (jp,links,spa)):
        ja={r[0]:(r[2],r[3]) for r in bz_rows(jp) if len(r)>=4 and sent(r[2]) in wanted}
        pairs=defaultdict(list)
        for r in bz_rows(links):
            if len(r)>=2 and r[0] in ja:
                pairs[r[1]].append(r[0])
        for r in bz_rows(spa):
            if len(r)>=4 and r[0] in pairs:
                for sid in pairs[r[0]]:
                    text,author=ja[sid]
                    add(text,r[2],f"Tatoeba:{sid} ({author}); ES:{r[0]} ({r[3]}); CC BY 2.0 FR")
    return {k:next(iter(v.values())) for k,v in found.items() if len(v)==1}

def group_units(original, anchors, lex, prior):
    """Connected components of lexical identities, not individual source rows."""
    nodes={}
    parent={}
    def add(label,u):
        nodes[label]=u
        parent[label]=label
    for u in original:
        add("s:"+u.id,u)
    for u in anchors.values():
        add("a:"+u.id,u)
    def find(x):
        while x!=parent[x]:
            parent[x]=parent[parent[x]]
            x=parent[x]
        return x
    def union(a,b):
        a,b=find(a),find(b)
        if a!=b:
            parent[max(a,b)]=min(a,b)
    seen={}
    for label,u in nodes.items():
        keys=[]
        if u.kind in LEX:
            keys.append(("form",*key(u)))
            ss=lex.senses(u)
            entries={s["entry"] for s in ss}
            if len(entries)==1:
                # This groups related spellings/readings for review only.
                # Automatic merges still require actual sense and reading evidence.
                keys.append(("entry",next(iter(entries))))
        else:
            keys.append(("grammar",u.id))
        for k in keys:
            if k in seen:
                union(label,seen[k])
            else:
                seen[k]=label
    for uid,row in prior.items():
        for target in decision_targets(row):
            union("s:"+uid,"a:"+target)
    groups=defaultdict(lambda: ([],[]))
    for label,u in nodes.items():
        groups[find(label)][0 if label.startswith("s:") else 1].append(u)
    return list(groups.values())

def decision(src,targets,reason):
    ids=sorted({t.id for t in targets})
    row={"candidate_id":src.id,"disposition":"accept" if src.id in ids else "merge",
         "target_ids":ids,"reason":reason,"method":"deterministic"}
    if any(kana(src.word)!=kana(t.word) or src.kind!=t.kind for t in targets):
        row["identity_exception"]="Verified equivalence by exact multilingual dictionary sense and reading."
    if any(src.reading and t.reading and kana(src.reading)!=kana(t.reading) for t in targets):
        raise ValueError("Automatic resolution cannot change a known reading")
    return row

def compatible(src,dst,lex):
    if src.kind!=dst.kind or not src.reading or kana(src.reading)!=kana(dst.reading):
        return False
    if src.kind not in LEX:
        return src.id==dst.id
    if key(src)==key(dst) and equivalent_gloss(src.en,dst.en):
        return not src.context or src.context==dst.context
    a,b=lex.match(src),lex.match(dst)
    if src.context and src.context!=dst.context:
        return False
    if a and b:
        return a["id"]==b["id"]
    # Identical source cue, reading and Japanese example are positive contextual
    # evidence when dictionary wording is not a verbatim match. Never override a
    # contradictory identified sense above.
    return bool(key(src)==key(dst) and src.en and dst.en and src.example and
                src.example==dst.example and dst.es)

def anchor_sense(u,lex):
    m=lex.match(u)
    if m:
        return m
    ss=lex.senses(u)
    # A previously authored, complete learning cue for a genuinely monosemous
    # word need not repeat the dictionary's gloss verbatim to represent it.
    if len(ss)==1 and u.en and u.es and any(s.startswith("JAS:") for s in u.sources):
        return ss[0]
    return None

def candidates_for(src, targets, lex):
    if src.kind not in LEX:
        return [t for t in targets if t.id==src.id], "Original grammar objective preserved"
    # Source deck entries are contextual learning objectives, not all dictionary senses.
    if deck(src) or src.kind=="expression":
        matches=[t for t in targets if compatible(src,t,lex)]
        if len(matches)==1:
            return matches,"Exact lexical gloss, same contextual cue, or uniquely identified multilingual sense"
        return [],""
    # Corpus-only entries have no chosen sense. Every current applicable sense
    # must be represented; do not equate a shared spelling with full coverage.
    senses=lex.modern(src)
    if not senses:
        return [],""
    matches=[]
    for s in senses:
        found=[t for t in targets if t.kind==src.kind and kana(t.reading)==kana(src.reading)
               and (m:=anchor_sense(t,lex)) and m["id"]==s["id"]]
        if len(found)!=1:
            return [],""
        matches+=found
    return list({t.id:t for t in matches}.values()),"All modern applicable JMdict senses represented: "+", ".join(s["id"] for s in senses)

def create_proposal(src, sense, group_id, all_sources, lex, kaishi, examples, contains):
    if not sense["en"] or GRAMMATICAL.intersection(sense["pos"]):
        return None
    # Do not repurpose a sentence from a differently identified sense.
    peers=[u for u in all_sources if u.kind=="vocabulary" and kana(u.reading)==kana(src.reading) and
           (m:=lex.match(u)) and m["id"]==sense["id"]]
    peers += [u for u in all_sources if u.kind=="vocabulary" and not deck(u) and
              kana(u.reading)==kana(src.reading) and len(lex.modern(u))==1 and lex.modern(u)[0]["id"]==sense["id"] and u not in peers]
    if not peers:
        peers=[src]
    def grade(u):
        match=exact_spanish_match(u,kaishi)
        return (not bool(match),*source_score(u),not lex.forms.get(key(u),False))
    chosen=min(peers,key=grade)
    # For corpus-only orthographic variants favor kana when the actual sense
    # says usually kana; never change the spelling of an existing deck card here.
    if not deck(chosen):
        same=[u for u in peers if not deck(u)]
        chosen=min(same,key=lambda u:(not (is_reading(u.word) and "uk" in sense["misc"]),
                                    not lex.forms.get(key(u),False),not bool(u.example_es),not bool(u.example),
                                    u.rank,u.id)) if same else chosen
    out=Unit(id="bv-"+stable_id(group_id,sense["id"],kana(chosen.reading)),word=chosen.word,reading=chosen.reading,
             level=chosen.level,rank=min(u.rank for u in peers),order=chosen.order,
             en="; ".join(sense["en"]),es="; ".join(sense["es"]),
             pos=pos_label(", ".join(sense["pos"])),
             sources=["JMdict:EDRDG; multilingual sense "+sense["id"]])
    if chosen.example and (deck(chosen) or contains(chosen.example,chosen.word,chosen.reading)):
        out.example=chosen.example
        out.example_en=chosen.example_en
        out.example_es=chosen.example_es
        out.audio=chosen.audio
        out.example_audio=chosen.example_audio
        out.image=chosen.image
        out.sources+=chosen.sources
    else:
        out.audio=chosen.audio
    match=exact_spanish_match(chosen,kaishi) if out.example else None
    if match:
        _,es,ex=match
        # Exact contextual Spanish deck, anchored by Japanese sentence and reading.
        # Keep the dictionary English sense already matched to the source cue.
        out.es=es
        out.example_es=ex
        out.sources.append("Kaishi ESP v1.0.1: https://github.com/Dogi5/Kaishi-ESP")
    if out.example and len(lex.modern(chosen))>1:
        out.context=out.example
    if out.example and not out.example_es and sent(out.example) in examples:
        out.example_es,provenance=examples[sent(out.example)]
        out.sources.append(provenance)
    if not out.example:
        alternatives=[c for u in peers for c in u.candidates if c.get("kind")=="alternative_example"
                      and c.get("example") and contains(c["example"],out.word,out.reading)]
        if alternatives:
            a=min(alternatives,key=lambda c:(not c.get("example_es"),len(c["example"]),c["example"]))
            out.example=a["example"]
            out.example_es=a.get("example_es","")
            out.example_en=a.get("example_en","")
            out.sources.append(a.get("source",""))
    if out.example and len(lex.modern(chosen))>1 and not out.context:
        out.context=out.example
    out.sources=sorted({s for s in out.sources if s})
    out.issues=out.problems()
    if len(out.en)>180 or len(out.es)>180:
        out.issues.append("overlong_gloss")
    out.status="candidate" if out.issues else "accept"
    return out

def deck_proposal(src, group_id, lex, kaishi, examples):
    """Retain a source-deck contextual cue even when its gloss is not a
    verbatim JMdict gloss. Translation is a separate enrichment problem."""
    if not (deck(src) and src.en and src.example and is_reading(src.reading)):
        return None
    out=src.model_copy(deep=True)
    out.id="bd-"+stable_id(group_id,src.word,kana(src.reading),norm(src.en))
    out.candidates=[]
    out.prerequisites=[]
    s=lex.match(src)
    out.es="; ".join(s["es"]) if s else ""
    if not out.pos and s:
        out.pos=pos_label(", ".join(s["pos"]))
    match=exact_spanish_match(src,kaishi)
    if match:
        _,out.es,out.example_es=match
        out.sources.append("Kaishi ESP v1.0.1: https://github.com/Dogi5/Kaishi-ESP")
    if not out.example_es and sent(out.example) in examples:
        out.example_es,provenance=examples[sent(out.example)]
        out.sources.append(provenance)
    if len(lex.modern(src))>1:
        out.context=out.context or out.example
    out.sources=sorted(set(out.sources))
    out.issues=out.problems()
    if len(out.en)>180 or len(out.es)>180:
        out.issues.append("overlong_gloss")
    out.status="candidate" if out.issues else "accept"
    return out

def compact_unit(u):
    row=[u.id,u.kind,u.word,u.reading,u.en,u.es,u.example,u.example_es,u.pos,u.context,
         u.prompt,u.answer,u.formula,u.explanation]
    while row and row[-1]=="":
        row.pop()
    return row

def consolidate(original, anchors, lex, prior, kaishi, examples, contains):
    selected={}
    auto=dict(prior)
    suggested={}
    groups_out=[]
    tasks=[]
    locked={x for d in prior.values() for x in decision_targets(d)}
    components=group_units(original,anchors,lex,prior)
    for raw,base in sorted(components,key=lambda g:(not any(deck(u) for u in g[0]),
                             min((u.rank for u in g[0]+g[1]),default=999999),
                             min(u.id for u in g[0]+g[1]))):
        gid="bg-"+stable_id(*sorted(["s:"+u.id for u in raw]+["a:"+u.id for u in base]))
        # Keep reviewed anchors first; merge only exact duplicate meaning and cue.
        kept=[]
        for u in sorted(base,key=lambda x:(x.id not in locked,*source_score(x))):
            duplicate=next((v for v in kept if u.kind==v.kind and u.kind in LEX and
                            key(u)==key(v) and u.context==v.context and
                            equivalent_gloss(u.en,v.en) and equivalent_gloss(u.es,v.es)),None)
            if duplicate and u.id not in locked:
                duplicate.sources=sorted(set(duplicate.sources+u.sources))
                continue
            kept.append(u)
        # Propose one unit per unrepresented, positively identified sense.
        # A missing translation/example generates a compact enrichment task,
        # not a new task for every spelling or source record.
        represented={(m["id"],kana(t.reading)) for t in kept if t.kind in LEX and (m:=anchor_sense(t,lex))}
        for src in sorted(raw,key=source_score):
            if src.id in prior or src.kind!="vocabulary":
                continue
            matches,_=candidates_for(src,kept,lex)
            if matches:
                continue
            ss=lex.modern(src)
            m=lex.match(src) if deck(src) else (ss[0] if len(ss)==1 else None)
            if m and (m["id"],kana(src.reading)) in represented:
                continue
            p=create_proposal(src,m,gid,raw,lex,kaishi,examples,contains) if m else None
            if not p and deck(src):
                p=deck_proposal(src,gid,lex,kaishi,examples)
            if p and not any(t.id==p.id for t in kept):
                kept.append(p)
                if m:
                    represented.add((m["id"],kana(p.reading)))
        # Distinct readings/senses may share the exact written prompt; do not
        # silently publish indistinguishable cards.
        cues=defaultdict(list)
        for u in kept:
            if u.kind in LEX:
                cues[(nfc(u.word),kana(u.reading),nfc(u.context))].append(u)
        conflict=any(len(v)>1 for v in cues.values())
        pending=[]
        links=[]
        for src in raw:
            if src.id in auto:
                continue
            ts,why=candidates_for(src,kept,lex)
            if ts and not conflict:
                row=decision(src,ts,why)
                if all(t.status=="accept" for t in ts):
                    auto[src.id]=row
                else:
                    suggested[src.id]=row
                    links.append(row)
                    pending.append(src.id)
            else:
                pending.append(src.id)
        for u in kept:
            if u.id in selected:
                raise ValueError("Duplicate staged unit: "+u.id)
            selected[u.id]=u
        incomplete=[u for u in kept if u.status!="accept"]
        if not pending and not incomplete and not conflict:
            continue
        unresolved=[u for u in raw if u.id in pending and u.id not in suggested]
        problems=sorted({p for u in incomplete for p in u.issues})
        if conflict or unresolved:
            category="resolve"
        elif any(p in {"missing:example","missing_japanese"} for p in problems):
            category="examples"
        elif problems and set(problems)<={"missing:es","missing:example_es","missing:en"}:
            category="translate"
        else:
            category="enrich"
        groups_out.append({"group_id":gid,"category":category,"source_ids":[u.id for u in raw],
                           "unit_ids":[u.id for u in kept],"pending_ids":pending,
                           "suggested_decisions":links,"duplicate_cue":conflict,
                           "incomplete_ids":[u.id for u in incomplete]})
        ss={s["id"]:s for u in raw+kept if u.kind in LEX for s in lex.senses(u)}
        # TSV cells contain compact JSON arrays, without repetitive object keys.
        # Full original rows remain addressable by source ID if required.
        task={"group_id":gid,"category":category,
              "rank":min((u.rank for u in raw+kept),default=999999),
              "forms":" / ".join(sorted({u.word+"["+u.reading+"]" for u in raw+kept})),
              "issues":"; ".join(problems+(["duplicate_cue"] if conflict else [])),
              "units":[compact_unit(u) for u in (kept if category=="resolve" else incomplete)],
              "sources":[[u.id,u.word,u.reading,u.en,u.es,u.example,u.example_es,u.example_en,
                          "deck" if deck(u) else "corpus"] for u in unresolved],
              "senses":[[s["id"],"; ".join(s["en"]),"; ".join(s["es"]),
                         ",".join(s["pos"]),",".join(s["misc"]+s["field"])] for s in ss.values()] if category=="resolve" else []}
        tasks.append(task)
    if set(auto).intersection(suggested):
        raise ValueError("Conflicting resolved/suggested candidate IDs")
    # Existing reviewed decisions must remain valid; partial automatic links
    # cannot point to a missing or unpublished destination.
    verify_decisions(original,list(selected.values()),auto)
    return selected,auto,groups_out,tasks

def target_tokenizer():
    from sudachipy import dictionary, tokenizer
    tok=dictionary.Dictionary().create()
    cache={}
    def contains(sentence,word,reading):
        if sentence not in cache:
            cache[sentence]=[(nfc(t.dictionary_form()),kana(t.reading_form()),t.part_of_speech()[0])
                             for t in tok.tokenize(sentence,tokenizer.Tokenizer.SplitMode.C)]
        for form,actual,pos in cache[sentence]:
            if form!=nfc(word):
                continue
            if actual==kana(reading):
                return True
            if pos in {"動詞","形容詞"} and len(actual)>=2 and kana(reading).startswith(actual):
                return True
        return False
    return contains

def prepare_bulk(root,work,cfg):
    review=root/"review"
    original,manifest=snapshot(root)
    anchors=authored(root,original)
    prior=load_decisions(review,original,require_complete=False) if (review/"candidate-decisions.jsonl").exists() else {}
    # Retain the immutable source candidate snapshot and all old curated files.
    out=review/"bulk"
    cache=root/"data/sources"
    pinned=download(ALL_URL,cache/"jmdict-all.zip",ALL_SHA)
    try:
        _,kaishi,kaishi_sha=load_kaishi_es(root,work,cfg)
    except (OSError,ValueError) as e:
        # If an optional bilingual deck is inaccessible, preserve all affected
        # entries for enrichment; never silently discard them.
        print("Kaishi ESP unavailable; retaining translation tasks:",e,flush=True)
        kaishi,kaishi_sha={},"unavailable"
    fingerprints={p.name:git_blob_sha(p) for p in sorted(review.glob("curated-*.jsonl"))}
    for name in ("learning-units.jsonl","candidate-decisions.jsonl"):
        p=review/name
        if p.exists():
            fingerprints[name]=git_blob_sha(p)
    fingerprints.update({p.name:sha_file(p) for p in sorted(cache.glob("tatoeba-*.bz2"))})
    signature=digest({"version":VERSION,"engine":sha_file(Path(__file__)),
                      "snapshot":manifest["candidate_digest"],"inputs":fingerprints,
                      "jmdict":ALL_SHA,"kaishi":kaishi_sha})
    if (out/"report.json").exists():
        previous=json.loads((out/"report.json").read_text(encoding="utf-8"))
        if previous.get("input_digest")==signature and all(
            (out/name).is_file() and git_blob_sha(out/name)==expected
            for name,expected in previous.get("output_files",{}).items()
        ) and previous.get("output_files"):
            print("Bulk review already prepared:",json.dumps(previous["counts"],ensure_ascii=False),flush=True)
            return previous
    if (out/"patches").exists() and any((out/"patches").glob("*.jsonl")):
        raise ValueError("Bulk inputs changed after semantic patches were created; preserve those patches.")
    print("Indexing aligned multilingual JMdict senses",flush=True)
    wanted={u.word for u in original+list(anchors.values()) if u.kind in LEX}
    lex=Lexicon(load_jmdict(pinned),wanted)
    # Fill only genuinely unambiguous missing readings on working copies.
    working=[]
    for u in original:
        u=u.model_copy(deep=True)
        if u.kind in LEX and not u.reading and len(lex.readings.get(u.word,set()))==1:
            u.reading=next(iter(lex.readings[u.word]))
        working.append(u)
    print("Recovering exact translated examples",flush=True)
    examples=exact_examples(working+list(anchors.values()),cache)
    print("Consolidating candidates globally",flush=True)
    selected,auto,groups,tasks=consolidate(working,anchors,lex,prior,kaishi,examples,target_tokenizer())
    # Re-verify against the immutable source snapshot as well.
    verify_decisions(original,list(selected.values()),auto)
    original_by_id={u.id:u for u in original}
    for uid,d in auto.items():
        if uid not in prior and not original_by_id[uid].reading and original_by_id[uid].kind in LEX:
            d["reason"]+="; missing reading recovered from a unique JMdict reading."
    covered=set(auto)|{uid for g in groups for uid in g["pending_ids"]}
    if covered!={u.id for u in original}:
        raise ValueError("A source candidate was lost during bulk preparation")
    out.mkdir(parents=True,exist_ok=True)
    dump_jsonl(out/"units.jsonl",(u.model_dump() for u in selected.values()))
    dump_jsonl(out/"auto-decisions.jsonl",(auto[k] for k in sorted(auto)))
    dump_jsonl(out/"groups.jsonl",groups)
    fields=["group_id","category","rank","forms","issues","units","sources","senses"]
    names=["units.jsonl","auto-decisions.jsonl","groups.jsonl"]
    for category in ("translate","examples","enrich","resolve"):
        rows=[t for t in tasks if t["category"]==category]
        for i in range(0,len(rows),200):
            name=f"tasks-{category}-{i//200+1:03}.tsv"
            with (out/name).open("w",encoding="utf-8",newline="") as f:
                writer=csv.DictWriter(f,fieldnames=fields,delimiter="\t",lineterminator="\n")
                writer.writeheader()
                for row in rows[i:i+200]:
                    writer.writerow({k:json.dumps(v,ensure_ascii=False,separators=(",",":"))
                                     if isinstance(v,list) else v for k,v in row.items()})
            names.append(name)
    for p in out.glob("tasks-*.tsv"):
        if p.name not in names:
            p.unlink()
    counts={"source_candidates":len(original),"prior_decisions":len(prior),
            "automatically_resolved":len(auto)-len(prior),"resolved_total":len(auto),
            "pending_source_records":len(original)-len(auto),
            "staged_learning_units":len(selected),
            "complete_staged_units":sum(u.status=="accept" for u in selected.values()),
            "semantic_tasks":len(tasks),"tasks_by_category":dict(Counter(t["category"] for t in tasks)),
            "decision_counts":dict(Counter(d["disposition"] for d in auto.values()))}
    report={"schema":VERSION,"input_digest":signature,"candidate_digest":manifest["candidate_digest"],
            "counts":counts,"source_inputs":fingerprints,"kaishi_sha256":kaishi_sha,
            "column_layout":{"units":["id","kind","word","reading","en","es","example","example_es","pos","context","prompt","answer","formula","explanation"],
                             "sources":["id","word","reading","en","es","example","example_es","example_en","origin"],
                             "senses":["sense_id","en","es","pos","tags"]},
            "output_files":{name:git_blob_sha(out/name) for name in names},
            "approved":False}
    tmp=out/"report.json.tmp"
    tmp.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    tmp.replace(out/"report.json")
    print("Bulk preparation:",json.dumps(counts,ensure_ascii=False),flush=True)
    print("Review files: review/bulk/. No audio synthesis or package export performed.",flush=True)
    return report
