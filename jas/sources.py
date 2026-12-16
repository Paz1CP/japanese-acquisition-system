"""Read local source packages. No network, no legacy collection, no semantic inference."""
from __future__ import annotations
import json
import math
import re
import shutil
import urllib.parse
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from .model import SOUND, IMAGE, Unit, kana, is_japanese_headword, is_reading, plain, nfc, sha_file, stable_id

def input_packages(root, cfg):
    folder = root / "data" / "sources"
    found = {p.name.casefold(): p for p in folder.glob("*.apkg")}
    result = []
    missing = []
    for source in cfg["decks"]:
        name = source["file"]
        p = found.get(name.casefold())
        if p is None:
            missing.append(name)
        else:
            if not zipfile.is_zipfile(p):
                raise ValueError(f"{p.name}: not a local Anki package (no Git LFS download attempted)")
            result.append((p, source))
    if missing:
        raise FileNotFoundError("Missing local source packages in data/sources: " + ", ".join(missing))
    return result

def media_store(path: Path, store: Path) -> str:
    if not path.is_file() or not path.stat().st_size:
        return ""
    suffix = path.suffix.lower()
    if suffix not in {".mp3", ".wav", ".ogg", ".opus", ".m4a", ".aac", ".flac",
                      ".jpg", ".jpeg", ".png", ".webp", ".gif"}:
        return ""
    name = sha_file(path) + suffix
    target = store/name
    store.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        shutil.copyfile(path, target)
    return name

def media_ref(value: str, media_dir: Path, store: Path, image=False) -> str:
    match = (IMAGE if image else SOUND).search(value or "")
    if not match:
        return ""
    name = urllib.parse.unquote(match.group(1))
    if not name or Path(name).name != name or "/" in name or "\\" in name:
        return ""
    return media_store(media_dir/name, store)

def field_map(fields: dict[str, str]) -> dict[str, str]:
    return {re.sub(r"[^a-z0-9]", "", k.lower()): v for k, v in fields.items()}

ALIASES = {
    "word": ("Word", "Expression", "Vocabulary", "Vocab", "Japanese", "Headword", "VocabKanji", "VocabExpression", "Target", "Term"),
    "reading": ("Word Reading", "WordReading", "Reading", "ExpressionReading", "Kana", "Vocabulary Reading", "VocabReading", "Word Furigana", "VocabKana"),
    "es": ("Word Meaning ES", "Meaning ES", "Spanish", "Definition ES", "Traduccion", "Meaning Spanish"),
    "en": ("Word Meaning", "Meaning", "Definition", "Definitions", "English", "Vocab Meaning", "Vocabulary Meaning", "VocabDef", "VocabEnglish", "Word Translation", "Vocab Translation"),
    "example": ("Sentence", "Example Sentence", "Sentence Japanese", "Japanese Sentence", "ExpressionSentence", "Example", "SentenceKanji"),
    "example_es": ("Sentence Meaning ES", "Sentence Spanish", "Sentence Translation ES", "Example Spanish"),
    "example_en": ("Sentence Meaning", "Sentence Translation", "Sentence English", "Sentence Meaning English", "Example Meaning", "SentenceDef", "Example Translation"),
    "audio": ("Word Audio", "WordAudio", "Vocabulary Audio", "ExpressionAudio", "VocabAudio", "Audio"),
    "example_audio": ("Sentence Audio", "SentenceAudio", "Example Audio"),
    "image": ("Picture", "Image", "Sentence Image", "Screenshot"),
    "pitch": ("Pitch Accent", "PitchAccent"),
    "pos": ("Part of Speech", "POS", "Word Type", "Grammar"),
}
def pick(fields, key):
    for alias in ALIASES[key]:
        value = fields.get(re.sub(r"[^a-z0-9]", "", alias.lower()), "")
        if value and (plain(value) or SOUND.search(value) or IMAGE.search(value)):
            return value
    return ""


