from __future__ import annotations

from html import escape
from pathlib import Path

from .model import Unit

COMMON = ["Word","Reading","MeaningES","MeaningEN","Context","Audio","AudioFile",
          "Example","ExampleES","ExampleEN","ExampleAudio","ExampleAudioFile","Image",
          "UnitID","CanonicalForm","SenseID","Level","Module","Order","Prerequisites",
          "FrequencyJiten","FrequencyJPDB","FrequencyBCCWJ","JLPT","Sources","AudioSource","ImageSource","QualityStatus","SchemaVersion"]
VOCAB = COMMON+["POS","Pattern","Collocations","Pitch"]
EXPRESSION = COMMON+["Intent","Register","Variant","Nuance"]
GRAMMAR = COMMON+["InterpretPrompt","TransformPrompt","Question","Answer","Formula",
                   "Explanation","Conditions","Contrast","Exceptions","Target"]

def block(field,css=""):
    return "{{#"+field+"}}<div class='"+css+"'>{{"+field+"}}</div>{{/"+field+"}}"
def audio(field, filefield):
    # Native [sound] remains in a field for Anki's media accounting. Back playback is manual.
    return ("{{#"+filefield+"}}<button class='manual-audio' aria-label='Reproducir audio' "
            "onclick='var a=this.nextElementSibling;a.currentTime=0;a.play();'>▶</button>"
            "<audio preload='none' src='{{"+filefield+"}}'></audio>{{/"+filefield+"}}"
            "{{^"+filefield+"}}"+block(field)+"{{/"+filefield+"}}")
def details(name, rows):
    return "<details><summary>"+name+"</summary>"+"".join(
        "{{#"+f+"}}<div class='detail-row'><div class='detail-label'>"+label+
        "</div><div>{{"+f+"}}</div></div>{{/"+f+"}}" for f,label in rows)+"</details>"
def example():
    return "{{#Example}}<div class='block'>"+block("Example","ja sentence")+block("ExampleES","translation")+block("ExampleEN","secondary")+audio("ExampleAudio","ExampleAudioFile")+"</div>{{/Example}}"
def frame(body):
    return "<main class='jas'>"+body+"</main>"
def guarded(field,body):
    return "{{#"+field+"}}"+frame(body)+"{{/"+field+"}}"
def vocab_templates(expression=False):
    front=guarded("Word",block("Word","ja word")+block("Context","ja context")+block("Audio"))
    rows=[("Intent","Intención"),("Register","Registro"),("Variant","Variante"),("Nuance","Matiz")] if expression else [
        ("POS","Clase gramatical"),("Pattern","Patrón"),("Collocations","Colocaciones"),("Pitch","Pitch accent")]
    back=frame(block("Reading","ja reading")+block("Word","ja word")+audio("Audio","AudioFile")+
        block("MeaningES","answer")+block("MeaningEN","secondary")+block("Image","picture")+
        example()+details("Uso comunicativo" if expression else "Uso y construcción",rows))
    return [("Recognition",front,back)]
def grammar_templates():
    extra=details("Contraste y condiciones",[("Conditions","Condiciones"),("Contrast","Contraste"),("Exceptions","Excepciones")])
    i_front=guarded("InterpretPrompt",block("InterpretPrompt","ja sentence")+block("Audio")+block("Question","prompt"))
    i_back=frame(block("InterpretPrompt","ja sentence")+block("Answer","answer")+block("MeaningES","translation")+block("MeaningEN","secondary")+
                 block("Explanation","translation")+block("Formula","ja rule accent")+example()+extra)
    t_front=guarded("TransformPrompt",block("TransformPrompt","ja word")+block("Question","prompt accent"))
    t_back=frame(block("TransformPrompt","ja sentence")+block("Answer","ja word")+audio("Audio","AudioFile")+
                 block("Explanation","translation")+block("Formula","ja rule accent")+example()+extra)
    return [("Interpretation",i_front,i_back),("Transformation",t_front,t_back)]
def specs(root):
    css=(root/"templates/card.css").read_text(encoding="utf-8")
    return {
        "JAS Vocabulary": (VOCAB,vocab_templates(),css),
        "JAS Grammar": (GRAMMAR,grammar_templates(),css),
        "JAS Expression": (EXPRESSION,vocab_templates(True),css),
    }
def highlight(text,target):
    if not target or target not in text:
        return escape(text)
    before,after=text.split(target,1)
    return escape(before)+"<span class='target'>"+escape(target)+"</span>"+escape(after)
def make_fields(u:Unit,position:int):
    fields={
        "Word":escape(u.word),"Reading":escape(u.reading),"MeaningES":escape(u.es),
        "MeaningEN":escape(u.en),"Context":escape(u.context),
        "Audio":"[sound:"+u.audio+"]" if u.audio else "",
        "AudioFile":u.audio,
        "Example":highlight(u.example,u.target or u.word),
        "ExampleES":escape(u.example_es),"ExampleEN":escape(u.example_en),
        "ExampleAudio":"[sound:"+u.example_audio+"]" if u.example_audio else "",
        "ExampleAudioFile":u.example_audio,
        "Image":"<img src='"+u.image+"' alt=''>" if u.image else "",
        "UnitID":u.id,"CanonicalForm":escape(u.canonical_form or u.word),"SenseID":escape(u.sense_id),
        "Level":str(u.level),"Module":escape(u.module),"Order":str(position),
        "Prerequisites":escape("; ".join(u.prerequisites)),
        "FrequencyJiten":str(u.frequency_jiten) if u.frequency_jiten is not None else "",
        "FrequencyJPDB":str(u.frequency_jpdb) if u.frequency_jpdb is not None else "",
        "FrequencyBCCWJ":str(u.frequency_bccwj) if u.frequency_bccwj is not None else "",
        "JLPT":escape(u.jlpt),"AudioSource":escape(u.audio_source),"ImageSource":escape(u.image_source),
        "QualityStatus":"complete","SchemaVersion":"1",
        "Sources":"<br>".join(escape(x) for x in u.sources),
        "POS":escape(u.pos),"Pattern":escape(u.pattern),"Collocations":escape(u.collocations).replace("\n","<br>"),
        "Pitch":escape(u.pitch),"Intent":escape(u.intent),"Register":escape(u.speech_register),
        "Variant":escape(u.variant),"Nuance":escape(u.nuance),
        "InterpretPrompt":highlight(u.word,u.target) if u.kind=="interpretation" else "",
        "TransformPrompt":escape(u.word) if u.kind=="transformation" else "",
        "Question":escape(u.prompt),"Answer":escape(u.answer),"Formula":escape(u.formula),
        "Explanation":escape(u.explanation),"Conditions":escape(u.conditions),
        "Contrast":escape(u.contrast),"Exceptions":escape(u.exceptions),"Target":escape(u.target),
    }
    return fields

def model_name(u):
    if u.kind in {"interpretation","transformation"}:
        return "JAS Grammar"
    return "JAS Expression" if u.kind=="expression" else "JAS Vocabulary"
