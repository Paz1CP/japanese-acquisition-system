from __future__ import annotations
import sys
import tomllib
from pathlib import Path
from .catalog import Catalog
from .media import Voicevox,complete_media
from .export import build

def main():
    root=Path(__file__).resolve().parent.parent
    with (root/"config.toml").open("rb") as f:
        cfg=tomllib.load(f)
    work=root/".work"
    work.mkdir(exist_ok=True)
    catalog=Catalog(root/"data/catalog.sqlite")
    try:
        catalog.prepare(root,work,cfg)
        applied=catalog.import_results(root)
        tasks,units=catalog.pending(root,cfg["project"]["batch_size"])
        print(f"Imported {applied} AI results. Pending: {tasks} tasks / {units} units.",flush=True)
        if tasks:
            print("PENDING: share enrichment/pending/batch-*.jsonl for linguistic enrichment.",flush=True)
            print("Put the returned JSONL files in enrichment/completed/ and run build.ps1 again.",flush=True)
            print('Single-unit output: {"id":"task-ID","set":{"es":"...","example_es":"..."}}',flush=True)
            print('Conflict output: {"id":"task-ID","units":[{"id":"retained-unit-ID","es":"..."}],"remove":["merged-unit-ID"],"reason":"..."}',flush=True)
            print("No audio synthesis or new Anki packages produced.",flush=True)
            return 0
        ordered=catalog.ready()
        # A completed catalogue is the sole source of linguistic content.
        # Raw-media references are retained separately only for exact cue reuse.
        original=catalog.media_units()+[u.model_copy(deep=True) for u in ordered]
        tts=Voicevox(cfg["voicevox"],work/"media",work/"tts")
        complete_media(ordered,original,work/"media",tts)
        build(root,cfg,work,ordered,tts_provenance=tts.provenance)
        return 0
    finally:
        catalog.close()

if __name__=="__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"JAS: {type(exc).__name__}: {exc}",file=sys.stderr,flush=True)
        sys.exit(1)
