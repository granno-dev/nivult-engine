"""La sentinella: le quattro condizioni sul build company shadow (13/12/2026).

Dal 09 al 12/12 il build e' caduto tre notti di fila e nessuno ha chiamato.
Rete a quattro fili, tutti su file (il report JSON si scrive atomicamente e
solo al successo: la sua mtime E' l'ultimo build riuscito; ats-nightly.sh
conserva il report precedente e lo stato di ogni tentativo):

  «shadow build fermo»    l'ultimo RIUSCITO ha piu' di 26h;
  «shadow build errore»   l'ultimo tentativo e' finito in errore dopo l'ultimo
                          riuscito (un fallimento singolo non aspetta le 26h);
  «shadow build calo»     golden.total o input.claims in calo OLTRE il 2%
                          rispetto al build riuscito precedente (1,9% zitto);
  «scarti registro»       il report dichiara registro_senza_id_allarme
                          (circuit breaker: 50 righe o 1% delle candidate).

Pausa catena: durante la pausa e per il primo giro dopo (fino a un
tentativo finito dopo la scadenza, per al massimo 26h) niente falso
allarme — tranne «scarti registro», che racconta di un report gia'
scritto. Un build in corso zittisce fermo ed errore, non il calo.

Senza DB: _db() rifiuta di connettersi; si asserisce solo sulle chiavi
shadow, il resto dei controlli e' rumore ambientale del VPS (o assente).
"""
from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest

from nivult.ats import sentinella

FRA_40_ORE = str(int(time.time()) + 40 * 3600)
UN_MESENZA_FA = str(int(time.time()) - 30 * 86400)


def _report(golden: int = 222738, claims: int = 864881, allarme: bool = False) -> dict:
    ingresso = {"claims": claims, "registro_senza_id": 1,
                "registro_candidati": 15000}
    if allarme:
        ingresso["registro_senza_id"] = 63   # 51 borme + 12 ares
        ingresso["registro_senza_id_allarme"] = True
        ingresso["registro_senza_id_per_fonte"] = {"borme_openmercantil": 51,
                                                   "ares": 12}
    return {"report_version": "1.2.0", "input": ingresso,
            "golden": {"total": golden}}


def _iso_ore_fa(ore: float) -> str:
    return (datetime.now(UTC) - timedelta(hours=ore)).isoformat()


