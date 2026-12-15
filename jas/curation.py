from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from .model import Unit, kana, nfc, is_reading, plain, stable_id, read_jsonl, sha_file
from .sources import download, extract_collection, pos_label

KAISHI_URL = "https://github.com/Dogi5/Kaishi-ESP/releases/download/v1.0.1/Kaishi.1.5k.Espanol.apkg"
KAISHI_SOURCE = "Kaishi ESP v1.0.1: https://github.com/Dogi5/Kaishi-ESP"
EDITOR = "JAS:curación semántica original"
RARE = {"arch", "obs", "rare", "obsc", "hist", "chn", "ok", "oK", "ik", "iK"}
SKIP_POS = {"prt", "aux", "aux-v", "aux-adj", "pref", "suf", "n-pr", "ctr", "cop"}
EXPR_ALIAS = {"たしかに": "確かに"}
GRAMMAR_ONLY = {"とはいえ", "だけ"}
PUNCT = "。．.!！?？"

def normalized(s):
    return unicodedata.normalize("NFKC", plain(s or "")).strip()

def sentence_key(s):
    return re.sub(r"\s+", "", normalized(s)).rstrip(PUNCT)

def lexical_key(u):
    return (nfc(u.word), kana(u.reading))

def prompt_key(u):
    return (nfc(u.word), kana(u.reading), nfc(u.context))

def authored_key(u):
    return (nfc(EXPR_ALIAS.get(u.word, u.word)), kana(u.reading))

def git_blob_sha(path):
    raw = Path(path).read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()

def dictionary_candidates(u, lang):
    return [c for c in u.candidates if c.get("kind") == "dictionary_" + lang and c.get("gloss")]

def entry_family(u):
    entries = {str(c["entry"]) for c in dictionary_candidates(u, "en") if c.get("entry")}
    if len(entries) == 1 and u.reading:
        return (next(iter(entries)), kana(u.reading))
    return None

def common_pos(u):
    if u.pos.strip():
        return u.pos
    cs = dictionary_candidates(u, "en")
    code_sets = [set(x.strip() for x in c.get("pos", "").split(",") if x.strip()) for c in cs]
    if not code_sets:
        return ""
    common = set.intersection(*code_sets)
    ordered = [x.strip() for x in cs[0].get("pos", "").split(",") if x.strip() in common]
    return pos_label(", ".join(ordered)) if ordered else ""

def mono_pair(u):
    en, es = dictionary_candidates(u, "en"), dictionary_candidates(u, "es")
    if len(en) != 1 or len(es) != 1:
        return None
    a, b = en[0], es[0]
    if not a.get("entry") or a.get("entry") != b.get("entry"):
        return None
    pa = {x.strip() for x in a.get("pos", "").split(",") if x.strip()}
    pb = {x.strip() for x in b.get("pos", "").split(",") if x.strip()}
    if not pa or not pb or not (pa & pb) or pa & SKIP_POS:
        return None
    if set(a.get("misc", []) or []) & RARE or set(b.get("misc", []) or []) & RARE:
        return None
    if len(a["gloss"]) > 135 or len(b["gloss"]) > 135:
        return None
    return a, b

def media_priority(u):
    return (not bool(u.audio), not bool(u.example_audio), not bool(u.image),
            not any("Kaishi" in s for s in u.sources), u.rank, u.id)

def is_deck(u):
    return any(s.startswith("deck:") for s in u.sources)

def is_kaishi(u):
    return any(s.startswith("deck:") and "kaishi" in s.casefold() for s in u.sources)

def clear_example_media(u):
    u.example_audio = ""
    u.image = ""

def exact_spanish_index(rows):
    idx = defaultdict(list)
    for u in rows:
        es = plain(u.es or u.en)
        example_es = plain(u.example_es or u.example_en)
        if not (u.word and u.example and es and example_es):
            continue
        idx[(nfc(u.word), sentence_key(u.example))].append((u, es, example_es))
    return idx

def exact_spanish_match(u, idx):
    matches = idx.get((nfc(u.word), sentence_key(u.example)), [])
    matches = [(v, es, sentence_es) for v, es, sentence_es in matches
               if not u.reading or not v.reading or kana(u.reading) == kana(v.reading)]
    # Duplicate entries are safe only if their Spanish meaning and translation agree.
    if len({(es, sentence_es) for _, es, sentence_es in matches}) != 1:
        return None
    return matches[0] if matches else None

def load_kaishi_es(root, work, cfg):
    # The public translation is acquired locally; the source package and its media
    # never enter the Git repository. A local cached copy also works offline.
    p = work / "supplemental" / "Kaishi.1.5k.Espanol-v1.0.1.apkg"
    download(KAISHI_URL, p)
    rows = extract_collection(p, work, ["Kaishi"], work / "media")
    idx = exact_spanish_index(rows)
    if len(idx) < 900:
        raise ValueError(f"Unexpected Kaishi ESP mapping: {len(idx)} bilingual sentence pairs")
    return rows, idx, sha_file(p)

