import unittest
from jas.bulk import Lexicon, consolidate, group_units, compatible, candidates_for, deck_proposal, decision
from jas.model import Unit

def entry(eid, forms, readings, senses):
    return {"id":eid,
            "kanji":[{"text":f,"common":True} for f in forms],
            "kana":[{"text":r,"common":True,"appliesToKanji":["*"]} for r in readings],
            "sense":senses}

def sense(en,es,kanji=None,readings=None,misc=None):
    return {"partOfSpeech":["n"],"appliesToKanji":kanji or ["*"],
            "appliesToKana":readings or ["*"],"misc":misc or [],
            "gloss":[{"lang":"eng","text":en}]+([{"lang":"spa","text":es}] if es else [])}

def unit(uid,word="学校",reading="がっこう",**kw):
    return Unit(id=uid,word=word,reading=reading,**kw)

def run(raw,anchors,lex,prior=None):
    return consolidate(raw,{u.id:u for u in anchors},lex,prior or {},{}, {},lambda *_:True)

class BulkTests(unittest.TestCase):
    def test_multilingual_sense_alignment(self):
        lex=Lexicon([entry("1",["学校"],["がっこう"],[sense("school",""),sense("academy","academia")])],{"学校"})
        self.assertEqual(lex.match(unit("a",en="school"))["es"],[])
        self.assertEqual(lex.match(unit("a",en="academy"))["es"],["academia"])

    def test_distinct_readings_are_never_auto_merged(self):
        lex=Lexicon([entry("1",["開く"],["あく","ひらく"],[
            sense("open","abrirse",readings=["あく"]),
            sense("open","abrir",readings=["ひらく"])])],{"開く"})
        a=unit("a","開く","あく",en="open")
        b=unit("b","開く","ひらく",en="open")
        self.assertFalse(compatible(a,b,lex))
        self.assertEqual(len(group_units([a,b],{},lex,{})),1)
        self.assertNotEqual(lex.match(a)["id"],lex.match(b)["id"])

    def test_variants_with_same_sense_reuse_one_unit(self):
        lex=Lexicon([entry("1",["学校","學校"],["がっこう"],[sense("school","escuela")])],{"学校","學校"})
        a=unit("a",example="学校に行く。",example_es="Voy a la escuela.",sources=["Jiten"])
        b=unit("b","學校",sources=["Jiten"])
        anchor=unit("c",en="school",es="escuela",pos="Sustantivo",example=a.example,
                    example_es=a.example_es,status="accept")
        selected,auto,groups,tasks=run([a,b],[anchor],lex)
        self.assertEqual(set(selected),{"c"})
        self.assertEqual(set(auto),{"a","b"})
        self.assertIn("identity_exception",auto["b"])
        self.assertFalse(tasks)

    def test_multisense_corpus_not_certified_by_one_anchor(self):
        lex=Lexicon([entry("1",["学校"],["がっこう"],[sense("school","escuela"),sense("academy","academia")])],{"学校"})
        a=unit("a",sources=["Jiten"])
        anchor=unit("c",en="school",es="escuela",pos="Sustantivo",example="学校に行く。",
                    example_es="Voy a la escuela.",status="accept")
        selected,auto,groups,tasks=run([a],[anchor],lex)
        self.assertEqual(auto,{})
        self.assertEqual(groups[0]["pending_ids"],["a"])
        self.assertEqual(tasks[0]["category"],"resolve")

    def test_missing_translation_queues_once_for_variant_group(self):
        lex=Lexicon([entry("1",["学校","學校"],["がっこう"],[sense("school","")])],{"学校","學校"})
        a=unit("a",example="学校に行く。",example_es="Voy a la escuela.",sources=["Jiten"])
        b=unit("b","學校",sources=["Jiten"])
        selected,auto,groups,tasks=run([a,b],[],lex)
        self.assertEqual(len(selected),1)
        self.assertEqual(auto,{})
        self.assertEqual(len(tasks),1)
        self.assertEqual(tasks[0]["category"],"translate")
        self.assertEqual(len(groups[0]["suggested_decisions"]),2)

    def test_existing_decision_preserved(self):
        lex=Lexicon([entry("1",["学校"],["がっこう"],[sense("school","escuela")])],{"学校"})
        a=unit("a",sources=["deck:Kaishi"],en="school")
        b=unit("b",en="school",es="escuela",pos="Sustantivo",example="学校に行く。",
               example_es="Voy a la escuela.",status="accept")
        prior={"a":{"candidate_id":"a","target_ids":["b"],"disposition":"merge","reason":"reviewed"}}
        selected,auto,groups,tasks=run([a],[b],lex,prior)
        self.assertEqual(auto,prior)
        self.assertEqual(set(selected),{"b"})
        self.assertFalse(tasks)

    def test_missing_dictionary_match_preserves_deck_example(self):
        lex=Lexicon([],{"学校"})
        a=unit("a",sources=["deck:Core"],en="school building",pos="Sustantivo",
               example="学校に行く。",example_es="Voy a la escuela.",audio="native.mp3")
        selected,auto,groups,tasks=run([a],[],lex)
        p=next(iter(selected.values()))
        self.assertEqual(p.audio,"native.mp3")
        self.assertEqual(p.example,a.example)
        self.assertEqual(p.en,a.en)
        self.assertEqual(tasks[0]["category"],"translate")
        self.assertEqual(groups[0]["suggested_decisions"][0]["candidate_id"],"a")

class SemanticPatchTests(unittest.TestCase):
    def test_translation_preserves_audio(self):
        from jas.semantic import apply_patch
        u=Unit(id="a",word="学校",reading="がっこう",en="school",pos="Sustantivo",
               example="学校に行く。",audio="a.mp3",example_audio="b.mp3")
        v=apply_patch(u,{"id":"a","expect_word":"学校","expect_example":"学校に行く。",
                         "set":{"es":"Escuela","example_es":"Voy a la escuela."}})
        self.assertEqual((v.audio,v.example_audio,v.status),("a.mp3","b.mp3","accept"))

    def test_changed_example_invalidates_media(self):
        from jas.semantic import apply_patch
        u=Unit(id="a",word="学校",reading="がっこう",en="school",es="Escuela",pos="Sustantivo",
               example="学校に行く。",example_es="Voy a la escuela.",example_audio="b.mp3",image="c.webp")
        v=apply_patch(u,{"id":"a","expect_word":"学校","expect_example":"学校に行く。",
                         "set":{"example":"学校は近い。","example_es":"La escuela está cerca."}})
        self.assertEqual((v.example_audio,v.image,v.status),("","","accept"))

if __name__=="__main__":
    unittest.main()
