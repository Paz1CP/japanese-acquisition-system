from __future__ import annotations
import json
import hashlib
import sqlite3
from collections import defaultdict, Counter
from pathlib import Path
from .model import Unit, stable_id, kana, nfc, digest, dump_jsonl, read_jsonl, sha_file
from .sources import download,input_packages,extract_collection,load_jmdict,Dictionary,frequency,tatoeba_examples

def merge_sources(units):
    groups=defaultdict(list)
    for u in units:
        groups[(u.word,u.reading)].append(u)
    result=[]
    for key, group in sorted(groups.items()):
        # Preserve different senses. Exact gloss matches only; no fuzzy auto merge.
        clusters=defaultdict(list)
        for u in group:
            sense=(u.en.casefold().strip(),u.es.casefold().strip())
            clusters[sense].append(u)
        if len(clusters)==1:
            merged=[group]
        else:
            merged=list(clusters.values())
        for cluster in merged:
            base = min(cluster, key=lambda u: (
                not u.audio, not u.example_audio, not u.example, not u.es,
                not u.sources, u.sources[0] if u.sources else "", u.id,
            )).model_copy(deep=True)
            for other in cluster:
                for field in ("es","en","pos","pitch","audio"):
                    if not getattr(base,field):
                        setattr(base,field,getattr(other,field))
                # Example text, translation, audio and image remain aligned as a group.
                if not base.example and other.example:
                    for field in ("example","example_es","example_en","example_audio","image"):
                        setattr(base,field,getattr(other,field))
                elif base.example == other.example:
                    for field in ("example_es","example_en","example_audio","image"):
                        if not getattr(base,field):
                            setattr(base,field,getattr(other,field))
                base.sources.extend(other.sources)
            base.sources=sorted(set(base.sources))
            if len(merged)>1:
                base.issues.append("possible_duplicate_or_distinct_sense")
                base.candidates.extend({"kind":"deck_sense","id":x.id,"en":x.en,"es":x.es}
                                       for x in group if x.id!=base.id)
            result.append(base)
    return result

def db_store(path,units):
    path.parent.mkdir(parents=True,exist_ok=True)
    with sqlite3.connect(path) as c:
        c.executescript("""PRAGMA foreign_keys=ON;
        CREATE TABLE IF NOT EXISTS units(id TEXT PRIMARY KEY, kind TEXT NOT NULL, level INTEGER NOT NULL,
             lemma TEXT NOT NULL, reading TEXT, rank INTEGER, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS issues(unit_id TEXT REFERENCES units(id), issue TEXT, PRIMARY KEY(unit_id,issue));
        CREATE TABLE IF NOT EXISTS provenance(unit_id TEXT REFERENCES units(id), source TEXT, PRIMARY KEY(unit_id,source));
        CREATE TABLE IF NOT EXISTS prerequisites(unit_id TEXT REFERENCES units(id), prerequisite TEXT REFERENCES units(id),
             PRIMARY KEY(unit_id,prerequisite));
        """)
        c.execute("DELETE FROM prerequisites")
        c.execute("DELETE FROM issues")
        c.execute("DELETE FROM provenance")
        c.execute("DELETE FROM units")
        c.executemany("INSERT INTO units VALUES(?,?,?,?,?,?,?)",
                      [(u.id,u.kind,u.level,u.word,u.reading,u.rank,u.model_dump_json()) for u in units])
        for u in units:
            c.executemany("INSERT OR IGNORE INTO issues VALUES(?,?)",[(u.id,e) for e in u.issues])
            c.executemany("INSERT OR IGNORE INTO provenance VALUES(?,?)",[(u.id,s) for s in u.sources])
        known={u.id for u in units}
        for u in units:
            c.executemany("INSERT OR IGNORE INTO prerequisites VALUES(?,?)",
                          [(u.id,p) for p in u.prerequisites if p in known])

