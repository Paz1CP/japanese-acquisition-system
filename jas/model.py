from __future__ import annotations

import hashlib
import html
import json
import re
import unicodedata
from html.parser import HTMLParser
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

LEVELS = ("01. Foundation", "02. Core", "03. Fluency", "04. Mastery")
MODULES = ("01. Architecture", "02. Particles", "03. Verb Classes",
           "04. Conjugation", "05. Adjectives", "06. Modality",
           "07. Conditionals", "08. Voice", "09. Composition", "10. Register")
JP = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")
SOUND = re.compile(r"\[sound:([^\]\r\n]+)\]")
IMAGE = re.compile(r'<img\b[^>]*\bsrc\s*=\s*["\x27]([^"\x27]+)["\x27]', re.I)

class Plain(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip = 0
    def handle_starttag(self, tag, attrs):
        if tag in {"rt", "rp", "style", "script"}:
            self.skip += 1
        if tag in {"br", "p", "div", "li"}:
            self.parts.append(" ")
    def handle_endtag(self, tag):
        if tag in {"rt", "rp", "style", "script"}:
            self.skip = max(0, self.skip - 1)
    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)

def plain(value: str) -> str:
    p = Plain()
    p.feed(SOUND.sub("", value or ""))
    return " ".join("".join(p.parts).split())

def nfc(value: str) -> str:
    return unicodedata.normalize("NFC", value.strip())

def kana(value: str) -> str:
    value = unicodedata.normalize("NFKC", plain(value))
    return "".join(chr(ord(c) - 96) if "\u30a1" <= c <= "\u30f6" else c for c in value).strip()

def is_reading(value: str) -> bool:
    return bool(re.fullmatch(r"[\u3041-\u309f\u30a1-\u30ffー・]+", value))

def is_japanese_headword(word: str, reading: str, example: str) -> bool:
    if JP.search(word):
        return True
    # Some Japanese vocabulary is written as a Latin abbreviation, e.g. ＪＲ.
    abbreviation = unicodedata.normalize("NFKC", word)
    return bool(re.fullmatch(r"[A-Z][A-Z0-9]+", abbreviation)
                and is_reading(reading)
                and JP.search(example)
                and abbreviation in unicodedata.normalize("NFKC", example))

def stable_id(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:24]

def sha_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

def canonical_json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

def digest(obj) -> str:
    return hashlib.sha256(canonical_json(obj).encode()).hexdigest()

