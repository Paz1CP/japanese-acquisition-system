from __future__ import annotations

import json
import shutil
import tempfile
from collections import Counter
from pathlib import Path

from .model import LEVELS,MODULES,digest,sha_file
from .media import asset
from .render import specs,model_name,make_fields

def decks(root):
    names=[root,root+"::05. Immersion"]
    for i,l in enumerate(LEVELS,1):
        prefix=root+"::"+l
        names.append(prefix)
        if i==1:
            names.extend([prefix+"::01. Grammar Engine",prefix+"::02. Essential Vocabulary",prefix+"::03. Essential Expressions"])
            names.extend(prefix+"::01. Grammar Engine::"+m for m in MODULES)
        else:
            names.extend(prefix+"::"+m for m in ("01. Grammar","02. Vocabulary","03. Expressions"))
    return names

def config_decks(col,cfg):
    study=cfg["study"]
    root=cfg["project"]["deck_root"]
    # Separate locked presets: later levels keep reviews enabled and new limit zero.
    def preset(name,limit):
        c=col.decks.add_config(name)
        c["new"]["perDay"]=limit
        c["new"]["delays"]=[1,10]
        c["new"]["order"]=0
        c["new"]["bury"]=True
        c["rev"]["perDay"]=study["review_per_day"]
        c["rev"]["maxIvl"]=study["maximum_interval"]
        c["rev"]["bury"]=True
        c["lapse"]["delays"]=[10]
        c["lapse"]["leechAction"]=1
        c["desiredRetention"]=study["desired_retention"]
        c["newGatherPriority"]=1
        c["newSortOrder"]=1
        c["buryInterdayLearning"]=True
        c["autoplay"]=True
        c["replayq"]=False
        col.decks.update_config(c)
        return c["id"]
    active=preset("JAS - Active",study["new_per_day"])
    locked={l:preset("JAS - "+l,0) for l in LEVELS[1:]}
    locked["05. Immersion"]=preset("JAS - Immersion",study.get("immersion_new_per_day",10))
    grammar=preset("JAS - Foundation Grammar",25)
    vocabulary=preset("JAS - Foundation Vocabulary",65)
    expression=preset("JAS - Foundation Expressions",10)
    for name in decks(root):
        did=col.decks.id(name)
        d=col.decks.get(did)
        parts=name.split("::")
        conf=active
        if len(parts)>1 and parts[1] in locked:
            conf=locked[parts[1]]
        elif len(parts)>2 and parts[1]==LEVELS[0]:
            if parts[2]=="01. Grammar Engine":
                conf=grammar
            elif parts[2]=="02. Essential Vocabulary":
                conf=vocabulary
            elif parts[2]=="03. Essential Expressions":
                conf=expression
        col.decks.set_config_id_for_deck_dict(d,conf)
    col.set_config("fsrs",True)
    col.set_config("applyAllParentLimits",True)
    col.set_config("newCardsIgnoreReviewLimit",False)

def create_schema(col,root,cfg):
    for name,(fields,templates,css) in specs(root).items():
        model=col.models.new(name)
        for field in fields:
            col.models.add_field(model,col.models.new_field(field))
        for template,front,back in templates:
            t=col.models.new_template(template)
            t["qfmt"]=front
            t["afmt"]=back
            col.models.add_template(model,t)
        model["css"]=css
        col.models.add(model)
    config_decks(col,cfg)

def seed_path(root,cfg,work):
    from anki.collection import Collection
    signature=digest({"templates":specs(root),"study":cfg["study"],"deck_root":cfg["project"]["deck_root"]})
    folder=work/"schema"/signature[:20]
    folder.mkdir(parents=True,exist_ok=True)
    seed=folder/"collection.anki2"
    ready=folder/"ready"
    if not ready.exists():
        for p in folder.glob("collection.anki2*"):
            p.unlink()
        col=Collection(str(seed))
        try:
            create_schema(col,root,cfg)
        finally:
            col.close()
        ready.touch()
    return seed

def verify_collection(db,expected,root):
    from anki.collection import Collection
    col=Collection(str(db))
    try:
        count=col.db.scalar("select count(*) from notes")
        cards=col.db.scalar("select count(*) from cards")
        if count!=len(expected) or cards!=len(expected):
            raise ValueError(f"Unexpected note/card count: {count}/{cards} expected {len(expected)}")
        actual=set(col.db.list("select guid from notes"))
        if actual!={u.id for u in expected}:
            raise ValueError("GUID round trip mismatch")
        names={d.name for d in col.decks.all_names_and_ids()}
        if not set(decks(root)).issubset(names):
            raise ValueError("Missing curriculum decks")
        if col.find_notes('deck:"'+root+'::05. Immersion"'):
            raise ValueError("Immersion must be empty")
        if not col.get_config("fsrs"):
            raise ValueError("FSRS not enabled in clean collection")
        media=Path(col.media.dir())
        for n in {a for u in expected for a in (u.audio,u.example_audio,u.image) if a}:
            if not (media/n).is_file():
                raise FileNotFoundError("Missing exported media: "+n)
        # No progress is carried over from old notes.
        if col.db.scalar("select count(*) from revlog")!=0:
            raise ValueError("Unexpected review history")
        return {"notes":count,"cards":cards,"decks":len(names),"fsrs":True}
    finally:
        col.close()