# Field names used by the approved source decks, including Core and video decks.
MORE = {
    "word": ("Vocabulary Kanji", "Word Kanji", "Japanese Word", "Word Japanese", "Kanji", "Vocabulary Expression", "Vocab Word", "Word Form", "Head Word", "Lemma"),
    "reading": ("Vocabulary Kana", "Vocabulary Furigana", "Word Kana", "Vocab Furigana", "Word Furigana", "Word Reading Kana", "Word Pronunciation", "Kana Reading", "Yomi"),
    "en": ("Glossary", "Vocabulary Glossary", "Word Glossary", "Vocabulary Definition", "Vocabulary English Meaning", "Vocabulary English", "Word English", "Word Definition", "Word Meaning EN", "Meaning EN", "English Meaning", "English Definition", "Gloss", "Translation", "Meaning English", "Word Gloss"),
    "es": ("Word Spanish", "Spanish Meaning", "Spanish Definition", "Significado", "Significado Español", "Word Meaning Spanish"),
    "example": ("Sentence 1", "Sentence1 Japanese", "Example 1", "Example Sentence 1", "Example Japanese", "Sentence Japanese 1", "Sentence Kanji", "Sentence 1 Japanese", "Sentence Text", "Sentence Furigana", "Example Sentence Japanese"),
    "example_en": ("Sentence English 1", "Sentence 1 English", "Sentence1 Translation", "Sentence Translation 1", "Sentence Meaning 1", "Sentence 1 Translation", "Example English", "Example Sentence English", "Example 1 English", "English Sentence", "Example Meaning EN"),
    "example_es": ("Sentence 1 Spanish", "Spanish Sentence", "Example Sentence Spanish", "Sentence Meaning Spanish", "Traduccion Oracion"),
    "audio": ("Vocabulary Sound", "Word Sound", "Vocab Sound", "Audio Word", "Word Audio File", "Audio Vocab"),
    "example_audio": ("Sentence Audio 1", "Sentence 1 Audio", "Sentence1 Audio", "Example Audio 1", "Example 1 Audio", "Audio Sentence", "Sentence Sound", "Example Sentence Audio"),
    "image": ("Sentence 1 Image", "Sentence Image 1", "Thumbnail", "Sentence Picture", "Vocabulary Image"),
    "pos": ("POS Tag", "Word POS", "Word Class", "PartOfSpeech", "Part of speech EN"),
}
for k, names in MORE.items():
    ALIASES[k] += names

def reading_text(raw):
    # Anki's kanji[kana] notation; ruby <rt> contains the actual reading.
    value = SOUND.sub("", raw or "")
    value = re.sub(r"<ruby[^>]*>.*?<rt[^>]*>(.*?)</rt>.*?</ruby>", r"\1", value, flags=re.I|re.S)
    value = plain(value)
    value = re.sub(r"[^ \[\]]+\[([^\]]+)\]", r"\1", value)
    return kana(re.sub(r"\s+", "", value))

def written(raw):
    return nfc(re.sub(r"\[[\u3040-\u30ffー・]+\]", "", plain(raw)))

