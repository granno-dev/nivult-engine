import os
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from nivult.ats import language_detector, lingua, lingue_richieste

TESTO_INGESE = (
    "We are looking for a senior software engineer to join our international team. "
    "You will design and build reliable distributed systems with Python and cloud technologies. "
    "Our engineers work together, review code, write tests and improve the platform every day. "
    "We offer flexible working hours and the opportunity to learn from experienced colleagues."
)
TESTO_MISTO = (
    "We are looking for a software engineer to join our team and build reliable systems. "
    "Wir suchen eine Softwareentwicklerin für unser Team und freuen uns auf Ihre Bewerbung. "
    "You will work with experienced colleagues and improve our products every day. "
    "Sie arbeiten mit erfahrenen Kollegen zusammen und verbessern unsere Produkte jeden Tag."
)


@pytest.fixture(autouse=True)
def nessuna_rete(monkeypatch):
    def bloccata(*args, **kwargs):
        raise AssertionError("accesso di rete nei test offline")

    monkeypatch.setattr(socket, "create_connection", bloccata)
    monkeypatch.setattr(socket, "getaddrinfo", bloccata)
    monkeypatch.setattr(socket.socket, "connect", bloccata)
    monkeypatch.setattr(socket.socket, "connect_ex", bloccata)
    monkeypatch.setattr(httpx.Client, "request", bloccata)
    monkeypatch.setattr(httpx.AsyncClient, "request", bloccata)


def _valore(nome, confidenza):
    return SimpleNamespace(language=SimpleNamespace(name=nome), value=confidenza)


def _parte(nome, parole):
    return SimpleNamespace(language=SimpleNamespace(name=nome), word_count=parole)


class DetectorFinto:
    def __init__(self, valori, rilevata="ENGLISH", parti=()):
        self.valori = valori
        self.rilevata = SimpleNamespace(name=rilevata) if rilevata else None
        self.parti = parti

    def detect_multiple_languages_of(self, testo):
        return self.parti

    def detect_language_of(self, testo):
        return self.rilevata

    def compute_language_confidence_values(self, testo):
        return self.valori


def test_detector_reale_inglese_tech_html_url_sigle_e_singleton():
    testo = (
        "<style>hidden</style><p>API AWS SQL CI/CD " + TESTO_INGESE
        + " Visit https://example.com/jobs or write jobs@example.com.</p>"
    )
    pulito = language_detector.pulisci(testo)
    assert "<p>" not in pulito
    assert "hidden" not in pulito
    assert "https" not in pulito
    assert "jobs@example.com" not in pulito
    assert "API" not in pulito
    assert "AWS" not in pulito
    assert "SQL" not in pulito
    assert language_detector.rileva(testo) == "en"
    assert language_detector._get_detector() is language_detector._get_detector()
    assert 25 <= len(language_detector.LINGUE_SUPPORTATE) <= 35


def test_detector_reale_corto_non_rilevabile_e_misto():
    assert language_detector.rileva("This is a short English description.") is None
    assert language_detector.rileva("xxx " * 80) is None
    assert language_detector.rileva(TESTO_MISTO) is None


def test_nessun_override_dal_requisito_tedesco_e_campo_separato_invariato():
    testo = TESTO_INGESE + " Fluent German is required for this role."
    assert lingua.rileva(testo) == "en"
    assert lingua.estrai("Senior engineer", testo) == "en"
    assert lingue_richieste.estrai(testo) == ["de"]


def test_rileva_ed_estrai_condividono_lo_stesso_detector(monkeypatch):
    chiamate = []

    def finto(testo):
        chiamate.append(testo)
        return "en"

    monkeypatch.setattr(language_detector, "rileva", finto)
    assert lingua.rileva("descrizione") == "en"
    assert lingua.estrai("titolo ignorato", "descrizione") == "en"
    assert chiamate == ["descrizione", "descrizione"]


@pytest.mark.parametrize(
    ("valori", "atteso"),
    [
        ([_valore("ENGLISH", 0.90), _valore("GERMAN", 0.05)], "en"),
        ([_valore("ENGLISH", 0.74), _valore("GERMAN", 0.70)], None),
        ([_valore("ENGLISH", 0.60), _valore("GERMAN", 0.01)], None),
        ([_valore("ENGLISH", 0.80), _valore("GERMAN", 0.61)], None),
        ([], None),
    ],
)
def test_mock_confidenza_e_margine_top1_top2(monkeypatch, valori, atteso):
    monkeypatch.setattr(
        language_detector, "_get_detector", lambda: DetectorFinto(valori))
    assert language_detector.rileva(TESTO_INGESE) == atteso


