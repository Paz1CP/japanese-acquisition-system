from __future__ import annotations

import bz2
import hashlib
import json
import re
import shutil
import subprocess
import urllib.request
import urllib.parse
import zipfile
from collections import defaultdict
from pathlib import Path

from .model import JP, SOUND, IMAGE, Unit, kana, is_reading, plain, nfc, sha_file, stable_id

def download(url: str, dest: Path, expected: str = "") -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        if not expected or sha_file(dest) == expected:
            return dest
        raise ValueError(f"Checksum mismatch: {dest}")
    tmp = dest.with_suffix(dest.suffix + ".part")
    print("Downloading", dest.name, flush=True)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "JAS local personal study/1.0"})
        with urllib.request.urlopen(req, timeout=120) as r, tmp.open("wb") as f:
            shutil.copyfileobj(r, f, length=1024*1024)
        if expected and sha_file(tmp) != expected:
            raise ValueError(f"Checksum mismatch: {dest}")
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)
    return dest

def input_packages(root: Path):
    paths = sorted(set(root.glob("*.colpkg")) | set((root/"data/sources").glob("*.colpkg")) |
                   set((root/"data/sources").glob("*.apkg")))
    if not paths:
        raise FileNotFoundError("Put the original .colpkg in the repository root.")
    for p in paths:
        with p.open("rb") as f:
            pointer = f.read(128).startswith(b"version https://git-lfs.github.com/spec/v1")
        if pointer:
            subprocess.run(["git", "lfs", "pull", "--include", p.relative_to(root).as_posix()], cwd=root, check=True)
        if not zipfile.is_zipfile(p):
            raise ValueError(f"{p.name}: missing or invalid LFS package. Run git lfs pull.")
    return paths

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

def extract_collection(package: Path, work: Path, prefixes: list[str], store: Path):
    from anki.collection import Collection
    from anki._backend import RustBackend
    from anki.import_export_pb2 import ImportAnkiPackageRequest, ImportAnkiPackageOptions
    dest = work/"extract"/sha_file(package)[:20]
    dest.mkdir(parents=True, exist_ok=True)
    db = dest/"collection.anki2"
    media = dest/"collection.media"
    ready = dest/"ready"
    if not ready.exists():
        # Only paths in the isolated workspace are passed to Anki's backend.
        if package.suffix.lower() == ".colpkg":
            RustBackend().import_collection_package(col_path=str(db), backup_path=str(package),
                media_folder=str(media), media_db=str(dest/"collection.media.db2"))
        else:
            col = Collection(str(db))
            try:
                col.import_anki_package(ImportAnkiPackageRequest(package_path=str(package),
                    options=ImportAnkiPackageOptions(with_scheduling=False)))
            finally:
                col.close()
        ready.touch()
    col = Collection(str(db))
    result = []
    counts = defaultdict(int)
    unmapped_models = defaultdict(int)
    try:
        decks = [d.name for d in col.decks.all_names_and_ids() if
                 any(p.casefold() in d.name.casefold() for p in prefixes)]
        if not decks:
            raise ValueError(f"No configured source decks in {package.name}")
        visited = set()
        for deck in decks:
            escaped = deck.replace("\\", "\\\\").replace('"', '\\"')
            for note_id in col.find_notes(f'deck:"{escaped}"'):
                if note_id in visited:
                    continue
                visited.add(note_id)
                note = col.get_note(note_id)
                if any("yomitan" in t.lower() for t in note.tags):
                    continue
                f = field_map(dict(note.items()))
                word = nfc(plain(pick(f, "word")))
                if not JP.search(word) or len(word) > 65:
                    counts["unmapped_or_non_japanese"] += 1
                    model = note.note_type()
                    unmapped_models[(model["name"], tuple(note.keys()))] += 1
                    continue
                reading = kana(pick(f, "reading"))
                if not is_reading(reading):
                    reading = kana(word) if is_reading(word) else ""
                en = plain(pick(f, "en"))
                es = plain(pick(f, "es"))
                example = plain(pick(f, "example"))
                example_en = plain(pick(f, "example_en"))
                example_es = plain(pick(f, "example_es"))
                # Spanish variants can be supplied separately in data/sources.
                if re.search(r"\b(esp|español|spanish)\b", deck, re.I):
                    es, en = es or en, ""
                    example_es, example_en = example_es or example_en, ""
                u = Unit(id=stable_id("source", word, reading, en.casefold(), es.casefold()),
                    word=word, reading=reading, es=es, en=en, example=example,
                    example_es=example_es, example_en=example_en,
                    audio=media_ref(pick(f,"audio"),media,store),
                    example_audio=media_ref(pick(f,"example_audio"),media,store),
                    image=media_ref(pick(f,"image"),media,store,True),
                    pos=plain(pick(f,"pos")), pitch=plain(pick(f,"pitch")),
                    sources=["deck:"+deck])
                result.append(u)
                counts[deck] += 1
    finally:
        col.close()
    print("Extracted:", dict(counts), flush=True)
    for (name, fields), count in unmapped_models.items():
        print(f"Unmapped {count} notes: {name}, fields={fields}", flush=True)
    if not result:
        raise ValueError("No mapped Japanese notes. Check the source deck fields.")
    return result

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

