from __future__ import annotations

from collections import Counter
from pathlib import Path

from .model import Unit, kana, read_jsonl

DISPOSITIONS = {"accept", "merge", "exclude"}
EXCLUSION_REASONS = {
    "obsolete_or_rare_variant", "out_of_scope_proper_name",
    "nonlexical_fragment", "erroneous_source_record",
    "specialist_low_utility", "redundant_inflection",
}

def decision_targets(row: dict) -> list[str]:
    return row.get("target_ids", [row["target_id"]] if "target_id" in row else [])


def load_decisions(review: Path, original: list[Unit], *, require_complete=True) -> dict[str, dict]:
    """An explicit decision for every source record; missing data is not a decision."""
    path = review / "candidate-decisions.jsonl"
    if not path.is_file():
        raise ValueError("Full curation requires review/candidate-decisions.jsonl")
    original_ids = {u.id for u in original}
    decisions = {}
    for row in read_jsonl(path):
        uid = row.get("candidate_id")
        disposition = row.get("disposition")
        if uid not in original_ids or uid in decisions:
            raise ValueError(f"Unexpected or duplicate candidate decision: {uid}")
        if disposition not in DISPOSITIONS:
            raise ValueError(f"Unresolved candidate: {uid}")
        reason = row.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"Missing semantic decision rationale: {uid}")
        if "target_id" in row and "target_ids" in row:
            raise ValueError(f"Conflicting destination fields: {uid}")
        targets = decision_targets(row)
        if (not isinstance(targets, list) or
                any(not isinstance(target, str) or not target.strip() for target in targets) or
                len(set(targets)) != len(targets)):
            raise ValueError(f"Invalid or duplicate replacement learning units: {uid}")
        if disposition == "exclude":
            if row.get("reason_code") not in EXCLUSION_REASONS:
                raise ValueError(f"Invalid exclusion rationale: {uid}")
            if targets:
                raise ValueError(f"Excluded candidate has a replacement: {uid}")
        elif not targets:
            raise ValueError(f"Missing replacement learning unit: {uid}")
        decisions[uid] = row
    missing = original_ids - decisions.keys()
    if missing and require_complete:
        raise ValueError(f"Full curation incomplete: {len(missing)} source decisions missing")
    return decisions

def verify_decisions(original: list[Unit], result: list[Unit], decisions: dict[str, dict]) -> dict:
    by_id = {u.id: u for u in result}
    selected = {u.id for u in result if u.status == "accept"}
    counts = Counter()
    for u in original:
        row = decisions.get(u.id)
        if row is None:
            continue
        action = row["disposition"]
        targets = decision_targets(row)
        if action == "exclude":
            if u.id in selected:
                raise ValueError(f"Excluded source is still exported: {u.id}")
        else:
            for target in targets:
                if target not in selected:
                    raise ValueError(f"Decision references unavailable learning unit: {u.id} -> {target}")
                dest = by_id[target]
                if u.reading and dest.reading and kana(u.reading) != kana(dest.reading):
                    reading_exception = row.get("reading_exception")
                    if not isinstance(reading_exception, str) or not reading_exception.strip():
                        raise ValueError(f"Changed reading needs an explanation: {u.id} -> {target}")
                exception = row.get("identity_exception")
                if kana(u.word) != kana(dest.word) or u.kind != dest.kind:
                    if not isinstance(exception, str) or not exception.strip():
                        raise ValueError(f"Changed lexical or grammatical identity needs an explanation: {u.id} -> {target}")
            if action == "merge" and (u.id in targets or u.id in selected):
                raise ValueError(f"Merged source is still exported separately: {u.id}")
            if action == "accept" and u.id not in targets and u.id in selected:
                raise ValueError(f"Replaced source is still exported separately: {u.id}")
        if u.id not in selected and u.id in by_id:
            by_id[u.id].status = "drop"
        counts[action] += 1
    return {"source_candidates": len(original), "decided": sum(counts.values()),
            "unresolved": len(original) - sum(counts.values()),
            "decisions": dict(counts), "selected": len(selected)}


def materialize_release(review: Path, original: list[Unit], authored_ids: list[str]):
    units = [Unit.model_validate(row) for row in read_jsonl(review / "learning-units.jsonl")]
    if any(u.status != "accept" for u in units):
        raise ValueError("The release dataset contains unpublished learning units")
    ids = {u.id for u in units}
    if len(ids) != len(units):
        raise ValueError("Duplicate learning-unit identity in the release dataset")
    decisions = load_decisions(review, original)
    coverage = verify_decisions(original, units, decisions)
    referenced = {target for row in decisions.values() for target in decision_targets(row)}
    if (not isinstance(authored_ids, list) or
            any(not isinstance(uid, str) or not uid for uid in authored_ids) or
            len(set(authored_ids)) != len(authored_ids) or set(authored_ids) != ids - referenced):
        raise ValueError("Published units without a source decision must be explicitly approved as authored")
    return units, coverage
