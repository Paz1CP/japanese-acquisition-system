"""Apply persisted semantic edits once, without re-extracting or invoking TTS."""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

from .bulk import snapshot
from .coverage import decision_targets, verify_decisions, DISPOSITIONS, EXCLUSION_REASONS
from .curation import git_blob_sha
from .model import Unit, kana, nfc, read_jsonl, dump_jsonl, validate_units


def apply_patch(u, patch):
    if u.word != patch["expect_word"] or u.example != patch["expect_example"]:
        raise ValueError("Stale semantic patch: " + u.id)
    values = patch["set"]
    allowed = {"word", "reading", "en", "es", "example", "example_es", "example_en",
               "pos", "context", "pattern", "collocations", "pitch", "intent",
               "register", "variant", "nuance", "prompt", "answer", "formula",
               "explanation", "conditions", "contrast", "exceptions", "target",
               "level", "module", "order", "prerequisites"}
    if set(values) - allowed:
        raise ValueError("Unexpected semantic patch field: " + u.id)
    old_word, old_reading, old_example = u.word, u.reading, u.example
    data = u.model_dump()
    data.update(values)
    if (data["word"], data["reading"]) != (old_word, old_reading):
        data["audio"] = ""
        data["pitch"] = ""
        data["image"] = ""
    if data["example"] != old_example:
        data["example_audio"] = ""
        data["image"] = ""
        if "example_en" not in values:
            data["example_en"] = ""
    data["sources"] = sorted(set(data["sources"] + ["JAS:curación semántica por lote"]))
    result = Unit.model_validate(data)
    result.issues = result.problems()
    result.status = "candidate" if result.issues else "accept"
    return result


