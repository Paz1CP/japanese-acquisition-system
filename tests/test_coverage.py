import json
import tempfile
import unittest
from pathlib import Path

from jas.model import Unit, dump_jsonl
from jas.coverage import load_decisions, materialize_release, verify_decisions

class CoverageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.original = [Unit(id="a",word="学校"), Unit(id="b",word="學校")]

    def tearDown(self):
        self.temp.cleanup()

    def write(self, rows):
        (self.root/"candidate-decisions.jsonl").write_text(
            "\n".join(json.dumps(row,ensure_ascii=False) for row in rows),encoding="utf-8")

    def test_incomplete_ledger_is_blocked(self):
        self.write([dict(candidate_id="a",disposition="accept",target_id="a",reason="Modern standard form")])
        with self.assertRaisesRegex(ValueError,"1 source decisions missing"):
            load_decisions(self.root,self.original)

    def test_missing_translation_is_not_exclusion(self):
        self.write([dict(candidate_id="a",disposition="accept",target_id="a",reason="Reviewed"),
                    dict(candidate_id="b",disposition="exclude",reason="Missing Spanish",reason_code="missing_translation")])
        with self.assertRaisesRegex(ValueError,"Invalid exclusion"):
            load_decisions(self.root,self.original)

    def test_merge_requires_real_exported_target(self):
        self.write([dict(candidate_id="a",disposition="accept",target_id="a",reason="Standard spelling"),
                    dict(candidate_id="b",disposition="merge",target_id="a",reason="Equivalent historical spelling",
                         identity_exception="學 is the historical form of 学 in this word.")])
        decisions=load_decisions(self.root,self.original)
        result=[Unit(id="a",word="学校",status="accept"),Unit(id="b",word="學校",status="defer")]
        coverage=verify_decisions(self.original,result,decisions)
        self.assertEqual(coverage["decided"],2)
        self.assertEqual(result[1].status,"drop")
        result[0].status="defer"
        with self.assertRaisesRegex(ValueError,"unavailable learning unit"):
            verify_decisions(self.original,result,decisions)

    def test_merge_does_not_collapse_different_readings_without_an_explanation(self):
        source = Unit(id="s", word="開く", reading="あく")
        target = Unit(id="t", word="開く", reading="ひらく", status="accept")
        self.write([dict(candidate_id="s", disposition="merge", target_ids=["t"],
                         reason="Both written as 開く")])
        with self.assertRaisesRegex(ValueError, "Changed reading needs an explanation"):
            verify_decisions([source], [target], load_decisions(self.root, [source]))

    def test_authoritative_dataset_supports_multiple_senses_and_tracked_authored_units(self):
        original = [Unit(id="s", word="掛ける", reading="かける")]
        units = [
            Unit(id="s", word="掛ける", reading="かける", context="衣類", status="accept"),
            Unit(id="second", word="掛ける", reading="かける", context="電話", status="accept"),
            Unit(id="authored", word="通話", status="accept"),
        ]
        self.write([dict(candidate_id="s", disposition="accept", target_ids=["s", "second"],
                         reason="Hanging an object and making a call are separate objectives.")])
        dump_jsonl(self.root / "learning-units.jsonl", (u.model_dump() for u in units))
        with self.assertRaisesRegex(ValueError, "explicitly approved as authored"):
            materialize_release(self.root, original, [])
        result, coverage = materialize_release(self.root, original, ["authored"])
        self.assertEqual(result, units)
        self.assertEqual(coverage["decided"], 1)
