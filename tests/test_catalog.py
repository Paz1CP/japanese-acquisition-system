import tempfile
import unittest
from pathlib import Path
from jas.catalog import Catalog, tasks_for
from jas.model import Unit, dump_jsonl
from jas.sources import Lexicon, reading_text, written, field_map, pick
from jas.transform import consolidate, exact_match

def unit(uid, **kwargs):
    values=dict(id=uid,word="食べる",reading="たべる",en="To eat",es="Comer",
                pos="Verbo ichidan",example="パンを食べる。",example_es="Como pan.")
    values.update(kwargs)
    return Unit(**values)

class CatalogTests(unittest.TestCase):
    def test_source_field_normalization(self):
        self.assertEqual(reading_text("食[た]べる"),"たべる")
        self.assertEqual(reading_text("推[すい] 薦[せん]"),"すいせん")
        self.assertEqual(written("食[た]べる"),"食べる")

    def test_core_glossary_mapping(self):
        fields = field_map({"Word":"季節","Reading":"きせつ","Glossary":"season",
                            "Sentence-English":"My favorite season is spring."})
        self.assertEqual(pick(fields,"en"),"season")
        self.assertEqual(pick(fields,"example_en"),"My favorite season is spring.")

    def test_dictionary_confirmed_repeated_reading(self):
        lex = Lexicon([], {"季節","色々","柿"})
        lex.readings["季節"].add("きせつ")
        lex.readings["色々"].update(("いろいろ","いろ"))
        lex.readings["柿"].add("かき")
        for word,reading,expected in (("季節","きせつきせつ","きせつ"),
                                      ("柿","かきかき","かき"),
                                      ("色々","いろいろ","いろいろ"),
                                      ("ますます","ますます","ますます")):
            u=unit("src-fixture",word=word,reading=reading,audio="native.mp3")
            lex.complete(u)
            self.assertEqual(u.reading,expected)
            self.assertEqual(u.audio,"native.mp3")
        u=unit("src-unknown",word="架空",reading="かくうかくう")
        lex.complete(u)
        self.assertEqual(u.reading,"かくうかくう")
        self.assertIn("review:possible_repeated_reading",u.issues)

    def test_repaired_reading_deduplicates_before_tasks(self):
        lex=Lexicon([], {"季節"})
        lex.readings["季節"].add("きせつ")
        a=unit("src-a",word="季節",reading="きせつきせつ",en="season",es="",
               example="季節が変わる。",example_es="")
        b=unit("src-b",word="季節",reading="きせつ",en="season",es="Estación",
               example="季節が変わる。",example_es="Cambia la estación.")
        rows=consolidate([a,b],[],lex,{})
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0][0].reading,"きせつ")
        self.assertEqual(rows[0][0].es,"Estación")

    def test_latin_abbreviation_requires_japanese_reading_and_matching_example(self):
        jr = unit("jr", word="ＪＲ", reading="じぇいあーる", example="通勤にJRを使う。")
        self.assertEqual(jr.problems(), [])
        self.assertIn("missing_japanese", jr.model_copy(update={"reading": ""}).problems())
        self.assertIn("missing_japanese", jr.model_copy(update={"example": "電車で通う。"}).problems())

    def test_bilingual_exact_merge(self):
        en=unit("src-en",es="",example_es="",audio="native.mp3",example_audio="sentence.mp3")
        es=unit("src-es",en="",example_en="")
        rows=consolidate([en,es],[],Lexicon([],{"食べる"}),{})
        self.assertEqual(len(rows),1)
        u,_=rows[0]
        self.assertEqual((u.en,u.es,u.example_es),("To eat","Comer","Como pan."))
        self.assertEqual(u.audio,"native.mp3")
        self.assertEqual(u.example_audio,"sentence.mp3")
        self.assertFalse(tasks_for([(u,rows[0][1],False)]))

    def test_conflicting_senses_not_merged(self):
        a=unit("a")
        b=unit("b",en="To live on",es="Vivir de",example="絵を描いて食べる。",example_es="Vivo de pintar.")
        self.assertFalse(exact_match(a,b))
        rows=consolidate([a,b],[],Lexicon([],{"食べる"}),{})
        self.assertEqual(len(rows),2)
        self.assertEqual(tasks_for([(u,f,False) for u,f in rows])[0][0]["type"],"resolve")

    def test_distinct_readings_remain_distinct(self):
        a=unit("a",word="開く",reading="あく")
        b=unit("b",word="開く",reading="ひらく")
        self.assertFalse(exact_match(a,b))

    def test_completion_is_idempotent(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            cat=Catalog(root/"catalog.sqlite")
            try:
                with cat.db:
                    cat.put(unit("a",es="",example_es="",audio="word.mp3",example_audio="ex.mp3"),"word:食べる")
                task=tasks_for(cat.rows())[0][0]
                dump_jsonl(root/"enrichment/completed/a.jsonl",
                           [{"id":task["id"],"set":{"es":"Comer","example_es":"Como pan."}}])
                self.assertEqual(cat.import_results(root),1)
                self.assertEqual(cat.import_results(root),0)
                self.assertEqual(cat.pending(root),(0,0))
                u=cat.ready()[0]
                self.assertEqual((u.audio,u.example_audio),("word.mp3","ex.mp3"))
            finally:
                cat.close()

    def test_changed_sentence_invalidates_media(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            cat=Catalog(root/"catalog.sqlite")
            try:
                with cat.db:
                    cat.put(unit("a",example_es="",example_en="Old",example_audio="old.mp3",image="old.png"),"word:食べる")
                task=tasks_for(cat.rows())[0][0]
                dump_jsonl(root/"enrichment/completed/a.jsonl",
                           [{"id":task["id"],"set":{"example":"魚を食べる。","example_es":"Como pescado.","example_en":"I eat fish."}}])
                self.assertEqual(cat.import_results(root),1)
                u=cat.ready()[0]
                self.assertEqual((u.example_audio,u.image),("",""))
            finally:
                cat.close()

    def test_explicit_semantic_merge(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            cat=Catalog(root/"catalog.sqlite")
            try:
                with cat.db:
                    cat.put(unit("a"),"word:食べる")
                    cat.put(unit("b",en="Eat food",sources=["deck:B"]),"word:食べる")
                task=tasks_for(cat.rows())[0][0]
                dump_jsonl(root/"enrichment/completed/a.jsonl",
                           [{"id":task["id"],"units":[{"id":"a"}],"remove":["b"],"reason":"Same learning objective"}])
                self.assertEqual(cat.import_results(root),1)
                self.assertEqual(cat.pending(root),(0,0))
                self.assertEqual([u.id for u in cat.ready()],["a"])
                self.assertIn("deck:B",cat.ready()[0].sources)
            finally:
                cat.close()

    def test_bad_result_rolls_back(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            cat=Catalog(root/"catalog.sqlite")
            try:
                with cat.db:
                    cat.put(unit("a",es=""),"word:食べる")
                task=tasks_for(cat.rows())[0][0]
                dump_jsonl(root/"enrichment/completed/a.jsonl",[{"id":task["id"],"set":{"es":""}}])
                with self.assertRaises(ValueError):
                    cat.import_results(root)
                self.assertEqual(cat.rows()[0][0].es,"")
                self.assertEqual(len(tasks_for(cat.rows())),1)
            finally:
                cat.close()
