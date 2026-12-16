import unittest
from jas.model import Unit,plain,kana,validate_units,stable_id
from jas.transform import merge, exact_match
from jas.render import make_fields,grammar_templates

def vocab(id="x",**kw):
    d=dict(id=id,word="置く",reading="おく",es="Poner",en="To put",
           example="本を置く。",example_es="Dejo el libro.",pos="v5k")
    d.update(kw)
    return Unit(**d)

class ModelTests(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(plain("<ruby>置<rt>お</rt></ruby>く[sound:a.mp3]"),"置く")
        self.assertEqual(kana("オク"),"おく")
    def test_stable(self):
        self.assertEqual(stable_id("置く","おく"),stable_id("置く","おく"))
        self.assertNotEqual(stable_id("開く","あく"),stable_id("開く","ひらく"))
    def test_duplicate(self):
        with self.assertRaises(ValueError):
            validate_units([vocab("a"),vocab("b")])
    def test_prerequisites(self):
        a=vocab("a",order=20)
        b=vocab("b",word="飲む",reading="のむ",order=1,prerequisites=["a"])
        self.assertEqual([u.id for u in validate_units([b,a])],["a","b"])
        a.prerequisites=["b"]
        with self.assertRaisesRegex(ValueError,"Cyclic"):
            validate_units([a,b])
    def test_missing(self):
        with self.assertRaises(ValueError):
            validate_units([vocab(es="")])
    def test_flagged_unit(self):
        with self.assertRaises(ValueError):
            validate_units([vocab(issues=["review:semantic_conflict"])])
    def test_no_cross_sentence_media(self):
        a=vocab("a",audio="a.mp3",example="本を置く。",example_audio="")
        b=vocab("b",example="荷物を置く。",example_audio="b.mp3",audio="")
        self.assertTrue(exact_match(a,b))
        u=merge(a,b)
        self.assertEqual(u.example,"本を置く。")
        self.assertEqual(u.example_audio,"")
    def test_render_escaped(self):
        u=vocab(example="本を置く。 <script>x</script>")
        f=make_fields(u,1)
        self.assertNotIn("<script>",f["Example"])
        self.assertIn("<span class='target'>置く</span>",f["Example"])
    def test_template_guard(self):
        t=grammar_templates()
        self.assertIn("{{#InterpretPrompt}}",t[0][1])
        self.assertIn("{{#TransformPrompt}}",t[1][1])
        self.assertNotIn("{{Audio}}",t[1][1])

if __name__=="__main__":
    unittest.main()