class Dictionary:
    def __init__(self, en, es):
        self.en = {str(e["id"]): e for e in en}
        self.es = {str(e["id"]): e for e in es}
        self.index = defaultdict(set)
        self.readings = defaultdict(set)
        for eid,e in self.en.items():
            for r in e.get("kana", []):
                reading = kana(r["text"])
                forms = [r["text"]]
                allowed = r.get("appliesToKanji", ["*"])
                forms += [k["text"] for k in e.get("kanji", []) if "*" in allowed or k["text"] in allowed]
                for form in forms:
                    self.index[(nfc(form),reading)].add(eid)
                    self.readings[nfc(form)].add(reading)
    def lookup(self, word, reading):
        ids = sorted(self.index.get((nfc(word),kana(reading)), set()))
        en, es = [], []
        for eid in ids:
            en.extend(senses_for(self.en[eid], word, reading))
            if eid in self.es:
                es.extend(senses_for(self.es[eid], word, reading))
        return en, es
    def enrich(self,u):
        if not u.reading and len(self.readings.get(u.word,set())) == 1:
            u.reading = next(iter(self.readings[u.word]))
        en, es = self.lookup(u.word,u.reading)
        if not u.en and len(en) == 1:
            u.en = en[0]["gloss"]
        if not u.pos and len({x["pos"] for x in en}) == 1 and en:
            u.pos = pos_label(en[0]["pos"])
        # Separate language exports can omit senses. Never align by array index.
        if not u.es and len(en) == len(es) == 1 and en[0]["entry"] == es[0]["entry"]:
            u.es = es[0]["gloss"]
        if len(en) > 1 or len(es) > 1:
            u.issues.append("sense_selection")
        if en or es:
            u.sources.append("JMdict:EDRDG")
            u.candidates += [{"kind":"dictionary_en",**s} for s in en[:8]]
            u.candidates += [{"kind":"dictionary_es",**s} for s in es[:8]]
        return u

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
                    rank = int(str(data).replace(",",""))
                except (TypeError, ValueError):
                    continue
                if rank > 0:
                    key=(nfc(word),reading)
                    ranks[key] = min(rank,ranks.get(key,rank))
    if not ranks:
        raise ValueError("Empty Jiten rank table")
    return ranks

def bz_rows(path):
    with bz2.open(path,"rt",encoding="utf-8") as f:
        for line in f:
            yield line.rstrip("\n").split("\t")

def tatoeba_examples(cfg, cache, keys):
    from sudachipy import dictionary, tokenizer
    base = cfg["base"]
    paths = {}
    for lang in ("jpn","spa","eng"):
        paths[lang] = download(f"{base}/{lang}/{lang}_sentences_detailed.tsv.bz2",cache/f"tatoeba-{lang}.bz2")
    pairs = defaultdict(dict)
    wanted = {"spa":set(),"eng":set()}
    for lang in ("spa","eng"):
        p = download(f"{base}/jpn/jpn-{lang}_links.tsv.bz2",cache/f"tatoeba-jpn-{lang}.bz2")
        for row in bz_rows(p):
            if len(row)>=2:
                ja, tr = row[:2]
                # Deterministic first linked translation; candidates undergo human review.
                if lang not in pairs[ja]:
                    pairs[ja][lang]=tr
                    wanted[lang].add(tr)
    translations = {}
    for lang in wanted:
        for row in bz_rows(paths[lang]):
            if len(row)>=4 and row[0] in wanted[lang]:
                translations[row[0]]=(row[2],row[3])
    tok = dictionary.Dictionary().create()
    best = {}
    for row in bz_rows(paths["jpn"]):
        if len(row)<4 or row[0] not in pairs or not 5 <= len(row[2]) <= 45:
            continue
        sid,_,text,author = row[:4]
        if not JP.search(text):
            continue
        esid=pairs[sid].get("spa","")
        enid=pairs[sid].get("eng","")
        es,esauthor=translations.get(esid,("",""))
        en,enauthor=translations.get(enid,("",""))
        if not es and not en:
            continue
        tokens = tok.tokenize(text,tokenizer.Tokenizer.SplitMode.C)
        for t in tokens:
            key=(nfc(t.dictionary_form()),kana(t.reading_form()))
            if key not in keys:
                continue
            score=(not bool(es),len(tokens),len(text),int(sid))
            if key not in best or score<best[key][0]:
                best[key]=(score,{"example":text,"example_es":es,"example_en":en,
                    "source":f"Tatoeba:{sid} ({author}); ES:{esid} ({esauthor}); EN:{enid} ({enauthor}); CC BY 2.0 FR"})
    return {k:v[1] for k,v in best.items()}
