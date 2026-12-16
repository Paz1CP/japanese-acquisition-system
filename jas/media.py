from __future__ import annotations

import json
import re
import shutil
import subprocess
import urllib.parse
import urllib.request
import wave
from pathlib import Path

from PIL import Image
from .model import digest, sha_file, kana

MEDIA_NAME = re.compile(r"^[0-9a-f]{64}\.(mp3|wav|ogg|opus|m4a|aac|flac|jpg|jpeg|png|webp|gif)$")
AUDIO = {".mp3",".wav",".ogg",".opus",".m4a",".aac",".flac"}
IMAGES = {".jpg",".jpeg",".png",".webp",".gif"}
APPROVED_VOICE = ("春日部つむぎ", "ノーマル")
VOICEVOX_CREDIT = "VOICEVOX:春日部つむぎ"

def asset(store: Path, name: str) -> Path:
    if not MEDIA_NAME.fullmatch(name):
        raise ValueError("Unsafe or invalid media name: " + name)
    path=store/name
    if not path.is_file() or not path.stat().st_size:
        raise FileNotFoundError(path)
    if sha_file(path)!=path.stem:
        raise ValueError("Media checksum mismatch: " + name)
    return path

def valid_image(path: Path) -> bool:
    try:
        with Image.open(path) as im:
            im.verify()
        return True
    except (OSError,ValueError):
        return False

def valid_audio(path: Path) -> bool:
    if path.suffix.lower()==".wav":
        try:
            with wave.open(str(path),"rb") as f:
                return f.getnframes()>0 and f.getframerate()>0
        except (OSError,wave.Error,EOFError):
            return False
    try:
        from mutagen import File
        f=File(path)
        if f is not None and getattr(f.info,"length",0)>0:
            return True
    except Exception:
        pass
    if shutil.which("ffprobe"):
        p=subprocess.run(["ffprobe","-v","error","-select_streams","a:0",
                          "-show_entries","stream=codec_name","-of","csv=p=0",str(path)],
                         capture_output=True,text=True,timeout=20)
        return p.returncode==0 and bool(p.stdout.strip())
    return False

class Voicevox:
    def __init__(self,cfg,store,cache):
        self.cfg=cfg
        self.store=store
        self.cache=cache
        self.cache.mkdir(parents=True,exist_ok=True)
        self.voice = None
        self.provenance = {}
        url=urllib.parse.urlparse(cfg["url"])
        if url.scheme!="http" or url.hostname not in {"127.0.0.1","localhost","::1"}:
            raise ValueError("VOICEVOX must be local")
        if (cfg["character"], cfg["style"]) != APPROVED_VOICE:
            raise ValueError("VOICEVOX requires 春日部つむぎ / ノーマル")
        if (cfg["speed"], cfg["pitch_scale"], cfg["intonation_scale"]) != (1.0, 0.0, 1.0):
            raise ValueError("VOICEVOX requires speed 1.0 and natural pitch and intonation")
        self.parameters = {
            "speedScale": cfg["speed"], "pitchScale": cfg["pitch_scale"],
            "intonationScale": cfg["intonation_scale"], "volumeScale": 1.0,
            "prePhonemeLength": 0.05, "postPhonemeLength": 0.1,
            "outputSamplingRate": 24000, "outputStereo": False,
        }
    def request(self,path,params=None,data=None,method="GET"):
        url=self.cfg["url"].rstrip("/")+path
        if params:
            url+="?"+urllib.parse.urlencode(params)
        req=urllib.request.Request(url,data=data,method=method,headers={"Content-Type":"application/json"})
        try:
            with urllib.request.urlopen(req,timeout=180) as r:
                return r.read()
        except OSError as e:
            raise RuntimeError("VOICEVOX engine unavailable. Open VOICEVOX and run build.ps1 again. "+str(e)) from e
    def init(self):
        if self.voice is not None:
            return
        character, style = APPROVED_VOICE
        speakers = json.loads(self.request("/speakers"))
        selected = [(speaker, entry) for speaker in speakers for entry in speaker["styles"]
                    if speaker["name"] == character and entry["name"] == style]
        if len(selected) != 1:
            raise ValueError("Local VOICEVOX /speakers did not verify 春日部つむぎ / ノーマル")
        style_id = selected[0][1]["id"]
        version = json.loads(self.request("/version"))
        if not isinstance(version, str) or not version.strip():
            raise ValueError("Local VOICEVOX did not report its engine version")
        self.voice = {
            "engine": "VOICEVOX", "engine_version": version, "credit": VOICEVOX_CREDIT,
            "character": character, "speaker_uuid": selected[0][0]["speaker_uuid"],
            "speaker_version": selected[0][0]["version"], "style": style, "style_id": style_id,
        }
    def synth(self,text,reading=""):
        if not text.strip():
            raise ValueError("Cannot synthesize empty text")
        self.init()
        ffmpeg = shutil.which("ffmpeg")
        synthesis = {
            "audio_query": self.parameters,
            "enable_interrogative_upspeak": True,
            "preferred_encoding": {"codec": "libmp3lame", "quality": 5} if ffmpeg else {"codec": "wav"},
            "reading_policy": "prefer_kanji_when_reading_matches",
        }
        metadata = {"voice": self.voice, "synthesis": synthesis}
        key=digest({"text":text,"reading":reading,**metadata})
        ref=self.cache/(key+".json")
        if ref.exists():
            try:
                record = json.loads(ref.read_text(encoding="utf-8"))
                name = record["name"]
                if record["provenance"] == metadata and valid_audio(asset(self.store, name)):
                    self.provenance[name] = {**metadata, "format": Path(name).suffix[1:]}
                    return name
            except (OSError, ValueError, KeyError, TypeError):
                pass
        style_id = self.voice["style_id"]
        query_text = text
        q=json.loads(self.request("/audio_query",{"text":text,"speaker":style_id},b"","POST"))
        if reading:
            actual=kana("".join(m.get("text","") for p in q.get("accent_phrases",[]) for m in p.get("moras",[])))
            if actual.replace("・","")!=kana(reading).replace("・",""):
                query_text = reading
                q=json.loads(self.request("/audio_query",{"text":query_text,"speaker":style_id},b"","POST"))
        q.update(self.parameters)
        wav=self.request("/synthesis",{"speaker":style_id,"enable_interrogative_upspeak":"true"},
                         json.dumps(q,ensure_ascii=False).encode(),"POST")
        tmp=self.cache/(key+".wav")
        tmp.write_bytes(wav)
        if not valid_audio(tmp):
            tmp.unlink(missing_ok=True)
            raise ValueError("VOICEVOX returned invalid WAV")
        output=tmp
        if ffmpeg:
            mp3=self.cache/(key+".mp3")
            p=subprocess.run([ffmpeg,"-nostdin","-hide_banner","-loglevel","error","-y",
                              "-i",str(tmp),"-codec:a","libmp3lame","-q:a","5",str(mp3)],capture_output=True)
            if p.returncode==0 and valid_audio(mp3):
                output=mp3
        name=sha_file(output)+output.suffix.lower()
        self.store.mkdir(parents=True,exist_ok=True)
        target=self.store/name
        if not target.exists() or sha_file(target) != target.stem:
            shutil.copyfile(output,target)
        self.provenance[name] = {**metadata, "format": output.suffix[1:]}
        ref.write_text(json.dumps({"name": name, "provenance": metadata,
                                  "text": text, "reading": reading, "query_text": query_text},
                                  ensure_ascii=False), encoding="utf-8")
        tmp.unlink(missing_ok=True)
        if output!=tmp:
            output.unlink(missing_ok=True)
        return name