def test_mock_testo_misto_fallisce_chiuso_anche_con_confidenza_alta(monkeypatch):
    detector = DetectorFinto(
        [_valore("ENGLISH", 0.99), _valore("GERMAN", 0.01)],
        parti=[_parte("ENGLISH", 18), _parte("GERMAN", 14)],
    )
    monkeypatch.setattr(language_detector, "_get_detector", lambda: detector)
    assert language_detector.rileva(TESTO_INGESE) is None


def test_mock_detector_non_rilevabile_o_incoerente(monkeypatch):
    detector = DetectorFinto([_valore("ENGLISH", 0.99)], rilevata=None)
    monkeypatch.setattr(language_detector, "_get_detector", lambda: detector)
    assert language_detector.rileva(TESTO_INGESE) is None

    detector = DetectorFinto([_valore("ENGLISH", 0.99)], rilevata="GERMAN")
    monkeypatch.setattr(language_detector, "_get_detector", lambda: detector)
    assert language_detector.rileva(TESTO_INGESE) is None


def test_mock_errori_di_import_e_rilevamento_falliscono_chiusi(monkeypatch):
    def assente():
        raise ImportError("lingua non installata")

    monkeypatch.setattr(language_detector, "_get_detector", assente)
    assert language_detector.rileva(TESTO_INGESE) is None

    class Rotto(DetectorFinto):
        def compute_language_confidence_values(self, testo):
            raise RuntimeError("modello corrotto")

    rotto = Rotto([_valore("ENGLISH", 0.99)])
    monkeypatch.setattr(language_detector, "_get_detector", lambda: rotto)
    assert language_detector.rileva(TESTO_INGESE) is None


def test_soglie_minime_non_costruiscono_il_detector(monkeypatch):
    def vietato():
        raise AssertionError("il detector non deve essere costruito")

    monkeypatch.setattr(language_detector, "_get_detector", vietato)
    assert language_detector.rileva("short text") is None
    assert language_detector.rileva("abcdefghijklmnopqrstuvwxyz " * 11) is None


def test_detector_lazy_singleton(monkeypatch):
    costruito = DetectorFinto([])
    chiamate = []

    def costruisci():
        chiamate.append(True)
        return costruito

    monkeypatch.setattr(language_detector, "_DETECTOR", None)
    monkeypatch.setattr(language_detector, "_costruisci_detector", costruisci)
    assert language_detector._get_detector() is costruito
    assert language_detector._get_detector() is costruito
    assert chiamate == [True]


def test_import_veramente_lazy_anche_su_testo_corto():
    radice = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    env["PYTHONPATH"] = str(radice / "src")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    codice = (
        "import sys\n"
        "from nivult.ats import language_detector as modulo\n"
        "assert 'lingua' not in sys.modules\n"
        "assert modulo.rileva('too short') is None\n"
        "assert 'lingua' not in sys.modules\n"
    )
    subprocess.run(
        [sys.executable, "-c", codice],
        cwd=radice,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )


def test_builder_usa_subset_low_memory_e_minimum_relative_distance(monkeypatch):
    class BuilderFinto:
        lingue = ()
        low_memory = False
        distanza = None

        @classmethod
        def from_languages(cls, *lingue):
            cls.lingue = lingue
            return cls()

        def with_low_accuracy_mode(self):
            type(self).low_memory = True
            return self

        def with_minimum_relative_distance(self, distanza):
            type(self).distanza = distanza
            return self

        def build(self):
            return "detector"

    lingua_finta = SimpleNamespace(
        Language=SimpleNamespace(**{nome: nome for nome in language_detector._CODICI}),
        LanguageDetectorBuilder=BuilderFinto,
    )
    monkeypatch.setitem(sys.modules, "lingua", lingua_finta)
    assert language_detector._costruisci_detector() == "detector"
    assert 25 <= len(BuilderFinto.lingue) <= 35
    assert BuilderFinto.low_memory is True
    assert BuilderFinto.distanza == language_detector.MIN_MARGINE
