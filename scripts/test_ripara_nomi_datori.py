"""Guardie di sicurezza dello script di riparazione nomi datori (17/12/2026)."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent / "migrazioni" / "2026-12-17" / "ripara_nomi_datori.py"
spec = importlib.util.spec_from_file_location("ripara_nomi_datori", SCRIPT)
ripara = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ripara)

HEADER = ("tenant\tpiattaforma\tofferte\tnome attuale\tdominio attuale\t"
          "nome proposto\tdominio proposto\tprova con fonte\tclasse\n")


def _tsv(tmp_path, righe):
    p = tmp_path / "proposte.tsv"
    p.write_text(HEADER + "".join("\t".join(r) + "\n" for r in righe), encoding="utf-8")
    return str(p)


def _riga(**kw):
    base = ["boschgroup", "smartrecruiters", "5391", "Q129567265", "",
            "Bosch Group", "", "SmartRecruiters feed raw.company.name='Bosch Group'", "A"]
    keys = ["tenant", "piattaforma", "offerte", "nome_attuale", "dominio_attuale",
            "nome_nuovo", "dominio_nuovo", "fonte", "classe"]
    d = dict(zip(keys, base, strict=True))
    d.update(kw)
    return [d[k] for k in keys]


def test_carica_proposte_rifiuta_qid_e_segnaposto(tmp_path):
    with pytest.raises(SystemExit, match="QID/segnaposto"):
        ripara.carica_proposte(_tsv(tmp_path, [_riga(nome_nuovo="Q2649115")]))
    with pytest.raises(SystemExit, match="QID/segnaposto"):
        ripara.carica_proposte(_tsv(tmp_path, [_riga(nome_nuovo="iCIMS Careers Portal")]))
    with pytest.raises(SystemExit, match="senza prova"):
        ripara.carica_proposte(_tsv(tmp_path, [_riga(
            classe="C/E", nome_attuale="AC Hotels", dominio_attuale="acdc.com",
            nome_nuovo="Marriott International", dominio_nuovo="marriott.com", fonte="")]))


class _Result:
    def __init__(self, rows, rowcount=None):
        self._rows = rows
        self.rowcount = len(rows) if rowcount is None else rowcount

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows


class _FakeConn:
    def __init__(self, nome_db="Q129567265", dom_db=None):
        self.riga = ("11111111-1111-1111-1111-111111111111", nome_db, None, dom_db, None)
        self.chiamate = []
        self.opzioni = None

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return None

    def rollback(self):
        self.chiamate.append(("ROLLBACK", ()))

    def execute(self, sql, params=()):
        self.chiamate.append((sql.strip(), params))
        if sql.strip().startswith("SELECT id::text"):
            return _Result([self.riga])
        if sql.strip().startswith("SELECT claim_id::text"):
            return _Result([("22222222-2222-2222-2222-222222222222",)])
        if sql.strip().startswith("SELECT company_name FROM company_domains"):
            return _Result([(self.riga[1],)])
        if sql.strip().startswith("UPDATE"):
            return _Result([], rowcount=1)
        return _Result([])

    def transaction(self):
        class _Tx:
            def __enter__(self_inner):
                return self_inner

            def __exit__(self_inner, *_a):
                return None
        return _Tx()


def test_dry_run_solo_lettura_e_piano_corretto(monkeypatch, tmp_path):
    conn = _FakeConn()
    visto = {}

    def _connect(dsn, *, scrittura):
        visto["scrittura"] = scrittura
        return conn

    monkeypatch.setattr(ripara, "_connetti", _connect)
    monkeypatch.setenv("ATS_DATABASE_URL", "postgresql://finto/nivult_ats")
    tsv = _tsv(tmp_path, [_riga()])
    assert ripara.main(["--proposte", tsv, "--dry-run"]) == 0
    assert visto["scrittura"] is False
    for sql, _ in conn.chiamate:
        assert sql.startswith("SELECT ") or sql == "ROLLBACK", sql
    piano = ripara.pianifica(conn, ripara.carica_proposte(tsv))
    assert piano[0]["esito"] == "da_riparare"
    assert piano[0]["nuovo_nome"] == "Bosch Group"
    assert piano[0]["claim_ids"] == ["22222222-2222-2222-2222-222222222222"]


def test_applica_senza_conferma_o_backup_non_si_connette(monkeypatch, tmp_path):
    monkeypatch.setenv("ATS_DATABASE_URL", "postgresql://finto/nivult_ats")
    monkeypatch.setattr(ripara, "_connetti", lambda *a, **k: pytest.fail("non doveva connettersi"))
    tsv = _tsv(tmp_path, [_riga()])
    assert ripara.main(["--proposte", tsv, "--applica"]) == 2
    assert ripara.main(["--proposte", tsv, "--applica", "--conferma"]) == 2
    esistente = tmp_path / "backup.jsonl"
    esistente.write_text("non toccare")
    assert ripara.main(["--proposte", tsv, "--applica", "--conferma",
                        "--backup-file", str(esistente)]) == 2
    assert esistente.read_text() == "non toccare"


def test_applica_e_annulla_chirurgico(tmp_path):
    conn = _FakeConn()
    tsv = _tsv(tmp_path, [_riga(dominio_attuale="bosch.com", dominio_nuovo="bosch.com")])
    piano = ripara.pianifica(conn, ripara.carica_proposte(tsv))
    backup = tmp_path / "backup.jsonl"
    res = ripara.applica(conn, piano, str(backup))
    assert res["aggiornate"] == 1 and res["claim_revocati"] == 1
    assert res["company_domains"] == 1
    voci = [json.loads(linea) for linea in backup.read_text().splitlines()]
    assert voci[0]["nome_db"] == "Q129567265" and voci[0]["nuovo_nome"] == "Bosch Group"
    update_ats = [sql for sql, _ in conn.chiamate if sql.startswith("UPDATE ats_companies")]
    assert len(update_ats) == 1
    assert "company_name IS NOT DISTINCT FROM" in update_ats[0]
    assert "site_domain IS NOT DISTINCT FROM" in update_ats[0]
    assert "slug =" not in update_ats[0] and "golden_id" not in update_ats[0]

    # Annulla dry-run non scrive
    n_prima = len(conn.chiamate)
    res_dry = ripara.annulla(conn, str(backup), conferma=False)
    assert res_dry["dry_run"] is True and res_dry["ripristinate"] == 1
    assert len(conn.chiamate) == n_prima

    # Annulla con conferma ripristina solo se il valore e' ancora quello riparato
    ripara.annulla(conn, str(backup), conferma=True)
    rollback_sql = [sql for sql, _ in conn.chiamate if sql.startswith("UPDATE ats_companies")][-1]
    assert "company_name IS NOT DISTINCT FROM" in rollback_sql
    assert "site_domain IS NOT DISTINCT FROM" in rollback_sql
    assert "slug =" not in rollback_sql and "golden_id" not in rollback_sql


def _csv_esito(tmp_path, righe):
    """CSV rivisto (virgole, colonna esito): righe = (tenant, esito, nome_proposto)."""
    import csv
    p = tmp_path / "rivisto.csv"
    with open(p, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["tenant", "piattaforma", "offerte", "nome_attuale", "dominio_attuale",
                    "nome_proposto", "dominio_proposto", "prova", "fonte", "classe", "esito",
                    "needs_manual_decision", "nota"])
        for tenant, esito, nuovo in righe:
            w.writerow([tenant, "smartrecruiters", "10", "Vecchio", "", nuovo, "", "dichiarato", "raw",
                        "B", esito, "", ""])
    return str(p)


def test_agiscono_solo_le_proposte_e_nome_vuoto_e_svuotamento(tmp_path):
    ignorate: dict = {}
    righe = [("a", "proposta", "Alfa"), ("b", "proposta", ""), ("c", "invariato", "Gamma"),
             ("d", "lasciato_da_parte", ""), ("e", "needs_manual_decision", "Eps")]
    saltate: list = []
    p = ripara.carica_proposte(_csv_esito(tmp_path, righe), saltate, ignorate)
    assert [x["tenant"] for x in p] == ["a", "b"]
    assert p[1]["nome_nuovo"] is None      # svuotamento voluto
    assert ignorate == {"invariato": 1, "lasciato_da_parte": 1}
    assert saltate == [("e", "smartrecruiters")]


def test_stesso_account_due_volte_ferma_lo_script(tmp_path):
    with pytest.raises(SystemExit, match="gia' alla riga"):
        ripara.carica_proposte(_csv_esito(tmp_path, [("a", "proposta", "Alfa"), ("a", "proposta", "Beta")]))
    # righe non azionate non contano come duplicati
    ripara.carica_proposte(_csv_esito(tmp_path, [("a", "proposta", "Alfa"), ("a", "invariato", "Alfa")]))


def _voce(tenant, nuovo, claim, dom="x.com"):
    return {"tenant": tenant, "company_id": tenant, "cambia_nome": True, "cambia_dom": False,
            "claim_ids": [claim], "esito": "da_riparare",
            "company_domains": [{"domain": dom, "nome_db": "Q1234", "nuovo_nome": nuovo}]}


def test_dominio_condiviso_scritto_una_volta_o_conflitto_non_scritto():
    # stesso nome: un solo proprietario del dominio, claim condiviso una volta sola
    piano = [_voce("a", "Alfa", "c1"), _voce("b", "Alfa", "c1")]
    ripara._deduplica_condivisi(piano)
    assert len(piano[0]["company_domains"]) == 1 and piano[1]["company_domains"] == []
    assert piano[0]["claim_ids"] == ["c1"] and piano[1]["claim_ids"] == []
    # nomi diversi sullo stesso dominio: nessuno lo scrive, conflitto segnalato
    piano = [_voce("a", "Alfa", "c1"), _voce("b", "Beta", "c2")]
    ripara._deduplica_condivisi(piano)
    assert all(v["company_domains"] == [] and v["conflitto_domini"] == ["x.com"] for v in piano)
    assert ripara.riepilogo([{**v, "classe": "D", "offerte": 1} for v in piano])["conflitti_domini"] == {
        "x.com": ["a", "b"]}
