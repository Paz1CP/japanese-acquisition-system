import tempfile
import unittest
import wave
from pathlib import Path
from jas.model import Unit, sha_file, validate_units
from jas.export import build

class AnkiRoundtrip(unittest.TestCase):
    def test_four_modalities_and_clean_restore(self):
        project=Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            work=root/".work"
            store=work/"media"
            store.mkdir(parents=True)
            (root/"templates").mkdir()
            (root/"templates/card.css").write_bytes((project/"templates/card.css").read_bytes())
            wav=store/"fixture.wav"
            with wave.open(str(wav),"wb") as f:
                f.setnchannels(1)
                f.setsampwidth(2)
                f.setframerate(24000)
                f.writeframes(b"\x00\x00"*2400)
            name=sha_file(wav)+".wav"
            wav.rename(store/name)
            common=dict(status="accept",audio=name,example_audio=name)
            units=[
                Unit(id="test-v",word="置く",reading="おく",es="Poner",en="Put",pos="Verbo godan",
                     example="本を置く。",example_es="Dejo un libro.",**common),
                Unit(id="test-i",kind="interpretation",word="学校で勉強する。",target="で",
                     prompt="¿Qué función cumple で?",answer="Lugar de acción",formula="Lugar + で + acción",
                     explanation="Sitúa la actividad.",example="家で読む。",example_es="Leo en casa.",
                     module="02. Particles",**common),
                Unit(id="test-t",kind="transformation",word="食べる",prompt="Forma て",answer="食べて",
                     formula="Quitar る + て",explanation="Añade て a la raíz.",example="パンを食べて。",
                     example_es="Come pan.",module="04. Conjugation",**common),
                Unit(id="test-e",kind="expression",word="仕方がない",reading="しかたがない",
                     es="No hay remedio",en="It can't be helped",intent="Aceptar",register="Neutro",
                     example="雨だから仕方がない。",example_es="Llueve, no hay remedio.",**common),
            ]
            cfg={"project":{"deck_root":"Japanese"},"study":{"new_per_day":100,"review_per_day":9999,
                 "desired_retention":0.9,"maximum_interval":36500}}
            result=build(root,cfg,work,validate_units(units))
            self.assertEqual(result["notes"],4)
            self.assertEqual(result["cards"],4)
            self.assertTrue((root/"dist/Japanese.colpkg").is_file())
            self.assertTrue((root/"dist/Japanese.apkg").is_file())
