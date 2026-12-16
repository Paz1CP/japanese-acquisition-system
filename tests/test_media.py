import json
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from jas.media import Voicevox


class VoicevoxTests(unittest.TestCase):
    def test_rejects_missing_or_mismatched_style_before_synthesis(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config_path = Path(__file__).resolve().parents[1] / "config.toml"
            with config_path.open("rb") as source:
                cfg = tomllib.load(source)["voicevox"]

            for speakers in (
                [],
                [{"name": "別の話者", "styles": [{"name": "ノーマル", "id": 8}]}],
                [{"name": "春日部つむぎ", "styles": [{"name": "別のスタイル", "id": 8}]}],
            ):
                with self.subTest(speakers=speakers):
                    tts = Voicevox(cfg, root / "media", root / "cache")
                    with patch.object(tts, "request", return_value=json.dumps(speakers)) as request:
                        with self.assertRaisesRegex(ValueError, "did not verify"):
                            tts.synth("日本語", "にほんご")
                        request.assert_called_once_with("/speakers")
                    self.assertIsNone(tts.voice)
                    self.assertEqual(list(tts.cache.iterdir()), [])

    def test_resolves_style_id_dynamically(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            with (Path(__file__).resolve().parents[1]/"config.toml").open("rb") as f:
                cfg=tomllib.load(f)["voicevox"]
            speakers=[{"name":"春日部つむぎ","speaker_uuid":"fixture","version":"1",
                       "styles":[{"name":"ノーマル","id":123}]}]
            tts=Voicevox(cfg,root/"media",root/"cache")
            with patch.object(tts,"request",side_effect=[json.dumps(speakers),json.dumps("fixture")]):
                tts.init()
            self.assertEqual(tts.voice["style_id"],123)
