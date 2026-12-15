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
        self.version=None
        url=urllib.parse.urlparse(cfg["url"])
        if url.scheme!="http" or url.hostname not in {"127.0.0.1","localhost","::1"}:
            raise ValueError("VOICEVOX must be local")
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
        if self.version is None:
            self.version=json.loads(self.request("/version"))
            speakers=json.loads(self.request("/speakers"))
            selected=[(s["name"],style["name"]) for s in speakers for style in s["styles"]
                      if style["id"]==self.cfg["speaker"]]
            if not selected:
                raise ValueError("Configured VOICEVOX style not installed")
            self.speaker_name=" / ".join(selected[0])
    def synth(self,text,reading=""):
        if not text.strip():
            raise ValueError("Cannot synthesize empty text")
        self.init()
        key=digest({"text":text,"reading":reading,"engine":self.version,"speaker":self.cfg["speaker"],
                    "speed":self.cfg["speed"]})
        ref=self.cache/(key+".json")
        if ref.exists():
            name=json.loads(ref.read_text(encoding="utf-8"))["name"]
            try:
                if valid_audio(asset(self.store,name)):
                    return name
            except (OSError,ValueError):
                pass
        q=json.loads(self.request("/audio_query",{"text":text,"speaker":self.cfg["speaker"]},b"","POST"))
        if reading:
            actual=kana("".join(m.get("text","") for p in q.get("accent_phrases",[]) for m in p.get("moras",[])))
            if actual and actual.replace("・","")!=kana(reading).replace("・",""):
                q=json.loads(self.request("/audio_query",{"text":reading,"speaker":self.cfg["speaker"]},b"","POST"))
        q["speedScale"]=self.cfg["speed"]
        q["prePhonemeLength"]=0.05
        q["postPhonemeLength"]=0.1
        wav=self.request("/synthesis",{"speaker":self.cfg["speaker"]},
                         json.dumps(q,ensure_ascii=False).encode(),"POST")
        tmp=self.cache/(key+".wav")
        tmp.write_bytes(wav)
        if not valid_audio(tmp):
            tmp.unlink(missing_ok=True)
            raise ValueError("VOICEVOX returned invalid WAV")
        output=tmp
        if shutil.which("ffmpeg"):
            mp3=self.cache/(key+".mp3")
            p=subprocess.run(["ffmpeg","-nostdin","-hide_banner","-loglevel","error","-y",
                              "-i",str(tmp),"-codec:a","libmp3lame","-q:a","5",str(mp3)],capture_output=True)
            if p.returncode==0 and valid_audio(mp3):
                output=mp3
        name=sha_file(output)+output.suffix.lower()
        self.store.mkdir(parents=True,exist_ok=True)
        target=self.store/name
        if not target.exists():
            shutil.copyfile(output,target)
        ref.write_text(json.dumps({"name":name,"voice":self.speaker_name,"version":self.version},
                                  ensure_ascii=False),encoding="utf-8")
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
            word_assets.setdefault(u.audio,set()).add((u.word,u.reading))
        if u.example_audio:
            example_assets.setdefault(u.example_audio,set()).add(u.example)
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
    for idx,u in enumerate(units,1):
        if u.kind in {"vocabulary","expression"}:
            if not good(u.audio) or (u.word,u.reading) not in word_assets.get(u.audio,set()):
                u.audio=tts.synth(u.word,u.reading)
                u.sources.append("VOICEVOX:"+tts.speaker_name)
        elif u.kind=="interpretation":
            if not good(u.audio) or (u.word,u.reading) not in word_assets.get(u.audio,set()):
                u.audio=tts.synth(u.word)
                u.sources.append("VOICEVOX:"+tts.speaker_name)
        else:
            # The answer audio is never put on the front of a transformation.
            u.audio=tts.synth(u.answer)
            u.sources.append("VOICEVOX:"+tts.speaker_name)
        if not good(u.example_audio) or u.example not in example_assets.get(u.example_audio,set()):
            u.example_audio=tts.synth(u.example)
            u.sources.append("VOICEVOX:"+tts.speaker_name)
        if u.image and (not good(u.image,image=True) or (u.word,u.reading,u.example) not in image_assets.get(u.image,set())):
            u.image=""
        if idx%100==0:
            print(f"Media {idx}/{len(units)}",flush=True)
        u.sources=sorted(set(u.sources))
    return units