def tokenizer():
    from sudachipy import dictionary, tokenizer as modes
    tok = dictionary.Dictionary().create()
    cache = {}
    def contains(sentence, word, reading):
        if sentence not in cache:
            cache[sentence] = {
                (nfc(t.dictionary_form()), kana(t.reading_form()))
                for t in tok.tokenize(sentence, modes.Tokenizer.SplitMode.C)
            }
        if (nfc(word), kana(reading)) in cache[sentence]:
            return True
        # Fixed multi-word expressions can be split by the tokenizer.
        return len(word) >= 4 and word in sentence and any(c in word for c in ("を","に","が","と","の","て","で"))
    return contains

def best_manual_source(row, index):
    choices = list(index.get((nfc(row["word"]), kana(row["reading"])), []))
    same = [u for u in choices if sentence_key(u.example) == sentence_key(row["example"])]
    return min(same, key=media_priority) if same else (min(choices, key=media_priority) if choices else None)

def materialize_manual(row, index, used_ids):
    base = best_manual_source(row, index)
    exact_sentence = bool(base and sentence_key(base.example) == sentence_key(row["example"]))
    uid = base.id if base and base.id not in used_ids else "sv-" + stable_id(
        row["word"], row["reading"], row.get("context", ""), row["es"])
    data = dict(row)
    data.update(id=uid, kind="vocabulary", status="accept", issues=[], sources=[EDITOR])
    if base:
        data["rank"] = base.rank
        # Polysemous prompts with distinct contexts do not inherit an unrelated
        # recording unless the source sentence is aligned.
        if exact_sentence or not row.get("context"):
            data["audio"] = base.audio
        if exact_sentence:
            data["example"] = base.example
            data["example_audio"] = base.example_audio
            data["image"] = base.image
        if data.get("audio") or data.get("example_audio") or data.get("image"):
            data["sources"] = sorted(set(data["sources"] + base.sources))
    return Unit.model_validate(data)

def candidate_from_kaishi(u, match, contains):
    v, es, ex_es = match
    reading = u.reading or v.reading
    pos = common_pos(u)
    if not is_reading(reading) or not pos or not u.en or not u.example:
        return None
    if len(es) > 160 or len(u.en) > 160 or not ex_es:
        return None
    # Translation deck has a pre-curated contextual example. Match its complete
    # Japanese sentence rather than aligning separate dictionary sense arrays.
    out = u.model_copy(deep=True)
    out.reading = reading
    out.es = es
    out.example_es = ex_es
    out.pos = pos
    out.status = "accept"
    out.issues = []
    out.sources = sorted(set(out.sources + [KAISHI_SOURCE]))
    if out.problems():
        return None
    return out

def candidate_from_mono(u, contains):
    pair = mono_pair(u)
    if not pair or not is_reading(u.reading):
        return None
    a, b = pair
    # A uk-tagged form is usually kana; exclude its automatically generated
    # kanji variants unless a trusted deck explicitly chose this spelling.
    if "uk" in (a.get("misc") or []) and not is_deck(u) and not is_reading(u.word):
        return None
    if len(u.word) == 1 and is_reading(u.word):
        return None
    ex = []
    if u.example and u.example_es:
        ex.append((u.example, u.example_es, u.example_en, "", True))
    for x in u.candidates:
        if x.get("kind") == "alternative_example" and x.get("example") and x.get("example_es"):
            ex.append((x["example"], x["example_es"], x.get("example_en", ""), x.get("source", ""), False))
    good = [x for x in ex if len(x[0]) <= 65 and len(x[1]) <= 240 and
            contains(x[0], u.word, u.reading)]
    if not good:
        return None
    # Prefer original verified audio/image if the actual sentence is retained.
    ja, es, en, source, same = min(good, key=lambda x: (not x[4], len(x[0]), x[0]))
    out = u.model_copy(deep=True)
    out.es = b["gloss"]
    out.en = a["gloss"]
    out.pos = pos_label(a["pos"])
    out.example = ja
    out.example_es = es
    out.example_en = en
    if not same:
        clear_example_media(out)
    if source:
        out.sources.append(source)
    out.status = "accept"
    out.issues = []
    out.sources = sorted(set(out.sources))
    if out.problems():
        return None
    return out