def apply_semantic_review(root, work):
    original, manifest = snapshot(root)
    orig = {u.id: u for u in original}
    review = root / "review" / "bulk"
    report = json.loads((review / "report.json").read_text(encoding="utf-8"))
    if report["candidate_digest"] != manifest["candidate_digest"]:
        raise ValueError("Semantic review belongs to a different source snapshot")
    for name, expected in report["output_files"].items():
        if Path(name).name != name or git_blob_sha(review / name) != expected:
            raise ValueError("Bulk review snapshot changed: " + name)

    units = {u.id: u for u in map(Unit.model_validate, read_jsonl(review / "units.jsonl"))}
    original_readings = {u.id: u.reading for u in units.values()}
    decisions = {}
    for row in read_jsonl(review / "auto-decisions.jsonl"):
        if row["candidate_id"] in decisions:
            raise ValueError("Duplicate automatic decision")
        decisions[row["candidate_id"]] = row
    patches = review / "patches"
    paths = sorted(patches.glob("*.jsonl"))
    # All authored additions precede edits and explicit source decisions.
    for p in paths:
        if p.name.startswith("new-"):
            for row in read_jsonl(p):
                u = Unit.model_validate(row)
                if u.id in units:
                    raise ValueError("Duplicate authored unit " + u.id)
                if u.id in orig:
                    u.sources = sorted(set(u.sources + orig[u.id].sources))
                u.issues = u.problems()
                u.status = "candidate" if u.issues else "accept"
                units[u.id] = u
    patched = set()
    for p in paths:
        if p.name.startswith(("new-", "decisions-")) or p.name == "merges.jsonl":
            continue
        for row in read_jsonl(p):
            uid = row["id"]
            if uid not in units:
                raise ValueError("Patch target not found: " + uid)
            units[uid] = apply_patch(units[uid], row)
            patched.add(uid)
    for p in paths:
        if p.name.startswith("decisions-"):
            for row in read_jsonl(p):
                uid = row["candidate_id"]
                if uid in decisions:
                    raise ValueError("Duplicate source decision: " + uid)
                decisions[uid] = row

    aliases = {}
    if (patches / "merges.jsonl").exists():
        for row in read_jsonl(patches / "merges.jsonl"):
            a, b = row["from"], row["to"]
            if a in aliases or a not in units or b not in units or a == b:
                raise ValueError("Invalid unit consolidation")
            u, v = units[a], units[b]
            if v.status != "accept" or (nfc(u.word), kana(u.reading)) != (nfc(v.word), kana(v.reading)):
                raise ValueError("Incompatible merged recognition units: " + a)
            aliases[a] = (b, row["reason"])
            v.sources = sorted(set(v.sources + u.sources))
            units.pop(a)
    for a, (b, _) in aliases.items():
        if b in aliases:
            raise ValueError("Nested consolidation must be flattened: " + a)

    def redirect(row):
        row = dict(row)
        ts = decision_targets(row)
        dest = [aliases.get(t, (t, ""))[0] for t in ts]
        if dest != ts:
            row.pop("target_id", None)
            row["target_ids"] = list(dict.fromkeys(dest))
            row["reason"] += "; " + "; ".join(aliases[t][1] for t in ts if t in aliases)
            if row["disposition"] == "accept" and row["candidate_id"] not in dest:
                row["disposition"] = "merge"
        src = orig.get(row["candidate_id"])
        # The only automatic reading exception here is an explicitly corrected
        # compound reading field, e.g. よん・し, not a new semantic inference.
        if src and src.reading and "・" in src.reading:
            old = kana(src.reading).split("・")
            targets = [units[t] for t in dest if t in units]
            if targets and all(kana(t.reading) in old for t in targets):
                if any(kana(t.reading) != kana(src.reading) for t in targets):
                    row["reading_exception"] = ("Source listed alternative readings; the contextual "
                                                "learning objective uses one of the listed readings.")
        return row

    cues = defaultdict(list)
    for u in units.values():
        if u.status == "accept" and u.kind in {"vocabulary", "expression"}:
            cues[(nfc(u.word), kana(u.reading), nfc(u.context))].append(u.id)
    duplicates = [v for v in cues.values() if len(v) > 1]
    conflicts = {uid for v in duplicates for uid in v}
    promoted = 0
    for group in read_jsonl(review / "groups.jsonl"):
        for row in group["suggested_decisions"]:
            uid = row["candidate_id"]
            if uid in decisions:
                continue
            row = redirect(row)
            ts = decision_targets(row)
            if ts and all(t in units and units[t].status == "accept" and t not in conflicts for t in ts):
                decisions[uid] = row
                promoted += 1

    verified = {}
    invalid = []
    for uid, row in decisions.items():
        row = redirect(row)
        src = orig.get(uid)
        if src is None or row.get("disposition") not in DISPOSITIONS or not row.get("reason", "").strip():
            invalid.append({"candidate_id": uid, "error": "invalid decision schema or candidate"})
            continue
        ts = decision_targets(row)
        if row["disposition"] == "exclude":
            if ts or row.get("reason_code") not in EXCLUSION_REASONS:
                invalid.append({"candidate_id": uid, "error": "invalid exclusion"})
                continue
        elif not ts or len(ts) != len(set(ts)):
            invalid.append({"candidate_id": uid, "error": "missing or duplicate target"})
            continue
        if any(t not in units or units[t].status != "accept" or t in conflicts for t in ts):
            invalid.append({"candidate_id": uid, "error": "target unavailable or conflicting"})
            continue
        subset = [units[t] for t in set(ts + ([uid] if uid in units else []))]
        try:
            # Validate a small subset rather than rebuilding a global index
            # for each source record.
            verify_decisions([src], [u.model_copy(deep=True) for u in subset], {uid: row})
        except ValueError as e:
            invalid.append({"candidate_id": uid, "error": str(e)})
            continue
        verified[uid] = row

    selected = [u for u in units.values() if u.status == "accept"]
    global_error = ""
    try:
        validate_units(selected)
    except ValueError as e:
        global_error = str(e)
    pending = set(orig) - verified.keys()
    out = work / "semantic-review"
    dump_jsonl(out / "units.jsonl", (u.model_dump() for u in units.values()))
    dump_jsonl(out / "decisions.jsonl", (verified[k] for k in sorted(verified)))
    dump_jsonl(out / "pending.jsonl", (orig[k].model_dump() for k in sorted(pending)))
    dump_jsonl(out / "invalid-decisions.jsonl", invalid)
    counts = {"source_candidates": len(original), "verified_decisions": len(verified),
              "pending_source_records": len(pending), "staged_units": len(units),
              "complete_units": len(selected), "patched_units": len(patched),
              "promoted_suggestions": promoted, "invalid_decisions": len(invalid),
              "duplicate_prompts": len(duplicates), "decisions": dict(Counter(d["disposition"] for d in verified.values())),
              "global_validation_error": global_error, "approved": False}
    (out / "report.json").write_text(json.dumps(counts, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    print("Semantic review:", json.dumps(counts, ensure_ascii=False), flush=True)
    print("No production export or audio synthesis. Final approval is separate.", flush=True)
    return counts
