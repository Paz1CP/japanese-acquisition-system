"""A single SQLite catalogue, with JSONL exchange for linguistic work."""
from __future__ import annotations
import json
import sqlite3
from collections import defaultdict
from pathlib import Path
from .model import Unit, canonical_json, digest, dump_jsonl, read_jsonl, sha_file, stable_id, validate_units
from .sources import input_packages, extract_collection, load_jmdict, Lexicon, frequency
from .transform import consolidate, cue, LEXICAL

EDITABLE={"word","reading","es","en","context","example","example_es","example_en",
          "pos","pattern","collocations","pitch","intent","register","variant","nuance",
          "prompt","answer","formula","explanation","conditions","contrast","exceptions",
          "target","level","module","order","prerequisites","kind","canonical_form","sense_id","jlpt"}
TASK_FIELDS=("kind","word","reading","en","es","context","example","example_es","example_en",
             "pos","pattern","collocations","pitch","intent","register","variant","nuance",
             "prompt","answer","formula","explanation","conditions","contrast","exceptions","target","level","module","prerequisites")

def compact(u):
    d=u.model_dump()
    result={"id":u.id}
    result.update({k:d[k] for k in TASK_FIELDS if d.get(k) not in ("",None,[])})
    result["needs"]=sorted(set(u.problems()+u.issues))
    if u.audio:
        result["has_word_audio"]=True
    if u.example_audio:
        result["has_example_audio"]=True
    return result

def tasks_for(rows):
    groups=defaultdict(list)
    for u,family,checked in rows:
        groups[family].append((u,checked))
    # A global exact cue check is cheap; no second deduplication pass.
    cues=defaultdict(list)
    for family,items in groups.items():
        for u,_ in items:
            if u.kind in LEXICAL:
                cues[cue(u)].append(family)
    # Exact duplicate cues should always be in the same original family. An
    # explicit edit that changes a spelling is checked against all other units.
    conflicts={f for fs in cues.values() if len(fs)>1 for f in fs}
    tasks=[]
    for family,items in groups.items():
        units=[u for u,_ in items]
        missing=any(u.problems() or u.issues for u in units)
        # Already curated, context-distinct uses of one written form can stand.
        contextual=(all(u.kind in LEXICAL and u.context and not u.issues and not u.id.startswith("src-") for u in units)
                    and len({cue(u) for u in units})==len(units)
                    and len({u.word for u in units})==1)
        overlap=len(units)>1 and not all(checked for _,checked in items) and not contextual
        if not (missing or overlap or family in conflicts):
            continue
        payload={"type":"resolve" if overlap or family in conflicts else "complete",
                 "units":[compact(u) for u in sorted(units,key=lambda u:u.id)]}
        payload["id"]="task-"+stable_id(family,digest(payload))
        tasks.append((payload,min(u.level for u in units),min(u.rank for u in units),family))
    return sorted(tasks,key=lambda t:(t[1],t[2],t[0]["id"]))