def curate_release(root, work, units, cfg):
    review = root / "review"
    approval = json.loads((review / "approval.json").read_text(encoding="utf-8"))
    if approval.get("mode") != "curated_release_v1":
        return units, {}
    for name, expected in approval["curated_files"].items():
        if Path(name).name != name or git_blob_sha(review / name) != expected:
            raise ValueError(f"Curated content changed after approval: {name}")
    # Source candidates are not overwritten. Every unselected record remains
    # explicitly deferred in the local decision dataset, with original issues.
    by_id = {u.id: u.model_copy(deep=True) for u in units}
    index = defaultdict(list)
    for u in units:
        if u.kind == "vocabulary":
            index[lexical_key(u)].append(u)
        by_id[u.id].status = "defer"
    selected = {}
    selected_prompts = set()
    reserved_lexical = set()
    reserved_families = set()
    origin = Counter()
    def family_reserve(u):
        for base in index.get(lexical_key(u), []):
            family = entry_family(base)
            if family:
                reserved_families.add(family)
    def accept(u, origin_name, authored=False):
        if u.id in selected:
            return False
        if u.kind in {"vocabulary", "expression"}:
            if prompt_key(u) in selected_prompts:
                return False
            key = authored_key(u)
            if not authored and key in reserved_lexical:
                return False
            selected_prompts.add(prompt_key(u))
            reserved_lexical.add(key)
            family_reserve(u)
        if u.problems() or u.issues:
            raise ValueError(f"Invalid selected unit {u.id} {u.word}: {u.problems()+u.issues}")
        selected[u.id] = u
        by_id[u.id] = u
        origin[origin_name] += 1
        return True
    # Keep curated grammar, independent of frequency-table noise.
    for u in units:
        if u.kind in {"interpretation", "transformation", "expression"} and u.status == "accept":
            copy = u.model_copy(deep=True)
            if copy.kind == "expression" and copy.word == "どうも":
                copy.word = "どうもありがとう"
                copy.reading = "どうもありがとう"
                copy.context = ""
            accept(copy, "existing_curated", True)
    for row in read_jsonl(review / "curated-grammar.jsonl"):
        u = Unit.model_validate(row)
        if u.id == "gx-omission":
            u.prompt = "¿Por qué no aparece 私 antes de 行く?"
            u.answer = "El sujeto se sobreentiende por el contexto"
        accept(u, "sensei_grammar", True)
    # Existing expressions are authoritative for alternate spellings; とはいえ
    # already has a dedicated grammar card and is not duplicated here.
    for row in read_jsonl(review / "curated-expressions.jsonl"):
        u = Unit.model_validate(row)
        if authored_key(u) in reserved_lexical or u.word in GRAMMAR_ONLY:
            continue
        accept(u, "sensei_expression", True)
    for i, row in enumerate(read_jsonl(review / "curated-vocabulary.jsonl"), 1):
        if row["word"] in GRAMMAR_ONLY:
            continue
        row = dict(row, order=100+i*12)
        u = materialize_manual(row, index, set(selected))
        accept(u, "sensei_vocabulary", True)
    # Use a licensed/publicly provided, human-translated beginner deck as the
    # bulk bilingual base. No LLM calls or first-sense guessing.
    _, es_idx, es_hash = load_kaishi_es(root, work, cfg)
    contains = tokenizer()
    kaishi = sorted((u for u in units if u.kind=="vocabulary" and is_kaishi(u)),
                   key=lambda u:(u.rank, media_priority(u)))
    kaishi_matched = 0
    for u in kaishi:
        if u.id in selected or authored_key(u) in reserved_lexical:
            continue
        match = exact_spanish_match(u, es_idx)
        if not match:
            continue
        kaishi_matched += 1
        v = candidate_from_kaishi(u, match, contains)
        if v is None:
            continue
        family = entry_family(u)
        if family and family in reserved_families:
            continue
        # Kaishi is explicitly a foundation resource, not a rank-only deck.
        v.level = 1
        v.order = 5000 + min(u.rank, 1000000)
        accept(v, "kaishi_exact_bilingual")
    # Remaining corpus records: only one bilingual sense, compatible POS, and
    # actual contextual occurrence. Preserve all ambiguous/incomplete records.
    candidates = []
    for u in units:
        if u.kind!="vocabulary" or u.id in selected or authored_key(u) in reserved_lexical:
            continue
        if u.rank == 999999 and not is_deck(u):
            continue
        v = candidate_from_mono(u, contains)
        if v:
            candidates.append((u,v))
    candidates.sort(key=lambda p:(not is_deck(p[0]),p[0].rank,media_priority(p[0])))
    for old,u in candidates:
        key = authored_key(u)
        family = entry_family(old)
        if key in reserved_lexical or (family and family in reserved_families):
            continue
        # Retain the original tier for corpus vocabulary; all levels have
        # separate explicitly authored material and no artificially filled quotas.
        u.order = 10000 + min(u.rank,1000000)
        accept(u,"single_sense_bilingual")
    # Foundation's lexical budget applies to lexical units, not its separate
    # grammar and expression modules. Explicitly authored essentials stay first.
    foundational = sorted((u for u in selected.values() if u.kind=="vocabulary" and u.level==1),
                          key=lambda u:(u.order,u.rank,u.id))
    limit = cfg["project"]["foundation_limit"]
    for u in foundational[limit:]:
        u.level = 2
        u.order += 10000
    # No approval is fabricated for the deferred rows.
    report = {
        "scope": "selected_curated_release",
        "source_candidates": len(units),
        "selected": len(selected),
        "deferred_original": sum(u.status == "defer" for u in by_id.values()),
        "origin": dict(origin),
        "levels": {str(n): dict(Counter(u.kind for u in selected.values() if u.level==n))
                   for n in range(1,5)},
        "kaishi_es_sha256": es_hash,
        "kaishi_exact_matches_considered": kaishi_matched,
        "not_individually_reviewed": origin.get("single_sense_bilingual",0),
    }
    print("Curated release:", json.dumps(report,ensure_ascii=False), flush=True)
    (work / "curation-report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    # Keep data with an auditable status, including deferred candidates.
    return list(by_id.values()), report