def extract_collection(package, work, source, store, package_hash):
    from anki.collection import Collection
    from anki.import_export_pb2 import ImportAnkiPackageRequest, ImportAnkiPackageOptions
    dest = work / "extract" / package_hash[:20]
    db, ready = dest / "collection.anki2", dest / "ready"
    if not (ready.exists() and db.is_file()):
        # Only the isolated, derived extraction directory can be replaced.
        if dest.exists():
            shutil.rmtree(dest)
        dest.mkdir(parents=True)
        col = Collection(str(db))
        try:
            col.import_anki_package(ImportAnkiPackageRequest(package_path=str(package),
                options=ImportAnkiPackageOptions(with_scheduling=False)))
        finally:
            col.close()
        ready.touch()
    col = Collection(str(db))
    rows, unmapped = [], Counter()
    missing_fields = Counter()
    populated_source_fields = Counter()
    mappings = source.get("fields", {})
    excluded_notes = source.get("exclude_notes", {})
    language = source.get("language", "en")
    try:
        # The selected APKG is the scope. All notes, not only deck-name matches.
        ids = col.db.list("select id from notes order by id")
        for position, nid in enumerate(ids, 1):
            note = col.get_note(nid)
            original_fields = dict(note.items())
            populated_source_fields.update(k for k, v in original_fields.items()
                                           if plain(v) or SOUND.search(v or "") or IMAGE.search(v or ""))
            f = field_map(original_fields)
            def get(k):
                if k in mappings:
                    return f.get(re.sub(r"[^a-z0-9]", "", mappings[k].lower()), "")
                return pick(f, k)
            word = written(get("word"))
            reading = reading_text(get("reading"))
            example = written(get("example"))
            if not is_japanese_headword(word, reading, example):
                if reason := excluded_notes.get(note.guid):
                    print(f"{source['name']}: excluded note {note.guid} ({reason})", flush=True)
                    continue
                unmapped[(note.note_type()["name"], tuple(note.keys()))] += 1
                continue
            if not is_reading(reading):
                reading = kana(word) if is_reading(word) else ""
            en, es = plain(get("en")), plain(get("es"))
            example_en, example_es = plain(get("example_en")), plain(get("example_es"))
            if language == "es":
                es, en = es or en, ""
                example_es, example_en = example_es or example_en, ""
            u = Unit(id="src-"+stable_id(source["name"], str(note.guid)),
                     word=word, reading=reading, en=en, es=es,
                     example=example, example_en=example_en, example_es=example_es,
                     pos=plain(get("pos")), pitch=plain(get("pitch")),
                     audio=media_ref(get("audio"), dest/"collection.media", store),
                     example_audio=media_ref(get("example_audio"), dest/"collection.media", store),
                     image=media_ref(get("image"), dest/"collection.media", store, True),
                     level=source["level"], order=source["priority"]*100000+position,
                     sources=["deck:"+source["name"]])
            rows.append(u)
            missing_fields.update(u.problems())
        if unmapped:
            details = "; ".join(f"{n} notes in {model}: {fields}" for (model,fields),n in unmapped.items())
            raise ValueError(f"{package.name}: {details}. Map the fields in config.toml; no notes silently discarded.")
        if not rows:
            raise ValueError(f"{package.name}: no mapped Japanese notes")
        # Every selected English source is a vocabulary deck with meanings.
        # A completely empty target field indicates a mapping failure, not an AI job.
        if language == "en" and missing_fields["missing:en"] == len(rows):
            raise ValueError(f"{package.name}: no English meanings mapped. "
                             f"Populated source fields (name: count): {dict(populated_source_fields)}. "
                             "Set the correct en field in config.toml before enrichment.")
    finally:
        col.close()
    print(f"{source['name']}: {len(rows)} notes; missing fields: {dict(missing_fields)}", flush=True)
    return rows

def load_jmdict(path: Path):
    with zipfile.ZipFile(path) as z:
        names = [n for n in z.namelist() if n.endswith(".json")]
        if len(names) != 1:
            raise ValueError("Unexpected JMdict archive")
        return json.load(z.open(names[0]))["words"]

def senses_for(entry, word, reading):
    senses = []
    for s in entry.get("sense", []):
        applies_k = s.get("appliesToKanji", ["*"])
        applies_r = s.get("appliesToKana", ["*"])
        if "*" not in applies_k and word not in applies_k:
            continue
        if "*" not in applies_r and not any(kana(r) == reading for r in applies_r):
            continue
        gloss = "; ".join(g["text"] for g in s.get("gloss", []) if g.get("text"))
        if gloss:
            senses.append({"gloss": gloss, "pos": ", ".join(s.get("partOfSpeech", [])),
                           "misc": s.get("misc", []), "entry": str(entry["id"])})
    return senses

