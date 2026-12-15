from __future__ import annotations
import json
import sqlite3
import sys
import tomllib
from pathlib import Path

from .model import Unit,validate_units,sha_file,digest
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
        print("Review snapshot is in review/. No changes to your Anki.",flush=True)
        return 0
    units=reviewed(root,cfg)
    if units is None:
        print("Semantic curation is incomplete. Export is blocked until all candidate decisions are approved.",flush=True)
        return 0
    base=work/"curriculum.sqlite"
    if not base.is_file():
        raise RuntimeError("Missing local extraction cache .work/curriculum.sqlite. Keep the initial workspace.")
    with sqlite3.connect(base) as conn:
        original=[Unit.model_validate_json(r[0]) for r in conn.execute("SELECT payload FROM units ORDER BY rowid")]
    snapshot=json.loads(manifest.read_text(encoding="utf-8"))
    if digest([u.model_dump() for u in original])!=snapshot["candidate_digest"]:
        raise ValueError("Local extraction cache does not match the review snapshot.")
    from .curation import curate_release
    units,curation_report=curate_release(root,work,units,cfg)
    approval=json.loads((root/"review/approval.json").read_text(encoding="utf-8"))
    if approval.get("mode")=="curated_release_v1":
        from .coverage import load_decisions, verify_decisions
        decisions=load_decisions(root/"review",original)
        coverage=verify_decisions(original,units,decisions)
        print("Complete candidate coverage:",json.dumps(coverage,ensure_ascii=False),flush=True)
    ordered=validate_units(units)
    if curation_report:
        db_store(work/"curation-decisions.sqlite",units)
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
