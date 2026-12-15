from __future__ import annotations
import json
import sqlite3
import sys
import tomllib
from pathlib import Path

from .coverage import materialize_release
from .bulk import prepare_bulk, snapshot
from .model import Unit,validate_units,digest
from .prepare import prepare,reviewed,db_store
from .media import Voicevox,complete_media
from .export import build

def main():
    root=Path(__file__).resolve().parent.parent
    with (root/"config.toml").open("rb") as f:
        cfg=tomllib.load(f)
    work=root/".work"
    work.mkdir(exist_ok=True)
    manifest=root/"review/manifest.json"
    if not manifest.exists():
        prepare(root,cfg,work)
    approval_path=root/"review/approval.json"
    approval=json.loads(approval_path.read_text(encoding="utf-8")) if approval_path.exists() else {}
    if approval.get("approved") is not True:
        if (root/"review/bulk/patches").is_dir():
            from .semantic import apply_semantic_review
            apply_semantic_review(root,work)
        else:
            prepare_bulk(root,work,cfg)
        return 0
    if reviewed(root,cfg) is None:
        raise ValueError("Final semantic approval is missing")
    original,_=snapshot(root)
    # Source text comes from the immutable Git snapshot; existing local media
    # is validated by content hash during final synthesis/export.
    base=work/"curriculum.sqlite"
    if base.is_file():
        with sqlite3.connect(base) as conn:
            cached=[Unit.model_validate_json(r[0]) for r in conn.execute("SELECT payload FROM units ORDER BY rowid")]
        if digest([u.model_dump() for u in cached])!=digest([u.model_dump() for u in original]):
            raise ValueError("Local extraction cache does not match the review snapshot.")
    else:
        from .sources import input_packages, extract_collection
        for package in input_packages(root):
            extract_collection(package,work,cfg["project"]["source_decks"],work/"media")
    approval=json.loads((root/"review/approval.json").read_text(encoding="utf-8"))
    units,coverage=materialize_release(root/"review",original,approval["authored_unit_ids"])
    print("Complete candidate coverage:",json.dumps(coverage,ensure_ascii=False),flush=True)
    ordered=validate_units(units)
    tts=Voicevox(cfg["voicevox"],work/"media",work/"tts")
    complete_media(ordered,original,work/"media",tts)
    db_store(work/"approved.sqlite",ordered)
    build(root,cfg,work,ordered,tts_provenance=tts.provenance)
    return 0

if __name__=="__main__":
    try:
        sys.exit(main())
    except Exception as e:
        print(f"JAS: {type(e).__name__}: {e}",file=sys.stderr,flush=True)
        raise