def _ambiente(tmp_path, monkeypatch, *, report=None, report_eta_h=None,
              prev=None, stato=None, pausa_contenuto="__assente__",
              in_corso=False) -> list:
    """_controlli() senza DB e senza rete; solo le condizioni shadow contano."""
    monkeypatch.setattr(sentinella, "_db",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no db")))
    monkeypatch.setattr(sentinella, "_env", dict)
    monkeypatch.setattr(sentinella, "_export_del_giorno", lambda *a, **k: None)
    monkeypatch.setattr(httpx, "get",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no rete")))
    monkeypatch.setattr(httpx, "post",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no rete")))

    def _run(cmd, *a, **k):
        stdout = "4242" if (in_corso and cmd[:2] == ["pgrep", "-f"]) else ""
        return SimpleNamespace(stdout=stdout, stderr="")

    monkeypatch.setattr(sentinella, "subprocess", SimpleNamespace(run=_run))
    # log della manutenzione vuoti: il giro-notturno resta fuori dal rumore
    cron_log = tmp_path / "ats-cron.log"
    cron_log.write_text("")
    monkeypatch.setattr(sentinella, "LOG_NIGHTLY_CRON", str(cron_log))
    monkeypatch.setattr(sentinella, "LOG_NIGHTLY", str(tmp_path / "ats-nightly.log"))
    # i file dello stato shadow vivono in tmp, come i costanti della pausa
    monkeypatch.setattr(sentinella, "SHADOW_REPORT",
                        str(tmp_path / "company-shadow-report.json"))
    monkeypatch.setattr(sentinella, "SHADOW_REPORT_PREV",
                        str(tmp_path / "company-shadow-report-prev.json"))
    monkeypatch.setattr(sentinella, "SHADOW_STATO",
                        str(tmp_path / "company-shadow-stato.json"))
    if report is not None:
        percorso = tmp_path / "company-shadow-report.json"
        percorso.write_text(json.dumps(report))
        if report_eta_h is not None:
            t = time.time() - report_eta_h * 3600
            os.utime(percorso, (t, t))
    if prev is not None:
        (tmp_path / "company-shadow-report-prev.json").write_text(json.dumps(prev))
    if stato is not None:
        (tmp_path / "company-shadow-stato.json").write_text(json.dumps(stato))
    pausa = tmp_path / "pausa-catena-fino"
    if pausa_contenuto != "__assente__":
        pausa.write_text(pausa_contenuto)
    monkeypatch.setattr(sentinella, "PAUSA_CATENA", str(pausa))
    return sentinella._controlli()


def _chiavi(cond) -> set:
    return {c.chiave for c in cond}


# ── freschezza: 26 ore ────────────────────────────────────────────────

def test_report_assente_o_rotto_nessun_allarme_shadow(tmp_path, monkeypatch):
    cond = _ambiente(tmp_path, monkeypatch)
    assert not _chiavi(cond) & {"shadow build fermo", "shadow build errore",
                                "shadow build calo", "scarti registro"}
    percorso = tmp_path / "company-shadow-report.json"
    percorso.write_text("{rotto")
    cond = _ambiente(tmp_path, monkeypatch)
    assert not _chiavi(cond) & {"shadow build fermo", "shadow build errore",
                                "shadow build calo", "scarti registro"}


def test_macchina_nuova_senza_report_ne_stato_nessun_incidente_ne_eccezione(
        tmp_path, monkeypatch, capsys):
    # chiamata diretta (senza il try/except di _controlli): qualunque
    # eccezione su file mancanti farebbe fallire qui il test
    assert sentinella._controlli_shadow(None) == []
    assert sentinella._controlli_shadow(time.time() + 3600) == []

    cond = _ambiente(tmp_path, monkeypatch)
    assert not _chiavi(cond) & {"shadow build fermo", "shadow build errore",
                                "shadow build calo", "scarti registro"}
    assert "controllo build shadow fallito" not in capsys.readouterr().out


@pytest.mark.parametrize("eta_h,suona", [
    (10, False),
    (25.9, False),
    (26.5, True),
    (50, True),
])
def test_freschezza_26h(tmp_path, monkeypatch, eta_h, suona):
    cond = _ambiente(tmp_path, monkeypatch, report=_report(),
                     report_eta_h=eta_h)
    assert ("shadow build fermo" in _chiavi(cond)) is suona


def test_build_in_corso_la_freschezza_tace(tmp_path, monkeypatch):
    # 27h dall'ultimo riuscito ma il build sta girando adesso: aspetta
    cond = _ambiente(tmp_path, monkeypatch, report=_report(),
                     report_eta_h=27, in_corso=True)
    assert "shadow build fermo" not in _chiavi(cond)


# ── errore fermo ──────────────────────────────────────────────────────

def test_errore_fermo_dopo_ultimo_riuscito(tmp_path, monkeypatch):
    # scenario del 12/12: riuscito la notte prima, il tentativo di ieri e'
    # fallito — non serve aspettare le 26h
    cond = _ambiente(tmp_path, monkeypatch, report=_report(),
                     report_eta_h=10,
                     stato={"tentativo_at": _iso_ore_fa(2), "esito": "errore"})
    chiavi = _chiavi(cond)
    assert "shadow build errore" in chiavi
    assert "shadow build fermo" not in chiavi
    dettaglio = next(c.dettaglio for c in cond if c.chiave == "shadow build errore")
    assert "fallito" in dettaglio


def test_errore_piu_riuscito_vecchio_due_incidenti(tmp_path, monkeypatch):
    # tre notti come il 09-12/12: riuscito 50h fa, tentativo 20h fa fallito
    cond = _ambiente(tmp_path, monkeypatch, report=_report(),
                     report_eta_h=50,
                     stato={"tentativo_at": _iso_ore_fa(20), "esito": "errore"})
    assert {"shadow build fermo", "shadow build errore"} <= _chiavi(cond)


def test_errore_vecchio_superato_da_riuscito_recente(tmp_path, monkeypatch):
    cond = _ambiente(tmp_path, monkeypatch, report=_report(),
                     report_eta_h=5,
                     stato={"tentativo_at": _iso_ore_fa(72), "esito": "errore"})
    assert "shadow build errore" not in _chiavi(cond)


def test_errore_ma_build_in_corso_tace(tmp_path, monkeypatch):
    cond = _ambiente(tmp_path, monkeypatch, report=_report(),
                     report_eta_h=10, in_corso=True,
                     stato={"tentativo_at": _iso_ore_fa(1), "esito": "errore"})
    assert "shadow build errore" not in _chiavi(cond)


# ── calo volumi: 2% ───────────────────────────────────────────────────

def test_calo_19_zitto_21_allarme(tmp_path, monkeypatch):
    prev = _report(golden=200000, claims=100000)
    # golden -1.9% (zitto), claims pari
    cond = _ambiente(tmp_path, monkeypatch, report=_report(golden=196200),
                     report_eta_h=5, prev=prev)
    assert "shadow build calo" not in _chiavi(cond)
    # golden -2.1% (allarme)
    cond = _ambiente(tmp_path, monkeypatch, report=_report(golden=195800),
                     report_eta_h=5, prev=prev)
    chiavi = _chiavi(cond)
    assert "shadow build calo" in chiavi
    dettaglio = next(c.dettaglio for c in cond if c.chiave == "shadow build calo")
    assert "golden" in dettaglio and "-2.1%" in dettaglio


def test_calo_su_claims_senza_golden(tmp_path, monkeypatch):
    prev = _report(golden=200000, claims=100000)
    cond = _ambiente(tmp_path, monkeypatch, report=_report(golden=200500,
                                                           claims=97000),
                     report_eta_h=5, prev=prev)
    dettaglio = next((c.dettaglio for c in cond if c.chiave == "shadow build calo"), "")
    assert "claims" in dettaglio and "golden" not in dettaglio


def test_calo_senza_report_prev_non_si_giudica(tmp_path, monkeypatch):
    cond = _ambiente(tmp_path, monkeypatch, report=_report(golden=100000),
                     report_eta_h=5)
    assert "shadow build calo" not in _chiavi(cond)


def test_crescita_mai_allarme(tmp_path, monkeypatch):
    prev = _report(golden=200000, claims=100000)
    cond = _ambiente(tmp_path, monkeypatch, report=_report(golden=260000,
                                                           claims=150000),
                     report_eta_h=5, prev=prev)
    assert "shadow build calo" not in _chiavi(cond)


# ── pausa catena ──────────────────────────────────────────────────────

def test_pausa_attiva_sopprime_fresco_ed_errore(tmp_path, monkeypatch):
    cond = _ambiente(tmp_path, monkeypatch, report=_report(),
                     report_eta_h=50,
                     stato={"tentativo_at": _iso_ore_fa(20), "esito": "errore"},
                     pausa_contenuto=FRA_40_ORE)
    chiavi = _chiavi(cond)
    assert "catena in pausa" in chiavi
    assert not chiavi & {"shadow build fermo", "shadow build errore"}


def test_primo_giro_dopo_pausa_niente_falso_allarme(tmp_path, monkeypatch):
    # pausa scaduta 3h fa, nessun tentativo dopo: il build torna stanotte
    fino = str(int(time.time()) - 3 * 3600)
    cond = _ambiente(tmp_path, monkeypatch, report=_report(),
                     report_eta_h=40, pausa_contenuto=fino)
    assert "shadow build fermo" not in _chiavi(cond)
    # ma se un tentativo e' gia' finito DOPO la scadenza, le regole tornano
    cond = _ambiente(tmp_path, monkeypatch, report=_report(),
                     report_eta_h=40, pausa_contenuto=fino,
                     stato={"tentativo_at": _iso_ore_fa(1), "esito": "ok"})
    assert "shadow build fermo" in _chiavi(cond)


def test_pausa_scaduta_da_giorni_ritorna_a_suonare(tmp_path, monkeypatch):
    fino = str(int(time.time()) - 3 * 86400)
    cond = _ambiente(tmp_path, monkeypatch, report=_report(),
                     report_eta_h=80, pausa_contenuto=fino)
    assert "shadow build fermo" in _chiavi(cond)


# ── scarti registro dal campo del report ──────────────────────────────

def test_scarti_registro_dal_campo_del_report(tmp_path, monkeypatch):
    cond = _ambiente(tmp_path, monkeypatch, report=_report(allarme=True),
                     report_eta_h=5)
    chiavi = _chiavi(cond)
    assert "scarti registro" in chiavi
    assert "shadow build fermo" not in chiavi  # report fresco: niente altro
    dettaglio = next(c.dettaglio for c in cond if c.chiave == "scarti registro")
    assert "63 righe" in dettaglio
    assert "borme_openmercantil=51" in dettaglio
    assert "ares=12" in dettaglio
    assert "report del" in dettaglio


def test_scarti_registro_assenti_campo_mancante(tmp_path, monkeypatch):
    cond = _ambiente(tmp_path, monkeypatch, report=_report(),
                     report_eta_h=5)
    assert "scarti registro" not in _chiavi(cond)


def test_scarti_registro_restano_in_pausa(tmp_path, monkeypatch):
    # il campo racconta un report gia' scritto: la pausa non li copre
    cond = _ambiente(tmp_path, monkeypatch, report=_report(allarme=True),
                     report_eta_h=50, pausa_contenuto=FRA_40_ORE)
    assert "scarti registro" in _chiavi(cond)