def build(root,cfg,work,units,*,tts_provenance=None):
    from anki.collection import Collection,DeckIdLimit,ExportAnkiPackageOptions
    from anki._backend import RustBackend
    from anki.import_export_pb2 import ImportAnkiPackageRequest,ImportAnkiPackageOptions
    root_deck=cfg["project"]["deck_root"]
    seed=seed_path(root,cfg,work)
    store=work/"media"
    with tempfile.TemporaryDirectory(prefix="release-",dir=work) as temp:
        tmp=Path(temp)
        stage=tmp/"stage"
        stage.mkdir()
        db=stage/"collection.anki2"
        shutil.copyfile(seed,db)
        col=Collection(str(db))
        closed=False
        try:
            if tts_provenance:
                credits = sorted({entry["voice"]["credit"] for entry in tts_provenance.values()})
                deck = col.decks.get(col.decks.id(root_deck))
                deck["desc"] = "<br>".join(filter(None, [deck["desc"], *credits]))
                col.decks.update_dict(deck)
            media=Path(col.media.dir())
            media.mkdir(exist_ok=True)
            for name in sorted({a for u in units for a in (u.audio,u.example_audio,u.image) if a}):
                shutil.copyfile(asset(store,name),media/name)
            for i,u in enumerate(units,1):
                m=col.models.by_name(model_name(u))
                note=col.new_note(m)
                note.guid=u.id
                fields=make_fields(u,i)
                for key in note.keys():
                    note[key]=fields.get(key,"")
                note.tags=["JAS","JAS::"+u.kind,"JAS::Level"+str(u.level)]
                col.add_note(note,col.decks.id(u.deck(root_deck)))
                if i%500==0:
                    print(f"Anki {i}/{len(units)}",flush=True)
            actual=col.db.scalar("select count(*) from cards")
            if actual!=len(units):
                raise ValueError(f"Card generation mismatch: {actual} != {len(units)}")
            apkg=tmp/"Japanese.apkg"
            col.export_anki_package(out_path=str(apkg),options=ExportAnkiPackageOptions(
                with_scheduling=False,with_deck_configs=True,with_media=True,legacy=False),
                limit=DeckIdLimit(col.decks.id(root_deck)))
            colpkg=tmp/"Japanese.colpkg"
            col.export_collection_package(out_path=str(colpkg),include_media=True,legacy=False)
            closed=True
        finally:
            if not closed:
                col.close()
        # Acceptance test on restored output, never on the daily collection.
        restored=tmp/"restore"
        restored.mkdir()
        restored_db=restored/"collection.anki2"
        RustBackend().import_collection_package(col_path=str(restored_db),backup_path=str(colpkg),
            media_folder=str(restored/"collection.media"),media_db=str(restored/"collection.media.db2"))
        report=verify_collection(restored_db,units,root_deck)
        # Also test add-only package and check it does not create duplicates on reimport.
        check=tmp/"apkg-check"
        check.mkdir()
        c=Collection(str(check/"collection.anki2"))
        try:
            req=ImportAnkiPackageRequest(package_path=str(apkg),options=ImportAnkiPackageOptions(
                with_scheduling=False,with_deck_configs=True))
            c.import_anki_package(req)
            c.import_anki_package(req)
            if c.db.scalar("select count(*) from notes")!=len(units) or c.db.scalar("select count(*) from cards")!=len(units):
                raise ValueError("APKG round-trip/reimport count mismatch")
        finally:
            c.close()
        report.update({"levels":dict(Counter(str(u.level) for u in units)),
            "kinds":dict(Counter(u.kind for u in units)),"apkg_sha256":sha_file(apkg),
            "colpkg_sha256":sha_file(colpkg),"images":sum(bool(u.image) for u in units)})
        report["tts_provenance"] = tts_provenance or {}
        dist=root/"dist"
        dist.mkdir(exist_ok=True)
        for p in (apkg,colpkg):
            part=dist/(p.name+".tmp")
            shutil.copyfile(p,part)
            part.replace(dist/p.name)
        (dist/"build-report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
        print(f"RELEASE: {dist/'Japanese.colpkg'} ({len(units)} cards)",flush=True)
        return report