class Unit(BaseModel):
    model_config = ConfigDict(extra="forbid", serialize_by_alias=True)
    id: str
    kind: Literal["vocabulary", "expression", "interpretation", "transformation"] = "vocabulary"
    word: str
    reading: str = ""
    es: str = ""
    en: str = ""
    context: str = ""
    example: str = ""
    example_es: str = ""
    example_en: str = ""
    audio: str = ""
    example_audio: str = ""
    image: str = ""
    pos: str = ""
    pattern: str = ""
    collocations: str = ""
    pitch: str = ""
    intent: str = ""
    speech_register: str = Field(default="", alias="register")
    variant: str = ""
    nuance: str = ""
    prompt: str = ""
    answer: str = ""
    formula: str = ""
    explanation: str = ""
    conditions: str = ""
    contrast: str = ""
    exceptions: str = ""
    target: str = ""
    level: int = Field(default=1, ge=1, le=4)
    module: str = ""
    order: int = Field(default=0, ge=0)
    rank: int = Field(default=999999, ge=1)
    prerequisites: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)
    canonical_form: str = ""
    sense_id: str = ""
    frequency_jiten: int | float | None = None
    frequency_jpdb: int | float | None = None
    frequency_bccwj: int | float | None = None
    jlpt: str = ""
    audio_source: str = ""
    image_source: str = ""
    issues: list[str] = Field(default_factory=list)

    def problems(self) -> list[str]:
        required = ["word", "example", "example_es"]
        if self.kind in {"vocabulary", "expression"}:
            required += ["reading", "es", "en"]
            required += ["pos"] if self.kind == "vocabulary" else ["intent", "speech_register"]
        else:
            required += ["prompt", "answer", "formula", "explanation"]
        out = [
            "missing:" + (type(self).model_fields[name].alias or name)
            for name in required if not getattr(self, name).strip()
        ]
        if self.kind in {"vocabulary", "expression"} and self.reading and not is_reading(self.reading):
            out.append("invalid_reading")
        if self.kind in {"vocabulary", "expression"} and self.reading and len(self.reading)>100:
            out.append("reading_too_long")
        if not is_japanese_headword(self.word, self.reading, self.example) or not JP.search(self.example):
            out.append("missing_japanese")
        if self.kind == "interpretation" and self.target and self.target not in self.word:
            out.append("target_not_in_prompt")
        if self.kind == "transformation" and not JP.search(self.answer):
            out.append("missing_japanese_answer")
        if self.kind in {"interpretation", "transformation"} and self.level == 1 and self.module not in MODULES:
            out.append("invalid_grammar_module")
        return out

    def deck(self, root: str) -> str:
        prefix = root + "::" + LEVELS[self.level - 1]
        if self.kind in {"interpretation", "transformation"}:
            return prefix + ("::01. Grammar Engine::" + self.module if self.level == 1 else "::01. Grammar")
        if self.kind == "expression":
            return prefix + ("::03. Essential Expressions" if self.level == 1 else "::03. Expressions")
        return prefix + ("::02. Essential Vocabulary" if self.level == 1 else "::02. Vocabulary")

def validate_units(units: list[Unit]) -> list[Unit]:
    by_id = {}
    for u in units:
        if u.id in by_id:
            raise ValueError("Duplicate UnitID: " + u.id)
        by_id[u.id] = u
    selected = by_id
    seen = {}
    cues = {}
    for u in selected.values():
        errors = u.problems()
        if errors or u.issues:
            raise ValueError(f"{u.id} {u.word}: {errors + u.issues}")
        key = (u.kind, nfc(u.word), kana(u.reading), u.context, u.prompt, u.answer, u.es)
        if key in seen:
            raise ValueError(f"Duplicate learning objective: {u.id}, {seen[key]}")
        seen[key] = u.id
        if u.kind in {"vocabulary", "expression"}:
            cue = (nfc(u.word), kana(u.reading), nfc(u.context))
            if cue in cues:
                raise ValueError(f"Indistinguishable recognition prompts: {u.id}, {cues[cue]}. Merge or add disambiguating context.")
            cues[cue] = u.id
        for pre in u.prerequisites:
            if pre not in selected:
                raise ValueError(f"{u.id}: unavailable prerequisite {pre}")
            if selected[pre].level > u.level:
                raise ValueError(f"{u.id}: prerequisite in later level")
    import heapq
    degree = {uid: 0 for uid in selected}
    edges = {uid: [] for uid in selected}
    for u in selected.values():
        for pre in set(u.prerequisites):
            degree[u.id] += 1
            edges[pre].append(u.id)
    def key(u):
        return (u.level, u.order, u.rank, u.id)
    heap = [(key(selected[uid]), uid) for uid, d in degree.items() if d == 0]
    heapq.heapify(heap)
    ordered = []
    while heap:
        _, uid = heapq.heappop(heap)
        ordered.append(selected[uid])
        for child in edges[uid]:
            degree[child] -= 1
            if not degree[child]:
                heapq.heappush(heap, (key(selected[child]), child))
    if len(ordered) != len(selected):
        raise ValueError("Cyclic curriculum prerequisites")
    if not ordered:
        raise ValueError("No accepted units")
    return ordered

def dump_jsonl(path: Path, items) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as f:
        for item in items:
            f.write(canonical_json(item) + "\n")
    tmp.replace(path)

def read_jsonl(path: Path):
    with path.open(encoding="utf-8-sig") as f:
        for line in f:
            if line.strip():
                yield json.loads(line)