def complete_media(units,original,store,tts):
    # A media asset is reusable only for the original text/reading or sentence.
    word_assets={}
    example_assets={}
    image_assets={}
    for u in original:
        if u.audio:
            cue = (u.answer, "") if u.kind == "transformation" else (u.word, u.reading)
            word_assets.setdefault(cue, set()).add(u.audio)
        if u.example_audio:
            example_assets.setdefault(u.example, set()).add(u.example_audio)
        if u.image:
            image_assets.setdefault(u.image,set()).add((u.word,u.reading,u.example))
    checked={}
    def good(name,image=False):
        if not name:
            return False
        key=(name,image)
        if key not in checked:
            try:
                p=asset(store,name)
                checked[key]=(p.suffix in IMAGES and valid_image(p)) if image else (p.suffix in AUDIO and valid_audio(p))
            except (OSError,ValueError):
                checked[key]=False
        return checked[key]

    def choose_audio(current, candidates):
        if current in candidates and good(current):
            return current
        for name in sorted(candidates):
            if good(name):
                return name
        return ""

    for idx,u in enumerate(units,1):
        cue = (u.answer, "") if u.kind == "transformation" else (u.word, u.reading)
        u.audio = choose_audio(u.audio, word_assets.get(cue, ()))
        word_source = "source recording"
        if not u.audio:
            u.audio = tts.synth(cue[0], cue[1] if u.kind in {"vocabulary", "expression"} else "")
            u.sources.append(VOICEVOX_CREDIT)
            word_source = VOICEVOX_CREDIT
        u.example_audio = choose_audio(u.example_audio, example_assets.get(u.example, ()))
        example_source = "source recording"
        if not u.example_audio:
            u.example_audio = tts.synth(u.example)
            u.sources.append(VOICEVOX_CREDIT)
            example_source = VOICEVOX_CREDIT
        u.audio_source = "Word/stimulus: "+word_source+"; example: "+example_source
        if u.image and (not good(u.image,image=True) or (u.word,u.reading,u.example) not in image_assets.get(u.image,set())):
            u.image=""
        u.image_source = "source deck" if u.image else ""
        if idx%100==0:
            print(f"Media {idx}/{len(units)}",flush=True)
        u.sources=sorted(set(u.sources))
    return units