def prepare(root,cfg,work):
    cache=root/"data/sources"
    store=work/"media"
    packages=input_packages(root)
    inputs={}
    for p in packages:
        inputs[p.relative_to(root).as_posix()]=sha_file(p)
    units=[]
    for p in packages:
        units+=extract_collection(p,work,cfg["project"]["source_decks"],store)
    units=merge_sources(units)
    paths={}
    for name in ("jmdict_en","jmdict_es","jiten"):
        s=cfg["sources"][name]
        p=download(s["url"],cache/(name+".zip"),s.get("sha256",""))
        inputs[name]=sha_file(p)
        paths[name]=p
    ranks=frequency(paths["jiten"])
    dictionary=Dictionary(load_jmdict(paths["jmdict_en"]),load_jmdict(paths["jmdict_es"]))
    for u in units:
        dictionary.enrich(u)
        u.rank=ranks.get((u.word,u.reading),ranks.get((u.word,""),999999))
    seen={(u.word,u.reading) for u in units}
    limit=cfg["project"]["candidate_limit"]
    for (word,reading),rank in sorted(ranks.items(),key=lambda x:(x[1],x[0])):
        if len(units)>=limit:
            break
        if not reading:
            possible=dictionary.readings.get(word,set())
            if len(possible)!=1:
                continue
            reading=next(iter(possible))
        if (word,reading) in seen or (word,reading) not in dictionary.index:
            continue
        u=Unit(id=stable_id("lexeme",word,reading),word=word,reading=reading,rank=rank,
               sources=["Jiten:CC BY-SA 4.0"])
        dictionary.enrich(u)
        units.append(u)
        seen.add((word,reading))
    units.sort(key=lambda u:(u.rank,u.word,u.reading,u.id))
    if cfg["sources"]["tatoeba"]["enabled"]:
        keys={(u.word,u.reading) for u in units if not u.example or not u.example_es}
        print("Selecting Tatoeba examples",flush=True)
        try:
            examples=tatoeba_examples(cfg["sources"]["tatoeba"],cache,keys)
        except (OSError,ValueError) as e:
            print("Tatoeba unavailable; examples will be reviewed:",e,flush=True)
            examples={}
        for p in sorted(cache.glob("tatoeba-*.bz2")):
            inputs[p.name]=sha_file(p)
        for u in units:
            candidate=examples.get((u.word,u.reading))
            if candidate:
                if not u.example:
                    for name in ("example","example_es","example_en"):
                        setattr(u,name,candidate[name])
                    u.sources.append(candidate["source"])
                    u.issues.append("verify_example_sense")
                elif not u.example_es:
                    u.candidates.append({"kind":"alternative_example",**candidate})
    for i,u in enumerate(units,1):
        p=cfg["project"]
        u.level=1 if i<=p["foundation_limit"] else 2 if i<=p["core_limit"] else 3 if i<=p["fluency_limit"] else 4
        u.order=i*10
        u.issues=sorted(set(u.issues+u.problems()))
    grammar=root/"curriculum/grammar.jsonl"
    if grammar.exists():
        for row in read_jsonl(grammar):
            u=Unit.model_validate(row)
            u.issues=sorted(set(u.issues+u.problems()))
            units.append(u)
        inputs["grammar"]=sha_file(grammar)
    expressions=root/"curriculum/expressions.jsonl"
    if expressions.exists():
        for row in read_jsonl(expressions):
            u=Unit.model_validate(row)
            u.issues=sorted(set(u.issues+u.problems()))
            units.append(u)
        inputs["expressions"]=sha_file(expressions)
    if len({u.id for u in units})!=len(units):
        raise ValueError("Candidate identifiers collide")
    # Flag competing cues (including expression vs lexical candidate) for one global review.
    cues=defaultdict(list)
    entry_forms=defaultdict(list)
    for u in units:
        if u.kind in {"vocabulary","expression"}:
            cues[(u.word,u.reading)].append(u)
        entries={x.get("entry") for x in u.candidates if x.get("entry")}
        if len(entries)==1:
            entry_forms[(next(iter(entries)),u.reading)].append(u)
    for group in cues.values():
        if len(group)>1:
            for u in group:
                u.issues.append("competing_recognition_cue")
    for group in entry_forms.values():
        if len({u.word for u in group})>1:
            for u in group:
                u.issues.append("orthographic_variant_review")
    for u in units:
        u.issues=sorted(set(u.issues+u.problems()))
        if not u.issues:
            u.status="accept"
    units.sort(key=lambda u:(u.level,u.order,u.rank,u.id))
    review=root/"review"
    review.mkdir(exist_ok=True)
    if list(review.glob("units-*.jsonl")):
        raise RuntimeError("Review shards already exist. They will not be overwritten.")
    size=cfg["project"]["review_shard_size"]
    for i in range(0,len(units),size):
        dump_jsonl(review/f"units-{i//size+1:04}.jsonl",(u.model_dump() for u in units[i:i+size]))
    manifest={"schema":1,"sources":inputs,"candidate_count":len(units),
              "candidate_ids":[u.id for u in units],"config":digest(cfg),
              "candidate_digest":digest([u.model_dump() for u in units]),
              "issues":dict(Counter(x for u in units for x in u.issues))}
    (review/"manifest.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding="utf-8")
    db_store(work/"curriculum.sqlite",units)
    print(f"Review ready: {len(units)} candidates. No deck has been published.",flush=True)
    return manifest

def reviewed(root,cfg):
    review=root/"review"
    manifest=json.loads((review/"manifest.json").read_text(encoding="utf-8"))
    approval=review/"approval.json"
    if not approval.exists():
        return None
    data=json.loads(approval.read_text(encoding="utf-8"))
    if data.get("candidate_digest")!=manifest["candidate_digest"]:
        raise ValueError("Approval does not match the review snapshot")
    if data.get("approved") is not True:
        return None
    if data.get("mode") != "curated_release_v2":
        raise ValueError("Release approval must bind the explicit decisions and learning-unit dataset")
    # The frozen source snapshot is independent from later study/voice settings.
    # Bind the final configuration to the release approval when it is issued.
    if data.get("release_config_digest") != digest(cfg):
        raise ValueError("Release configuration is not bound to final approval")
    units=[Unit.model_validate(row) for path in sorted(review.glob("units-*.jsonl")) for row in read_jsonl(path)]
    if not set(manifest["candidate_ids"]).issubset({u.id for u in units}):
        raise ValueError("Candidate removed without explicit drop/defer status")
    # A Git blob hash is computable without transferring all JSONL into the reviewer runtime.
    # Normalize CRLF to Git LF so Windows checkouts verify the same reviewed contents.
    files=sorted(review.glob("units-*.jsonl"))
    hashes={}
    for path in files:
        raw=path.read_bytes().replace(b"\r\n",b"\n")
        hashes[path.name]=hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest()
    if data.get("reviewed_files")!=hashes:
        raise ValueError("Review shard contents do not match approved Git blob hashes.")
    required = {"candidate-decisions.jsonl", "learning-units.jsonl"}
    if not required.issubset(data.get("curated_files", {})):
        raise ValueError("Approval hashes must include the decision ledger and the learning-unit dataset")
    from .curation import git_blob_sha
    for name, expected in data["curated_files"].items():
        if Path(name).name != name or git_blob_sha(review / name) != expected:
            raise ValueError("Curated content changed after approval: " + name)
    return units
