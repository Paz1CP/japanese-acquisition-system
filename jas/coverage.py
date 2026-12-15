from __future__ import annotations

from collections import Counter
from pathlib import Path

from .model import Unit, read_jsonl

DISPOSITIONS = {"accept", "merge", "exclude"}
EXCLUSION_REASONS = {
    "obsolete_or_rare_variant", "out_of_scope_proper_name",
    "nonlexical_fragment", "erroneous_source_record",
    "specialist_low_utility", "redundant_inflection",
}

def load_decisions(review: Path, original: list[Unit]) -> dict[str, dict]:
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
        if disposition == "exclude":
            if row.get("reason_code") not in EXCLUSION_REASONS:
                raise ValueError(f"Invalid exclusion rationale: {uid}")
            if row.get("target_id"):
                raise ValueError(f"Excluded candidate has a replacement: {uid}")
        elif not isinstance(row.get("target_id"), str) or not row["target_id"].strip():
            raise ValueError(f"Missing replacement learning unit: {uid}")
        decisions[uid] = row
    missing = original_ids - decisions.keys()
    if missing:
        raise ValueError(f"Full curation incomplete: {len(missing)} source decisions missing")
    return decisions

def verify_decisions(original: list[Unit], result: list[Unit], decisions: dict[str, dict]) -> dict:
    by_id = {u.id: u for u in result}
    selected = {u.id for u in result if u.status == "accept"}
    counts = Counter()
    for u in original:
        row = decisions[u.id]
        action = row["disposition"]
        target = row.get("target_id")
        if action == "exclude":
            if u.id in selected:
                raise ValueError(f"Excluded source is still exported: {u.id}")
        else:
            if target not in selected:
                raise ValueError(f"Decision references unavailable learning unit: {u.id} -> {target}")
            if action == "merge" and (target == u.id or u.id in selected):
                raise ValueError(f"Merged source is still exported separately: {u.id}")
            if action == "accept" and target != u.id and u.id in selected:
                raise ValueError(f"Replaced source is still exported separately: {u.id}")
        if u.id not in selected and u.id in by_id:
            by_id[u.id].status = "drop"
        counts[action] += 1
    return {"source_candidates": len(original), "decided": sum(counts.values()),
            "unresolved": 0, "decisions": dict(counts), "selected": len(selected)}
