import unittest

from jas.model import Unit
from jas.curation import mono_pair, exact_spanish_index, exact_spanish_match, materialize_manual

class CurationTests(unittest.TestCase):
    def test_mono_pair_rejects_mixed_entries_and_multiple_senses(self):
        base=Unit(id="x",word="学校",reading="がっこう")
        a={"kind":"dictionary_en","entry":"1","gloss":"school","pos":"n","misc":[]}
        b={"kind":"dictionary_es","entry":"1","gloss":"escuela","pos":"n","misc":[]}
        base.candidates=[a,b]
        self.assertIsNotNone(mono_pair(base))
        base.candidates=[a,dict(b,entry="2")]
        self.assertIsNone(mono_pair(base))
        base.candidates=[a,b,dict(a,gloss="other sense")]
        self.assertIsNone(mono_pair(base))

    def test_exact_translation_requires_same_sentence(self):
        a=Unit(id="x",word="書く",reading="かく",example="名前を書く。")
        b=Unit(id="y",word="書く",reading="かく",example="名前を書く",en="Escribir",example_en="Escribo el nombre.")
        idx=exact_spanish_index([b])
        self.assertEqual(exact_spanish_match(a,idx)[1:3],("Escribir","Escribo el nombre."))
        a.example="手紙を書く。"
        self.assertIsNone(exact_spanish_match(a,idx))

    def test_manual_preserves_media_only_for_aligned_sentence(self):
        a=Unit(id="x",word="書く",reading="かく",example="名前を書く。",
               audio="a.mp3",example_audio="b.mp3",image="c.jpg")
        row=dict(word="書く",reading="かく",es="Escribir",en="Write",pos="Verbo godan",
                 example="名前を書く",example_es="Escribo el nombre.",level=1)
        u=materialize_manual(row,{("書く","かく"):[a]},set())
        self.assertEqual((u.id,u.audio,u.example_audio,u.image),("x","a.mp3","b.mp3","c.jpg"))
        row["example"]="手紙を書く。"
        v=materialize_manual(row,{("書く","かく"):[a]},set())
        self.assertEqual((v.example_audio,v.image),("",""))

if __name__ == "__main__":
    unittest.main()
