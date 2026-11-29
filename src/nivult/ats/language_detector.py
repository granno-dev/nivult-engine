"""Rilevamento offline e fail-closed della lingua del testo degli annunci."""
from __future__ import annotations

import html
import logging
import math
import re
import threading

log = logging.getLogger("nivult.ats.language_detector")

MIN_CARATTERI = 120
MIN_PAROLE = 12
MIN_CONFIDENZA = 0.65
MIN_MARGINE = 0.20
_MASSIMO_CARATTERI = 12000

_CODICI = {
    "ARABIC": "ar",
    "BOKMAL": "no",
    "CHINESE": "zh",
    "CZECH": "cs",
    "DANISH": "da",
    "DUTCH": "nl",
    "ENGLISH": "en",
    "ESTONIAN": "et",
    "FINNISH": "fi",
    "FRENCH": "fr",
    "GERMAN": "de",
    "GREEK": "el",
    "HEBREW": "he",
    "HINDI": "hi",
    "HUNGARIAN": "hu",
    "INDONESIAN": "id",
    "ITALIAN": "it",
    "JAPANESE": "ja",
    "KOREAN": "ko",
    "LATVIAN": "lv",
    "LITHUANIAN": "lt",
    "POLISH": "pl",
    "PORTUGUESE": "pt",
    "ROMANIAN": "ro",
    "RUSSIAN": "ru",
    "SLOVAK": "sk",
    "SLOVENE": "sl",
    "SPANISH": "es",
    "SWEDISH": "sv",
    "THAI": "th",
    "TURKISH": "tr",
    "UKRAINIAN": "uk",
    "VIETNAMESE": "vi",
}
LINGUE_SUPPORTATE = frozenset(_CODICI.values())

_SCRIPT_STYLE = re.compile(
    r"<(script|style)\b[^>]*>.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
_TAG = re.compile(r"<[^>]*>", re.DOTALL)
_URL = re.compile(r"\b(?:https?://|ftp://|www\.)\S+", re.IGNORECASE)
_EMAIL = re.compile(r"\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b", re.IGNORECASE)
_SIGLA = re.compile(r"(?<!\w)[A-ZÀ-Þ]{2,}(?:[/_+&.-][A-ZÀ-Þ0-9]+)*(?!\w)")
_PAROLA = re.compile(r"[^\W\d_]+(?:['’\-][^\W\d_]+)*", re.UNICODE)
_SPAZI = re.compile(r"\s+")

_DETECTOR = None
_LOCK = threading.Lock()


def pulisci(testo: str | None) -> str:
    """Rimuove markup, riferimenti web e sigle che non aiutano il detector."""
    if not isinstance(testo, str) or not testo:
        return ""
    pulito = html.unescape(html.unescape(testo))
    pulito = _SCRIPT_STYLE.sub(" ", pulito)
    pulito = _URL.sub(" ", pulito)
    pulito = _EMAIL.sub(" ", pulito)
    pulito = _TAG.sub(" ", pulito)
    pulito = _SIGLA.sub(" ", pulito)
    return _SPAZI.sub(" ", pulito).strip()[:_MASSIMO_CARATTERI]


def _costruisci_detector():
    from lingua import Language, LanguageDetectorBuilder

    lingue = [getattr(Language, nome) for nome in _CODICI]
    return (
        LanguageDetectorBuilder.from_languages(*lingue)
        .with_low_accuracy_mode()
        .with_minimum_relative_distance(MIN_MARGINE)
        .build()
    )


def _get_detector():
    global _DETECTOR
    if _DETECTOR is None:
        with _LOCK:
            if _DETECTOR is None:
                _DETECTOR = _costruisci_detector()
    return _DETECTOR


def _codice(lingua) -> str | None:
    nome = getattr(lingua, "name", None)
    return _CODICI.get(nome)


def rileva(
    testo: str | None,
    *,
    min_caratteri: int = MIN_CARATTERI,
    min_parole: int = MIN_PAROLE,
    min_confidenza: float = MIN_CONFIDENZA,
    min_margine: float = MIN_MARGINE,
) -> str | None:
    """Restituisce ISO 639-1 solo con testo sufficiente e predizione netta."""
    pulito = pulisci(testo)
    if len(pulito) < min_caratteri or len(_PAROLA.findall(pulito)) < min_parole:
        return None
    try:
        detector = _get_detector()
        parti = detector.detect_multiple_languages_of(pulito)
        parole_per_lingua: dict[str, int] = {}
        for parte in parti:
            codice_parte = _codice(parte.language)
            if codice_parte is not None:
                parole_per_lingua[codice_parte] = (
                    parole_per_lingua.get(codice_parte, 0) + parte.word_count
                )
        if sum(conteggio >= min_parole for conteggio in parole_per_lingua.values()) > 1:
            return None
        rilevata = detector.detect_language_of(pulito)
        if rilevata is None:
            return None
        valori = sorted(
            detector.compute_language_confidence_values(pulito),
            key=lambda valore: float(valore.value),
            reverse=True,
        )
        if not valori:
            return None
        primo = float(valori[0].value)
        secondo = float(valori[1].value) if len(valori) > 1 else 0.0
        if not all(math.isfinite(valore) for valore in (primo, secondo)):
            return None
        if not 0.0 <= primo <= 1.0 or not 0.0 <= secondo <= 1.0:
            return None
        if primo < min_confidenza or primo - secondo < min_margine:
            return None
        codice = _codice(valori[0].language)
        if codice is None or codice != _codice(rilevata):
            return None
        return codice
    except Exception:
        log.warning("rilevamento lingua non disponibile; esito fail-closed", exc_info=True)
        return None