POS_ES = {"n":"Sustantivo", "n-pr":"Nombre propio", "pn":"Pronombre", "adv":"Adverbio",
          "adj-i":"Adjetivo い", "adj-na":"Adjetivo な", "adj-no":"Modificador con の",
          "v1":"Verbo ichidan", "v1-s":"Verbo ichidan irregular", "vs":"Verbo con する",
          "vs-i":"Verbo con する", "vs-s":"Verbo con する", "vk":"Verbo irregular 来る",
          "vt":"Transitivo", "vi":"Intransitivo", "prt":"Partícula", "conj":"Conjunción",
          "exp":"Expresión", "int":"Interjección", "aux":"Auxiliar", "aux-v":"Verbo auxiliar",
          "ctr":"Contador", "pref":"Prefijo", "suf":"Sufijo", "num":"Numeral",
          "adj-f":"Modificador nominal", "adj-pn":"Adjetivo prenominal", "cop":"Cópula"}
def pos_label(codes):
    return " · ".join(dict.fromkeys(POS_ES.get(c, "Verbo godan" if c.startswith("v5") else c)
                    for c in codes.split(", ") if c))

def frequency(path: Path):
    ranks = {}
    with zipfile.ZipFile(path) as z:
        banks = sorted(n for n in z.namelist() if re.search(r"term_meta_bank_\d+\.json$",n))
        if not banks:
            raise ValueError("No Yomitan frequency banks in Jiten download")
        for bank in banks:
            for row in json.load(z.open(bank)):
                if len(row)<3 or row[1]!="freq":
                    continue
                word,_,data = row[:3]
                reading = ""
                if isinstance(data,dict):
                    reading = kana(str(data.get("reading","")))
                    data = data.get("frequency",data.get("value"))
                if isinstance(data,dict):
                    data = data.get("value")
                try:
                    rank = float(str(data).replace(",",""))
                except (TypeError, ValueError):
                    continue
                if math.isfinite(rank) and rank > 0:
                    rank = int(rank) if rank.is_integer() else rank
                    key=(nfc(word),reading)
                    ranks[key] = min(rank,ranks.get(key,rank))
    if not ranks:
        raise ValueError("Empty Jiten rank table")
    return ranks


class Lexicon:
    """Exact form/reading metadata. Meanings remain the source deck's or AI's."""
    def __init__(self, entries, wanted, spanish=()):
        self.readings = defaultdict(set)
        self.pos = defaultdict(set)
        self.entries = defaultdict(set)
        from itertools import chain
        for e in chain(entries, spanish):
            forms = {nfc(k["text"]) for k in e.get("kanji", [])}
            for r in e.get("kana", []):
                reading = kana(r["text"])
                allowed = r.get("appliesToKanji", ["*"])
                spellings = {nfc(r["text"])} | {w for w in forms if "*" in allowed or w in allowed}
                for w in spellings & wanted:
                    self.readings[w].add(reading)
                    self.entries[w].add(str(e["id"]))
                    for s in senses_for(e, w, reading):
                        if s["pos"]:
                            self.pos[(w, reading)].add(s["pos"])
    def complete(self, u):
        if u.kind not in {"vocabulary","expression"}:
            return
        known = self.readings[u.word]
        # Some source fields contain the same kana twice (e.g. visible reading
        # plus pitch-accent representation). Repair only a dictionary-confirmed
        # duplicate; do not shorten genuine reduplication such as いろいろ.
        current = kana(u.reading)
        half = current[:len(current)//2]
        if (half and current == half + half and current not in known
                and (half in known or (is_reading(u.word) and kana(u.word) == half))):
            u.reading = half
        elif not u.reading and len(known) == 1:
            u.reading = next(iter(known))
        elif (u.id.startswith("src-") and half and current == half + half
              and current not in known and kana(u.word) != current):
            # Unknown or genuinely ambiguous readings are left for linguists.
            u.issues = sorted(set(u.issues + ["review:possible_repeated_reading"]))
        pos = self.pos[(u.word, kana(u.reading))]
        if not u.pos and len(pos) == 1:
            u.pos = pos_label(next(iter(pos)))
    def family(self,u):
        if u.kind not in {"vocabulary","expression"}:
            return u.id
        entries = self.entries[u.word]
        # Explicit dictionary spelling relationship only; no automatic semantic merge.
        return "entry:"+next(iter(entries)) if len(entries)==1 else "word:"+u.word

def rank_for(ranks, u):
    return ranks.get((u.word,kana(u.reading)),ranks.get((u.word,""),999999))