class Catalog:
    def __init__(self,path):
        path.parent.mkdir(parents=True,exist_ok=True)
        self.db=sqlite3.connect(path)
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS units(id TEXT PRIMARY KEY,family TEXT NOT NULL,payload TEXT NOT NULL,checked INTEGER NOT NULL DEFAULT 0);
          CREATE TABLE IF NOT EXISTS media(id TEXT PRIMARY KEY,payload TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS imports(id TEXT PRIMARY KEY,digest TEXT NOT NULL);
        """)
    def close(self):
        self.db.close()
    def meta(self,key):
        row=self.db.execute("SELECT value FROM metadata WHERE key=?",(key,)).fetchone()
        return row[0] if row else None
    def rows(self):
        return [(Unit.model_validate_json(p),f,bool(c)) for p,f,c in self.db.execute("SELECT payload,family,checked FROM units ORDER BY id")]
    def put(self,u,family,checked=False):
        self.db.execute("INSERT OR REPLACE INTO units VALUES(?,?,?,?)",
                        (u.id,family,canonical_json(u.model_dump()),int(checked)))
    def media_units(self):
        return [Unit.model_validate_json(p) for p, in self.db.execute("SELECT payload FROM media")]
    def prepare(self,root,work,cfg):
        packages=input_packages(root,cfg)
        source_dir=root/"data/sources"
        dictionaries={k:source_dir/v for k,v in cfg["resources"].items()}
        absent=[p.name for p in dictionaries.values() if not p.is_file()]
        if absent:
            raise FileNotFoundError("Missing local resources: "+", ".join(absent))
        content=sorted((root/"content").glob("*.jsonl"))
        paths=[p for p,_ in packages]+list(dictionaries.values())+content
        hashes={p.relative_to(root).as_posix():sha_file(p) for p in paths}
        # Rebuild only when actual inputs or transformation code change.
        engine={name:sha_file(Path(__file__).with_name(name)) for name in ("catalog.py","sources.py","transform.py","model.py")}
        fingerprint=digest({"sources":hashes,"decks":cfg["decks"],"engine":engine})
        if fingerprint==self.meta("inputs"):
            print("Catalogue reused; no extraction or consolidation.",flush=True)
            return False
        authored=[Unit.model_validate(r) for p in content for r in read_jsonl(p)]
        raw=[]
        for p,source in packages:
            raw.extend(extract_collection(p,work,source,work/"media",hashes[p.relative_to(root).as_posix()]))
        wanted={u.word for u in authored+raw if u.kind in LEXICAL}
        lex=Lexicon(load_jmdict(dictionaries["jmdict_en"]),wanted,
                    load_jmdict(dictionaries["jmdict_es"]))
        ranks={k:frequency(dictionaries[k]) for k in ("jiten","jpdb","bccwj")}
        # Normalize source readings before retaining media references as well as
        # before deduplication, so corrected readings can reuse native audio.
        repaired = 0
        for u in raw:
            before = u.reading
            lex.complete(u)
            repaired += bool(before and before != u.reading)
        print(f"Source readings repaired: {repaired}", flush=True)
        pairs=consolidate(raw,authored,lex,ranks)
        with self.db:
            for table in ("units","media","metadata","imports"):
                self.db.execute("DELETE FROM "+table)
            for u,f in pairs:
                self.put(u,f)
            for u in raw+authored:
                if u.audio or u.example_audio or u.image:
                    d={k:getattr(u,k) for k in ("id","kind","word","reading","answer","example","audio","example_audio","image")}
                    self.db.execute("INSERT OR REPLACE INTO media VALUES(?,?)",(u.id,canonical_json(d)))
            self.db.execute("INSERT INTO metadata VALUES(?,?)",("inputs",fingerprint))
            self.db.execute("INSERT INTO metadata VALUES(?,?)",("raw_count",str(len(raw))))
        print(f"Catalogue: {len(raw)} source notes + {len(authored)} recovered units -> {len(pairs)} learning units",flush=True)
        return True

    def import_results(self,root):
        folder=root/"enrichment/completed"
        paths=sorted(folder.glob("*.jsonl"))
        if not paths:
            return 0
        rows=self.rows()
        pending={t[0]["id"]:t for t in tasks_for(rows)}
        current={u.id:(u,f,c) for u,f,c in rows}
        applied=dict(self.db.execute("SELECT id,digest FROM imports"))
        n=0
        edited_ids=set()
        removed_ids=set()
        with self.db:
            for p in paths:
                for result in read_jsonl(p):
                    tid=result["id"]
                    signature=digest(result)
                    if tid in applied:
                        if applied[tid]!=signature:
                            raise ValueError("Already imported result changed: "+tid)
                        continue
                    if tid not in pending:
                        raise ValueError("Unknown/stale task: "+tid+" in "+p.name)
                    task,_,_,family=pending.pop(tid)
                    allowed={x["id"] for x in task["units"]}
                    # The shorthand is the normal one-unit completion format.
                    if "set" in result:
                        if len(allowed)!=1 or set(result)-{"id","set"} or "id" in result["set"]:
                            raise ValueError("Single-unit result expected: "+tid)
                        changes=[{"id":next(iter(allowed)),**result["set"]}]
                        removals=[]
                    else:
                        if set(result)-{"id","units","remove","reason"}:
                            raise ValueError("Unexpected result keys: "+tid)
                        changes=result.get("units",[])
                        removals=result.get("remove",[])
                    if len(removals)!=len(set(removals)) or set(removals)-allowed:
                        raise ValueError("Invalid removals: "+tid)
                    if removals and not str(result.get("reason","")).strip():
                        raise ValueError("A semantic removal requires a short reason: "+tid)
                    revised={}
                    for change in changes:
                        uid=change["id"]
                        if uid in revised or uid in removals:
                            raise ValueError("Duplicate result unit: "+uid)
                        fields={k:v for k,v in change.items() if k!="id"}
                        if set(fields)-EDITABLE:
                            raise ValueError("Non-linguistic update field: "+uid)
                        if uid in allowed:
                            before=current[uid][0]
                            data=before.model_dump()
                            data.update(fields)
                            if (data["word"],data["reading"],data["answer"])!=(before.word,before.reading,before.answer):
                                data["audio"]=""
                                data["image"]=""
                                if "pitch" not in fields:
                                    data["pitch"]=""
                            if data["example"]!=before.example:
                                data["example_audio"]=""
                                data["image"]=""
                                for f in ("example_es","example_en"):
                                    if f not in fields:
                                        data[f]=""
                        elif uid.startswith("new-") and uid not in current:
                            data={"id":uid,**fields}
                        else:
                            raise ValueError("Unit does not belong to task: "+uid)
                        data["issues"]=[]
                        data["sources"]=sorted(set(data.get("sources",[])+["JAS:AI linguistic enrichment"]))
                        u=Unit.model_validate(data)
                        revised[uid]=u
                    # For conflict review the AI can explicitly keep an unchanged
                    # complete unit by returning its ID alone.
                    for uid in allowed-set(removals)-revised.keys():
                        if task["type"]=="resolve":
                            raise ValueError("Unaccounted conflict member: "+uid)
                        revised[uid]=current[uid][0]
                    for u in revised.values():
                        problems=u.problems()+u.issues
                        if problems:
                            raise ValueError(f"{tid}/{u.id}: {problems}")
                    if not revised and not removals:
                        raise ValueError("Empty result: "+tid)
                    old_sources={s for uid in removals for s in current[uid][0].sources}
                    if revised and old_sources:
                        survivor=next(iter(revised.values()))
                        survivor.sources=sorted(set(survivor.sources)|old_sources)
                    # All units in this group are explicitly reviewed, so no
                    # repeated conflict task merely because several senses remain.
                    removed_ids.update(removals)
                    edited_ids.update(revised)
                    for uid in removals:
                        self.db.execute("DELETE FROM units WHERE id=?",(uid,))
                        current.pop(uid)
                    for u in revised.values():
                        self.put(u,family,True)
                        current[u.id]=(u,family,True)
                    self.db.execute("INSERT INTO imports VALUES(?,?)",(tid,signature))
                    applied[tid]=signature
                    n+=1
            # Refuse ambiguous recognition prompts across groups before committing.
            seen={}
            for u,_,_ in current.values():
                if set(u.prerequisites)&removed_ids:
                    raise ValueError("Removed prerequisite still referenced by "+u.id)
                if u.kind in LEXICAL:
                    k=cue(u)
                    if k in seen and (u.id in edited_ids or seen[k] in edited_ids):
                        raise ValueError("Result leaves duplicate recognition cue: "+u.id)
                    seen[k]=u.id
        return n

    def pending(self,root,batch_size=200):
        pending_dir=root/"enrichment/pending"
        pending_dir.mkdir(parents=True,exist_ok=True)
        tasks=tasks_for(self.rows())
        names=set()
        for i in range(0,len(tasks),batch_size):
            name=f"batch-{i//batch_size+1:03}.jsonl"
            dump_jsonl(pending_dir/name,(t[0] for t in tasks[i:i+batch_size]))
            names.add(name)
        for p in pending_dir.glob("batch-*.jsonl"):
            if p.name not in names:
                p.unlink()
        return len(tasks),sum(len(t[0]["units"]) for t in tasks)

    def ready(self):
        return validate_units([u for u,_,_ in self.rows()])
