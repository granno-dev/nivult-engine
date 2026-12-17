"""Prove sintetiche per NIVULT_EXPORT_WORKERS: nessun DB di produzione.

Il DB finto valuta i predicati keyset (>=, <, <=, >, false) su righe in
memoria; nei test end-to-end i worker sono processi reali avviati con
`fork` (eredita il fake via copy-on-write), mentre supervisore, spawn,
PDEATHSIG e kill -9 del padre sono provati con `spawn` reale.
"""
from __future__ import annotations

import gzip
import hashlib
import itertools
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from collections import namedtuple
from pathlib import Path
from types import SimpleNamespace

import pytest

from nivult.ats import esporta, export_parallel
from nivult.ats.export_parallel import (
    WorkerError,
    confini_intervalli,
    dividi_intervalli,
    workers_da_env,
)
from nivult.ats.export_quality import carica_indice, verifica_export

NOW = esporta.dt.datetime(2026, 12, 17, 6, 0, 0, tzinfo=esporta.dt.UTC)


def _sha256_decompresso(percorso: str) -> tuple[str, int]:
    h = hashlib.sha256()
    righe = 0
    with gzip.open(percorso, "rb") as f:
        while blocco := f.read(1 << 20):
            h.update(blocco)
            righe += blocco.count(b"\n")
    return h.hexdigest(), righe


def _solo_file(cartella: Path, prefisso: str) -> Path:
    trovati = [p for p in cartella.glob(f"{prefisso}-*.jsonl.gz") if "-ultimo" not in p.name]
    assert len(trovati) == 1, trovati
    return trovati[0]


def _azienda_fake(i: int, slug: str, ats: str = "greenhouse") -> tuple:
    r = [None] * esporta._N_COLONNE_AZIENDE
    r[0], r[1], r[2], r[3] = ats, slug, f"Azienda {slug}", "IT" if i % 2 == 0 else "DE"
    r[4] = f"{slug}.example"
    r[5] = f"https://{slug}.example/logo.png"
    r[6] = 10
    r[15] = f"{slug}.example"
    r[esporta._I_COMPANY_ID] = uuid.uuid5(uuid.NAMESPACE_DNS, f"company-{i}")
    r[esporta._I_INDUSTRY_SENZA_PDL] = "Software"
    r[esporta._I_INDUSTRY_SOURCE_SENZA_PDL] = "wikidata"
    return tuple(r)


def _job_fake(i: int, azienda: tuple, *, expirato: bool = False, duplicato_di=None) -> tuple:
    jid = uuid.uuid5(uuid.NAMESPACE_URL, f"job-{i}")
    dk = uuid.uuid5(uuid.NAMESPACE_URL, f"dup-{duplicato_di}") if duplicato_di else None
    created = NOW - esporta.dt.timedelta(days=40 - (i % 35))
    posted = created + esporta.dt.timedelta(hours=1)
    fetched = NOW - esporta.dt.timedelta(hours=i % 48)
    exp = fetched if expirato else None
    r = [None] * 53
    r[0] = jid
    r[1] = f"<b>Python Engineer {i}</b>"
    r[2], r[3], r[4] = azienda[0], azienda[1], azienda[2]
    r[5] = f"https://{azienda[1]}.example/jobs/{i}"
    r[6] = "IT" if i % 3 else "DE"
    r[7] = "Remote" if i % 5 == 0 else "Milano"
    r[8] = "Remote (IT)" if i % 5 == 0 else "Milano, Lombardia"
    r[9] = "it" if i % 2 == 0 else "en"
    r[10] = "senior" if i % 2 == 0 else "mid"
    r[11] = "remote" if i % 5 == 0 else None
    r[12] = ["Python", "SQL"] if i % 3 else ["Python"]
    if i % 4 == 0:
        r[13], r[14], r[15] = 40000.0, 60000.0, "EUR"
    r[16], r[17], r[18] = posted, created, fetched
    r[19] = "<p>Descrizione di prova abbastanza lunga per il ruolo Python.</p>" * 2
    r[20] = "engineering"
    r[21] = "full_time"
    r[22] = ["it", "en"]
    r[23] = f"ext-{i}"
    r[30] = ["Python", "DuckDB"] if i % 2 == 0 else ["Python"]
    r[31] = "Riassunto <i>pulito</i>"
    r[32] = "mt5"
    r[38] = ["Buoni pasto"] if i % 3 == 0 else []
    r[39] = "40000-60000 EUR"
    r[40] = (NOW + esporta.dt.timedelta(days=20)).date()
    r[41] = "MI"
    r[48] = [{"id": str(jid), "ats": azienda[0], "company_slug": azienda[1],
              "posted_at": posted.isoformat(), "status": "active"}] if dk else []
    r[49] = fetched
    r[50] = "direct"
    r[51] = azienda[15]
    return tuple(r), dk, exp, created


class _FakeDb:
    def __init__(self, n_jobs: int = 240):
        __import__("random").Random(1217)
        tenants = [_azienda_fake(i, f"acme-{i % 12}") for i in range(12)]
        tenants.append(_azienda_fake(99, "bundes", ats="bundesanstellung"))
        self.companies = sorted(tenants, key=lambda r: r[esporta._I_COMPANY_ID])
        self.jobs = []
        self.scadute = []
        visti_dk = set()
        for i in range(n_jobs):
            az = tenants[i % len(tenants)]
            expirato = i % 5 == 0
            dup = (i // 17) if i % 17 in (3, 4) else None
            row, dk, exp, created = _job_fake(i, az, expirato=expirato, duplicato_di=dup)
            if dk is not None and dk in visti_dk:
                continue
            if dk is not None:
                visti_dk.add(dk)
            if az[0] == "bundesanstellung":
                continue
            if expirato:
                self.scadute.append((row[0], row[1], row[2], row[3], row[5], row[6],
                                     row[7], row[9], row[10], row[16], exp, created))
            else:
                self.jobs.append(row)
        self.jobs.sort(key=lambda r: r[0])
        self.scadute.sort(key=lambda r: r[0])
        self.chiuse_tot = (len(self.scadute), sum(1 for r in self.scadute if r[10] >= NOW - esporta.dt.timedelta(days=1)))
        self.queries = []

    def connect(self, dsn, **kwargs):
        assert kwargs.get("autocommit") is True
        return _FakeConn(self)


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows

    def __iter__(self):
        return iter(self._rows)


def _filtra_keyset(righe, chiave_idx: int, sql: str, params: tuple):
    if " AND false" in sql:
        return []
    limite = params[-1]
    pos = len(params) - 1
    cursore = None
    lower = upper = None
    inclusivo = "<= %s" in sql
    if re.search(r"AND (?:j\.|ac\.)?id > %s", sql):
        cursore = params[pos - 1]
        pos -= 1
    if ">= %s" in sql:
        lower, upper = params[pos - 2], params[pos - 1]
    out = []
    for r in righe:
        k = r[chiave_idx]
        if cursore is not None and not k > cursore:
            continue
        if lower is not None and not k >= lower:
            continue
        if upper is not None and not (k <= upper if inclusivo else k < upper):
            continue
        out.append(r)
    out.sort(key=lambda r: r[chiave_idx])
    return out[:limite]


class _FakeCursor:
    def __init__(self, db: _FakeDb):
        self.db = db
        self.righe = []
        self.description = [SimpleNamespace(name="id")]

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return None

    def execute(self, sql, params=()):
        self.db.queries.append((sql, params))
        if "count(*)" in sql:
            self.righe = [self.db.chiuse_tot]
        elif "FROM ats_companies ac" in sql:
            self.righe = _filtra_keyset(self.db.companies, esporta._I_COMPANY_ID, sql, params)
        elif "SELECT id, title, platform_id, slug, url, country, city" in sql:
            self.righe = _filtra_keyset(self.db.scadute, 0, sql, params)
        else:
            self.righe = _filtra_keyset(self.db.jobs, 0, sql, params)

    def fetchone(self):
        return self.righe[0] if self.righe else None

    def fetchall(self):
        return self.righe

    def __iter__(self):
        return iter(self.righe)


class _FakeConn:
    def __init__(self, db: _FakeDb):
        self.db = db

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return None

    def cursor(self):
        return _FakeCursor(self.db)

    def execute(self, sql, params=()):
        self.db.queries.append((sql, params))
        if "ASC LIMIT 1" in sql:
            ids = [r[0] for r in self.db.jobs]
            return _FakeResult([(min(ids) if ids else None, max(ids) if ids else None)])
        if "pg_export_snapshot()" in sql:
            return _FakeResult([("00000003-0000042A-1",)])
        if "ORDER BY id LIMIT %s OFFSET %s" in sql:
            limite, offset = params[-2], params[-1]
            if "FROM ats_companies" in sql:
                ids = [r[esporta._I_COMPANY_ID] for r in self.db.companies]
            elif "expired_at IS NOT NULL" in sql:
                ids = [r[0] for r in self.db.scadute]
            else:
                ids = [r[0] for r in self.db.jobs]
            return _FakeResult([(i,) for i in ids[offset:offset + limite]])
        return _FakeResult([])


@pytest.fixture
def banco(tmp_path, monkeypatch):
    db = _FakeDb()
    monkeypatch.setenv("NIVULT_EXPORT_START_METHOD", "fork")
    monkeypatch.setattr(esporta.psycopg, "connect", db.connect)
    monkeypatch.setattr(esporta, "sorgente_tecnologie",
                        lambda conn: esporta.SorgenteTecnologie("tecnologie_v1", "fake"))
    monkeypatch.setattr(esporta, "_benchmark", lambda conn: {})
    monkeypatch.setattr(esporta, "carica_proiezione_sicura", lambda conn: None)
    monkeypatch.setattr(esporta.CancelloPdl, "da_connessione", classmethod(lambda cls, conn: None))
    Uso = namedtuple("usage", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda p: Uso(100 * 2**30, 0, 50 * 2**30))
    monkeypatch.setattr(esporta, "RUN_DATE", "2026-12-17")
    monkeypatch.setattr(esporta, "RUN_ID", "0123456789ab")
    monkeypatch.setattr(esporta, "CARTELLA", str(tmp_path))
    return db, tmp_path


def test_workers_da_env(monkeypatch):
    monkeypatch.delenv("NIVULT_EXPORT_WORKERS", raising=False)
    assert workers_da_env() == 1
    for grezzo, atteso in (("", 1), ("0", 1), ("-2", 1), ("abc", 1),
                           ("2", 2), ("4", 4), ("6", 6), ("999", export_parallel.MAX_WORKERS)):
        assert workers_da_env(grezzo) == atteso


def test_confini_chiavi_vuote_duplicate_e_intervalli_vuoti():
    vuoti = dividi_intervalli(None, None, 4)
    assert len(vuoti) == 4 and all(i.vuoto for i in vuoti)
    assert vuoti[0].filtro_sql("j.id") == (" AND false", ())

    singolo = dividi_intervalli(10, 10, 4)
    assert [i.vuoto for i in singolo] == [True, True, True, False]
    assert singolo[-1].filtro_sql("id") == (" AND id >= %s AND id <= %s", (10, 10))

    # Chiave presente su piu' confini consecutivi (duplicati nel dominio):
    # >= lower AND < upper (ultimo <=) assegna ogni chiave a UN solo worker.
    stretto = dividi_intervalli(0, 2, 6)
    coperti = []
    for inter in stretto:
        if inter.vuoto:
            continue
        for k in range(3):
            dentro = k >= inter.lower and (k <= inter.upper if inter.inclusivo else k < inter.upper)
            if dentro:
                coperti.append(k)
    assert sorted(coperti) == [0, 1, 2]

    u0 = uuid.UUID(int=0)
    u1 = uuid.UUID(int=(1 << 128) - 1)
    intervalli = dividi_intervalli(u0, u1, 6)
    assert intervalli[0].lower == u0 and intervalli[-1].upper == u1 and intervalli[-1].inclusivo
    for a, b in itertools.pairwise(intervalli):
        assert a.upper == b.lower and not a.inclusivo and not b.vuoto

    with pytest.raises(ValueError, match="invertito"):
        dividi_intervalli(9, 3, 4)


def test_confini_intervalli_sql_alias_e_validazione():
    # Il DB vero risolve l'alias della chiave (j.id, ac.id): la sonda
    # min/max deve qualificare la tabella (ats_jobs AS j). Con la chiave
    # nuda nessun alias. Regression test: sul vecchio codice mancava
    # «AS j»/«AS ac» e il DB vero diceva «missing FROM-clause entry».
    sql_eseguiti = []

    class _ConnRegistro:
        def execute(self, sql, params=()):
            sql_eseguiti.append(sql)
            return _FakeResult([(1, 400)])

    conn = _ConnRegistro()
    confini_intervalli(conn, "ats_jobs", "j.id", 4)
    confini_intervalli(conn, "ats_companies", "ac.id", 4)
    confini_intervalli(conn, "ats_jobs", "id", 4)
    assert sql_eseguiti == [
        ("SELECT (SELECT j.id FROM ats_jobs AS j ORDER BY j.id ASC LIMIT 1), "
         "(SELECT j.id FROM ats_jobs AS j ORDER BY j.id DESC LIMIT 1)"),
        ("SELECT (SELECT ac.id FROM ats_companies AS ac ORDER BY ac.id ASC LIMIT 1), "
         "(SELECT ac.id FROM ats_companies AS ac ORDER BY ac.id DESC LIMIT 1)"),
        ("SELECT (SELECT id FROM ats_jobs ORDER BY id ASC LIMIT 1), "
         "(SELECT id FROM ats_jobs ORDER BY id DESC LIMIT 1)"),
    ]
    for tabella, chiave in (("ats_jobs", "j.id; DROP TABLE ats_jobs"),
                            ("ats_jobs x", "j.id"),
                            ("ats_jobs", "j.id.extra"),
                            ("ats_jobs", "1id")):
        with pytest.raises(ValueError, match="identificatori"):
            confini_intervalli(conn, tabella, chiave, 4)
    assert len(sql_eseguiti) == 3, "chiavi non valide non devono raggiungere il DB"


def test_parita_attive_1_contro_2_4_6_worker(banco):
    db, radice = banco
    dir_1 = radice / "w1"
    dir_1.mkdir()
    esporta.CARTELLA = str(dir_1)
    n1 = esporta.attive("dsn-finto", workers=1)
    f1 = _solo_file(dir_1, "offerte-attive")
    sha1, righe1 = _sha256_decompresso(str(f1))
    assert n1 == righe1 == len(db.jobs)
    idx1 = carica_indice(str(f1) + ".indice.json.gz")
    man1 = json.loads((dir_1 / "manifest-ultimo.json").read_text())

    for w in (2, 4, 6):
        dir_w = radice / f"w{w}"
        dir_w.mkdir()
        esporta.CARTELLA = str(dir_w)
        db.queries.clear()
        nw = esporta.attive("dsn-finto", workers=w)
        fw = _solo_file(dir_w, "offerte-attive")
        shaw, righew = _sha256_decompresso(str(fw))
        assert (nw, righew, shaw) == (n1, righe1, sha1), f"parita' fallita con {w} worker"
        assert carica_indice(str(fw) + ".indice.json.gz") == idx1
        manw = json.loads((dir_w / "manifest-ultimo.json").read_text())
        assert manw == man1
        assert not list(dir_w.glob("*.part-*")) and not list(dir_w.glob("*.tmp"))
        # 2 sonde min/max nel coordinatore + pagine per worker
        sonde = [q for q, _ in db.queries if "ASC LIMIT 1" in q]
        assert len(sonde) == 1


def test_parita_scadute_e_aziende_1_contro_4_worker(banco):
    db, radice = banco
    dir_1 = radice / "s1"
    dir_4 = radice / "s4"
    dir_1.mkdir()
    dir_4.mkdir()

    esporta.CARTELLA = str(dir_1)
    n1 = esporta.scadute("dsn-finto", giorni=7, workers=1)
    sha1, _ = _sha256_decompresso(str(_solo_file(dir_1, "offerte-chiuse")))

    esporta.CARTELLA = str(dir_4)
    n4 = esporta.scadute("dsn-finto", giorni=7, workers=4)
    sha4, _ = _sha256_decompresso(str(_solo_file(dir_4, "offerte-chiuse")))
    assert n1 == n4 == len(db.scadute) and sha1 == sha4

    esporta.CARTELLA = str(dir_1)
    esporta.attive("dsn-finto", workers=1)
    f1 = _solo_file(dir_1, "offerte-attive")
    na1 = esporta.aziende("dsn-finto", indice_path=str(f1) + ".indice.json.gz", workers=1)
    az_sha1, az_righe1 = _sha256_decompresso(str(_solo_file(dir_1, "aziende-segnali")))

    esporta.CARTELLA = str(dir_4)
    esporta.attive("dsn-finto", workers=4)
    f4 = _solo_file(dir_4, "offerte-attive")
    na4 = esporta.aziende("dsn-finto", indice_path=str(f4) + ".indice.json.gz", workers=4)
    az_sha4, az_righe4 = _sha256_decompresso(str(_solo_file(dir_4, "aziende-segnali")))
    assert na1 == na4 == az_righe1 == az_righe4 > 0
    assert az_sha1 == az_sha4
    assert json.loads((dir_1 / "manifest-ultimo.json").read_text())["coverage_aziende"] == \
        json.loads((dir_4 / "manifest-ultimo.json").read_text())["coverage_aziende"]


def test_gzip_multi_member_accettato_da_duckdb_e_verifica_export(banco):
    _db, radice = banco
    esporta.CARTELLA = str(radice)
    esporta.attive("dsn-finto", workers=4)
    jobs = _solo_file(radice, "offerte-attive")
    esporta.aziende("dsn-finto", indice_path=str(jobs) + ".indice.json.gz", workers=4)
    companies = _solo_file(radice, "aziende-segnali")
    # DuckDB reale su gzip concatenato di 4 membri: 0 orfani, 0 mismatch.
    esito = verifica_export(str(jobs), str(companies), technology_source="tecnologie_v1", mode="full")
    assert esito == {"unknown_catalog_technologies": "skipped"}


def test_contatori_sommati_mai_medie_di_medie(banco, monkeypatch):
    db, radice = banco
    # Rendi il salario presente SOLO nei job del primo ottante UUID:
    # la copertura deve essere il rapporto pesato esatto, non la media dei worker.
    soglia = uuid.UUID(int=(1 << 128) // 8)
    for i, r in enumerate(db.jobs):
        lista = list(r)
        lista[13] = 50000.0 if r[0] < soglia else None
        lista[14] = 70000.0 if r[0] < soglia else None
        db.jobs[i] = tuple(lista)
    attesi = sum(1 for r in db.jobs if r[13] is not None)
    esporta.attive("dsn-finto", workers=4)
    man = json.loads((radice / "manifest-ultimo.json").read_text())
    assert man["coverage"]["salary_observed"] == round(100 * attesi / len(db.jobs), 1)
    assert 0 < attesi < len(db.jobs) // 2


def test_intervallo_vuoto_e_meno_righe_dei_worker(banco):
    db, radice = banco
    db.jobs = db.jobs[:2]
    esporta.attive("dsn-finto", workers=6)
    _n, righe = _sha256_decompresso(str(_solo_file(radice, "offerte-attive")))
    assert righe == 2
    man = json.loads((radice / "manifest-ultimo.json").read_text())
    assert man["rows"] == 2

    db.jobs = []
    radice_v = radice / "vuoto"
    radice_v.mkdir()
    esporta.CARTELLA = str(radice_v)
    assert esporta.attive("dsn-finto", workers=4) == 0
    assert _sha256_decompresso(str(_solo_file(radice_v, "offerte-attive")))[1] == 0


def _worker_esplode(task):
    if task["indice"] == 1:
        raise RuntimeError("boom worker 1")
    time.sleep(0.2)
    return {"n": 0}


def _worker_ucciso(task):
    if task["indice"] == 1:
        os.kill(os.getpid(), signal.SIGKILL)
    time.sleep(0.3)
    return {"n": 0}


def _worker_lento(task):
    Path(task["pid_file"]).write_text(str(os.getpid()))
    time.sleep(60)
    return {"n": 1}


def _worker_ambiente(task):
    return {"nice": os.nice(0), "oom": Path("/proc/self/oom_score_adj").read_text().strip(),
            "ppid": os.getppid()}


def test_fallimento_worker_annulla_export_e_pulisce(banco, monkeypatch):
    _db, radice = banco
    monkeypatch.setattr(esporta, "_worker_attive", _worker_esplode)
    with pytest.raises(WorkerError, match="boom worker 1"):
        esporta.attive("dsn-finto", workers=4)
    assert list(radice.iterdir()) == []

    # Anche morte violenta (SIGKILL, es. OOM killer) = fallimento intero.
    monkeypatch.setattr(esporta, "_worker_attive", _worker_ucciso)
    with pytest.raises(WorkerError, match="exitcode"):
        esporta.attive("dsn-finto", workers=4)
    assert list(radice.iterdir()) == []


def test_fallimento_in_coppia_non_tocca_generazione_precedente(banco, monkeypatch):
    _db, radice = banco
    monkeypatch.setenv("NIVULT_EXPORT_WORKERS", "4")
    (radice / "manifest-ultimo.json").write_text('{"state": "ready", "date": "2026-12-16"}')
    monkeypatch.setattr(esporta, "_worker_attive", _worker_esplode)
    with pytest.raises(WorkerError):
        esporta.esporta_coppia("dsn-finto")
    assert json.loads((radice / "manifest-ultimo.json").read_text())["date"] == "2026-12-16"
    assert not list(radice.glob(".staging-*"))


def test_spawn_reale_ereditarieta_nice_e_oom():
    nice0 = os.nice(0)
    oom0 = Path("/proc/self/oom_score_adj").read_text().strip()
    os.nice(3)
    try:
        out = export_parallel.esegui_parallelo(_worker_ambiente, [{}], start_method="spawn")
    finally:
        os.nice(-3)
    assert out[0]["nice"] == nice0 + 3
    assert out[0]["oom"] == oom0


@pytest.mark.skipif(sys.platform != "linux", reason="PR_SET_PDEATHSIG e' Linux")
def test_kill9_del_padre_termina_tutti_i_figli(tmp_path):
    codice = (
        "import sys; sys.path.insert(0, sys.argv[1]); sys.path.insert(0, sys.argv[2]); "
        "from nivult.ats import export_parallel as ep; "
        "from test_export_parallelo import _worker_lento; "
        "d = sys.argv[3]; "
        "ep.esegui_parallelo(_worker_lento, [{'pid_file': f'{d}/pid-{i}'} for i in range(3)], start_method='spawn')"
    )
    src = str(Path(esporta.__file__).resolve().parents[2])
    proc = subprocess.Popen(
        [sys.executable, "-c", codice, src, str(Path(__file__).parent), str(tmp_path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    pid_files = [tmp_path / f"pid-{i}" for i in range(3)]
    scadenza = time.monotonic() + 15
    while time.monotonic() < scadenza and not all(p.exists() for p in pid_files):
        time.sleep(0.05)
    assert all(p.exists() for p in pid_files), proc.stderr.read().decode()
    figli = [int(p.read_text()) for p in pid_files]
    assert all(Path(f"/proc/{pid}").exists() for pid in figli)

    proc.kill()  # SIGKILL al padre: nessun handler Python puo' correre.
    proc.wait(timeout=5)
    scadenza = time.monotonic() + 5
    while time.monotonic() < scadenza:
        if all(not Path(f"/proc/{pid}").exists() for pid in figli):
            break
        time.sleep(0.05)
    vivi = [pid for pid in figli if Path(f"/proc/{pid}").exists()]
    assert not vivi, f"figli sopravvissuti al kill -9 del padre: {vivi}"


def test_sigterm_del_padre_termina_i_figli(tmp_path):
    codice = (
        "import sys; sys.path.insert(0, sys.argv[1]); sys.path.insert(0, sys.argv[2]); "
        "from nivult.ats import export_parallel as ep; "
        "from test_export_parallelo import _worker_lento; "
        "d = sys.argv[3]; "
        "ep.esegui_parallelo(_worker_lento, [{'pid_file': f'{d}/pid-{i}'} for i in range(2)], start_method='spawn')"
    )
    src = str(Path(esporta.__file__).resolve().parents[2])
    proc = subprocess.Popen(
        [sys.executable, "-c", codice, src, str(Path(__file__).parent), str(tmp_path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    pid_files = [tmp_path / f"pid-{i}" for i in range(2)]
    scadenza = time.monotonic() + 15
    while time.monotonic() < scadenza and not all(p.exists() for p in pid_files):
        time.sleep(0.05)
    assert all(p.exists() for p in pid_files)
    figli = [int(p.read_text()) for p in pid_files]
    proc.send_signal(signal.SIGTERM)
    assert proc.wait(timeout=8) == 128 + signal.SIGTERM
    scadenza = time.monotonic() + 5
    while time.monotonic() < scadenza and any(Path(f"/proc/{pid}").exists() for pid in figli):
        time.sleep(0.05)
    assert not [pid for pid in figli if Path(f"/proc/{pid}").exists()]


def test_sql_worker_usa_stessi_predicati_e_limiti(banco):
    db, radice = banco
    esporta.attive("dsn-finto", workers=4)
    assert len([q for q, _ in db.queries if "ASC LIMIT 1" in q]) == 1
    db.queries.clear()
    inter = dividi_intervalli(min(r[0] for r in db.jobs), max(r[0] for r in db.jobs), 2)[0]
    range_sql, range_params = inter.filtro_sql("j.id")
    task = {
        "indice": 0, "dsn": "dsn-finto", "snapshot": None,
        "select": esporta.select_tecnologie(
            esporta._ATTIVE_SELECT, esporta.SorgenteTecnologie("tecnologie_v1")),
        "where": esporta._where_attive() + range_sql, "params": range_params,
        "sorgente": {"nome": "tecnologie_v1", "motivo_fallback": "fake",
                     "canonici_pubblicati": frozenset()},
        "bench": {}, "proiezione": None, "soglia_24h": NOW,
        "index_now": NOW, "part_path": str(radice / "check-part.gz"),
    }
    esito = esporta._worker_attive(task)
    assert esito["n"] > 0
    keyset = [(q, p) for q, p in db.queries if "ORDER BY j.id LIMIT %s" in q]
    assert keyset
    for q, _p in keyset:
        assert "NOT EXISTS" in q and "NOT IN ('bundesanstellung', 'epraca', 'mycareersfuture')" in q
        assert "j.id >= %s" in q and ("j.id < %s" in q or "j.id <= %s" in q)
    assert any(q == "SET enable_mergejoin = off" for q, _ in db.queries)


def test_now_ref_fissa_nuove_24h_uguale_1_e_4_worker(banco):
    db, radice = banco
    d1, d4 = radice / "r1", radice / "r4"
    d1.mkdir()
    d4.mkdir()
    esporta.CARTELLA = str(d1)
    esporta.attive("dsn-finto", workers=1, now_ref=NOW)
    esporta.CARTELLA = str(d4)
    esporta.attive("dsn-finto", workers=4, now_ref=NOW)
    v1 = json.loads((d1 / "manifest-ultimo.json").read_text())["vetrina"]
    v4 = json.loads((d4 / "manifest-ultimo.json").read_text())["vetrina"]
    assert v1 == v4 and v1["offerte"] == len(db.jobs)


def test_script_parita_guardie_senza_db(tmp_path, monkeypatch):
    import verifica_parita_parallelo as vp
    monkeypatch.delenv("ATS_DATABASE_URL", raising=False)
    assert vp.main(["--dir", "/opt/nivult/exports/parita", "--lock", str(tmp_path / "l")]) == 2
    assert vp.main(["--dir", str(tmp_path / "out"), "--lock", str(tmp_path / "l")]) == 2

    piena = tmp_path / "piena"
    piena.mkdir()
    (piena / "non-toccare.txt").write_text("dato altrui")
    monkeypatch.setenv("ATS_DATABASE_URL", "dsn-finto")
    assert vp.main(["--dir", str(piena), "--lock", str(tmp_path / "l")]) == 2
    assert (piena / "non-toccare.txt").read_text() == "dato altrui"

    lock = tmp_path / "export.lock"
    with lock.open("w") as occupato:
        esporta.fcntl.flock(occupato, esporta.fcntl.LOCK_EX | esporta.fcntl.LOCK_NB)
        assert vp.main(["--dir", str(tmp_path / "out"), "--lock", str(lock)]) == 2
    assert not (tmp_path / "out").exists()


def test_export_reale_con_lock_occupato_esce_0_senza_esportare(tmp_path, monkeypatch, caplog):
    import verifica_parita_parallelo as vp
    lock = tmp_path / "nivult-export.lock"
    fd = vp._acquisisci_lock_esclusivo(str(lock))
    assert fd is not None
    try:
        monkeypatch.setattr(esporta, "LOCK_PATH", str(lock))
        chiamate = []
        monkeypatch.setattr(esporta, "attive", lambda *a, **k: chiamate.append(1))
        with caplog.at_level("INFO", logger="nivult.ats.esporta"):
            assert esporta.main(["--attive"]) == 0
        assert chiamate == []
        assert "export già in corso: questo lancio si ferma" in caplog.text
    finally:
        os.close(fd)


def _prepara_vp_su_fake(banco, monkeypatch, tmp_path):
    import verifica_parita_parallelo as vp
    db, _radice = banco
    monkeypatch.setattr(vp.psycopg, "connect", db.connect)
    monkeypatch.setenv("ATS_DATABASE_URL", "dsn-finto")
    out = tmp_path / "prova-parita"
    lock = tmp_path / "nivult-export.lock"
    chiamate = {"attive": [], "aziende": [], "scadute": []}
    attive_reale, aziende_reale, scadute_reale = esporta.attive, esporta.aziende, esporta.scadute

    def attive_spy(dsn, *a, workers=None, intervallo=None, **k):
        chiamate["attive"].append((workers, intervallo))
        return attive_reale(dsn, *a, workers=workers, intervallo=intervallo, **k)

    def aziende_spy(dsn, *a, workers=None, intervallo=None, **k):
        chiamate["aziende"].append((workers, intervallo))
        return aziende_reale(dsn, *a, workers=workers, intervallo=intervallo, **k)

    def scadute_spy(dsn, giorni=None, *a, workers=None, intervallo=None, **k):
        chiamate["scadute"].append((workers, giorni, intervallo))
        return scadute_reale(dsn, giorni, *a, workers=workers, intervallo=intervallo, **k)

    monkeypatch.setattr(esporta, "attive", attive_spy)
    monkeypatch.setattr(esporta, "aziende", aziende_spy)
    monkeypatch.setattr(esporta, "scadute", scadute_spy)
    return vp, db, out, lock, chiamate


def test_script_parita_4w_prima_secondo_intervallo_ed_extra(banco, monkeypatch, capsys):
    vp, db, out, lock, chiamate = _prepara_vp_su_fake(banco, monkeypatch, banco[1])
    rc = vp.main([
        "--dir", str(out), "--righe", "100", "--offset", "10", "--workers", "4",
        "--lock", str(lock), "--righe-scadute", "30", "--righe-aziende", "10"])
    assert rc == 0
    i1 = (db.jobs[10][0], db.jobs[110][0])
    i2 = (db.jobs[110][0], db.jobs[-1][0])
    assert chiamate["attive"] == [(4, i1), (1, i1), (4, i2)]
    assert [w for w, _ in chiamate["aziende"]] == [4, 1]
    assert chiamate["aziende"][0][1] == chiamate["aziende"][1][1]
    assert [(w, g) for w, g, _ in chiamate["scadute"]] == [(4, 7), (1, 7)]
    assert chiamate["scadute"][0][2] == chiamate["scadute"][1][2]
    assert any("ROLLBACK" in q for q, _ in db.queries)

    out_testo = capsys.readouterr().out
    assert "TENUTO per tutta la prova" in out_testo
    assert "SPEEDUP attive prudente" in out_testo and "realistico" in out_testo
    assert "PARITA' OK" in out_testo
    assert "fotografia rilasciata" in out_testo
    assert "Cartella di prova rimossa" in out_testo
    assert not out.exists()
    fd = vp._acquisisci_lock_esclusivo(str(lock))
    assert fd is not None, "lock non rilasciato a fine corsa"
    os.close(fd)


def test_script_parita_salta_extra_e_conserva(banco, monkeypatch, capsys):
    vp, _db, out, lock, chiamate = _prepara_vp_su_fake(banco, monkeypatch, banco[1])
    rc = vp.main([
        "--dir", str(out), "--righe", "60", "--offset", "0", "--workers", "4",
        "--lock", str(lock), "--salta-extra", "--conserva"])
    assert rc == 0
    assert chiamate["aziende"] == [] and chiamate["scadute"] == []
    assert [w for w, _ in chiamate["attive"]] == [4, 1, 4]
    assert out.exists() and list(out.glob("attive-*/*.jsonl.gz"))
    assert "--conserva" in capsys.readouterr().out


def test_script_parita_timeout_rilascia_snapshot_lock_e_cartella(banco, monkeypatch, capsys):
    vp, db, out, lock, _chiamate = _prepara_vp_su_fake(banco, monkeypatch, banco[1])

    def lenta(*_a, **_k):
        time.sleep(10)
        raise AssertionError("non doveva finire prima del timeout")

    monkeypatch.setattr(vp, "_corri_attive", lenta)
    rc = vp.main([
        "--dir", str(out), "--righe", "60", "--offset", "0", "--workers", "4",
        "--lock", str(lock), "--timeout-minuti", "0.01"])
    assert rc == 2
    assert any("ROLLBACK" in q for q, _ in db.queries)
    assert not out.exists()
    fd = vp._acquisisci_lock_esclusivo(str(lock))
    assert fd is not None
    os.close(fd)
    assert "limite massimo di durata superato" in capsys.readouterr().err


def test_script_parita_differenza_esce_1_e_pulisce(banco, monkeypatch, capsys):
    vp, _db, out, lock, _chiamate = _prepara_vp_su_fake(banco, monkeypatch, banco[1])
    reale = vp._corri_attive
    viste = []

    def alterata(*a, **k):
        res = reale(*a, **k)
        viste.append(res)
        if len(viste) == 2:
            res = {**res, "sha256": "0" * 64}
        return res

    monkeypatch.setattr(vp, "_corri_attive", alterata)
    rc = vp.main([
        "--dir", str(out), "--righe", "60", "--offset", "0", "--workers", "4",
        "--lock", str(lock), "--salta-extra"])
    assert rc == 1
    assert "PARITA' FALLITA" in capsys.readouterr().out
    assert not out.exists()


class _CoordinatoreConRegistro:
    """Connessione finta: delega al fake DB e registra ogni SQL (registro eventi)."""

    def __init__(self, conn, eventi):
        self._conn = conn
        self._eventi = eventi
        self.closed = False

    def __getattr__(self, nome):
        return getattr(self._conn, nome)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True

    def execute(self, sql, params=()):
        self._eventi.append(sql)
        return self._conn.execute(sql, params)


def _vp_con_registro(banco, monkeypatch, tmp_path):
    """Script parita' con coordinatore a registro eventi; nessun Postgres."""
    import verifica_parita_parallelo as vp
    db, _radice = banco
    eventi = []
    monkeypatch.setattr(
        vp.psycopg, "connect",
        lambda dsn, **kw: _CoordinatoreConRegistro(db.connect(dsn, **kw), eventi))
    monkeypatch.setenv("ATS_DATABASE_URL", "dsn-finto")
    return vp, eventi, tmp_path / "prova-parita", tmp_path / "nivult-export.lock"


def _spia_corsa(vp, monkeypatch, nome, eventi, azione=None):
    """Avvolge _corri_<nome>: fallisce se il coordinatore ha gia' fatto ROLLBACK."""
    reale = getattr(vp, f"_corri_{nome}")

    def spia(*a, **k):
        assert "ROLLBACK" not in eventi, \
            f"{nome}: transazione coordinatore gia' chiusa (ROLLBACK) prima della corsa"
        eventi.append(f">>> inizio {nome}")
        try:
            res = azione(*a, **k) if azione is not None else reale(*a, **k)
        finally:
            eventi.append(f">>> fine {nome}")
        return res

    monkeypatch.setattr(vp, f"_corri_{nome}", spia)


_BEGIN_COORD = "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY"
_SET_LOCAL_TIMEOUT = "SET LOCAL idle_in_transaction_session_timeout = 0"


def test_script_parita_transazione_aperta_fino_alla_fine_di_ogni_corsa(banco, monkeypatch, tmp_path):
    vp, eventi, out, lock = _vp_con_registro(banco, monkeypatch, tmp_path)
    for nome in ("attive", "aziende", "scadute"):
        _spia_corsa(vp, monkeypatch, nome, eventi)
    rc = vp.main([
        "--dir", str(out), "--righe", "100", "--offset", "10", "--workers", "4",
        "--lock", str(lock), "--righe-scadute", "30", "--righe-aziende", "10"])
    assert rc == 0
    assert eventi.count("ROLLBACK") == 1
    assert eventi.index("ROLLBACK") > eventi.index(">>> fine scadute")
    assert eventi.index(_BEGIN_COORD) < eventi.index(_SET_LOCAL_TIMEOUT) < eventi.index("ROLLBACK")


def test_script_parita_rollback_esattamente_una_volta_su_eccezione(banco, monkeypatch, capsys, tmp_path):
    vp, eventi, out, lock = _vp_con_registro(banco, monkeypatch, tmp_path)

    def esplodi(*_a, **_k):
        raise RuntimeError("boom corsa attive")

    _spia_corsa(vp, monkeypatch, "attive", eventi, azione=esplodi)
    rc = vp.main([
        "--dir", str(out), "--righe", "60", "--offset", "0", "--workers", "4",
        "--lock", str(lock), "--salta-extra"])
    assert rc == 2
    assert "boom corsa attive" in capsys.readouterr().err
    assert eventi.count("ROLLBACK") == 1
    assert eventi.index("ROLLBACK") > eventi.index(">>> fine attive")


def test_script_parita_rollback_esattamente_una_volta_su_timeout(banco, monkeypatch, capsys, tmp_path):
    vp, eventi, out, lock = _vp_con_registro(banco, monkeypatch, tmp_path)

    def lenta(*_a, **_k):
        time.sleep(10)

    _spia_corsa(vp, monkeypatch, "attive", eventi, azione=lenta)
    rc = vp.main([
        "--dir", str(out), "--righe", "60", "--offset", "0", "--workers", "4",
        "--lock", str(lock), "--timeout-minuti", "0.01", "--salta-extra"])
    assert rc == 2
    assert "limite massimo di durata superato" in capsys.readouterr().err
    assert eventi.count("ROLLBACK") == 1
    assert eventi.index("ROLLBACK") > eventi.index(">>> fine attive")


def _invecchia(percorso: Path, ore: float = 25) -> None:
    t = time.time() - ore * 3600
    if percorso.is_dir() and not percorso.is_symlink():
        for figlio in sorted(percorso.iterdir()):
            _invecchia(figlio, ore)
    os.utime(percorso, (t, t), follow_symlinks=False)


def _owner_processo_morto() -> dict:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    avvio = esporta._avvio_processo(proc.pid)
    proc.wait(timeout=10)
    assert esporta._avvio_processo(proc.pid) is None
    return {"pid": proc.pid, "avvio": avvio, "host": esporta.socket.gethostname()}


def _owner_processo_vivo(pid: int | None = None) -> dict:
    pid = os.getpid() if pid is None else pid
    avvio = esporta._avvio_processo(pid)
    assert avvio is not None and avvio > 0
    return {"pid": pid, "avvio": avvio, "host": esporta.socket.gethostname()}


def _scrivi_owner(staging: Path, owner: dict) -> None:
    (staging / esporta.OWNER_STAGING).write_text(json.dumps(owner))


def _lock_tmp(monkeypatch, tmp_path) -> int:
    monkeypatch.setattr(esporta, "LOCK_PATH", str(tmp_path / "nivult-export.lock"))
    fd = esporta._acquisisci_lock()
    assert fd is not None
    return fd


def test_pulizia_resti_orfani_dopo_kill9(monkeypatch, tmp_path):
    # kill -9 del padre: staging con owner di processo morto e nessun file
    # modificato da >=24h, piu' .part-*.gz e .tmp vecchi di >=24h, a lock reale
    # tenuto da noi, vengono rimossi; giovani, legittimi e flusso mai toccati.
    cartella = tmp_path / "exports"
    staging_orfana = cartella / ".staging-20261217-deadbeef"
    staging_orfana.mkdir(parents=True)
    _scrivi_owner(staging_orfana, _owner_processo_morto())
    (staging_orfana / "offerte-attive-2026-12-17-x.jsonl.gz.part-000.gz").write_bytes(b"x")
    _invecchia(staging_orfana)
    parte_vecchia = cartella / "offerte-attive-2026-12-17-x.jsonl.gz.part-001.gz"
    tmp_vecchio = cartella / "offerte-attive-ultimo.jsonl.gz.tmp"
    parte_vecchia.write_bytes(b"x")
    tmp_vecchio.write_bytes(b"x")
    _invecchia(parte_vecchia)
    _invecchia(tmp_vecchio)
    parte_giovane = cartella / "offerte-attive-2026-12-17-y.jsonl.gz.part-002.gz"
    tmp_giovane = cartella / "aziende-segnali-ultimo.jsonl.gz.tmp"
    parte_giovane.write_bytes(b"x")
    tmp_giovane.write_bytes(b"x")
    legit = cartella / "offerte-attive-2026-12-17-vivo.jsonl.gz"
    legit.write_bytes(b"vivo")
    (cartella / "manifest-ultimo.json").write_text("{}")
    flusso = cartella / "flusso"
    flusso.mkdir()
    tmp_flusso = flusso / "novita-20261217-051500.jsonl.gz.tmp"
    tmp_flusso.write_bytes(b"x")
    _invecchia(tmp_flusso)
    monkeypatch.setattr(esporta, "CARTELLA", str(cartella))
    fd = _lock_tmp(monkeypatch, tmp_path)
    try:
        esporta._pulisce_resti_orfani(fd)
    finally:
        os.close(fd)
    assert not staging_orfana.exists()
    assert not parte_vecchia.exists()
    assert not tmp_vecchio.exists()
    assert parte_giovane.exists() and tmp_giovane.exists()
    assert legit.exists() and (cartella / "manifest-ultimo.json").exists()
    assert tmp_flusso.exists()


def test_pulizia_senza_lock_reale_tenuto_non_cancella_nulla(monkeypatch, tmp_path):
    cartella = tmp_path / "exports"
    staging = cartella / ".staging-morta"
    staging.mkdir(parents=True)
    _scrivi_owner(staging, _owner_processo_morto())
    _invecchia(staging)
    vecchio = cartella / "offerte-attive-ultimo.jsonl.gz.tmp"
    vecchio.write_bytes(b"x")
    _invecchia(vecchio)
    monkeypatch.setattr(esporta, "CARTELLA", str(cartella))
    monkeypatch.setattr(esporta, "LOCK_PATH", str(tmp_path / "nivult-export.lock"))

    esporta._pulisce_resti_orfani()  # nessun fd
    esporta._pulisce_resti_orfani(-1)
    assert staging.exists() and vecchio.exists()

    fd = esporta._acquisisci_lock()
    os.close(fd)
    esporta._pulisce_resti_orfani(fd)  # lock gia' rilasciato
    assert staging.exists() and vecchio.exists()

    fd = esporta._acquisisci_lock()
    try:
        os.remove(esporta.LOCK_PATH)
        Path(esporta.LOCK_PATH).touch()  # inode sostituito sotto i piedi
        esporta._pulisce_resti_orfani(fd)
    finally:
        os.close(fd)
    assert staging.exists() and vecchio.exists()


def test_incidente_staging_giovane_di_processo_vivo_non_cancellata(monkeypatch, tmp_path):
    # Riproduce l'incidente delle 12:29:44: una staging giovane appartiene a
    # un processo VIVO (qui il pytest stesso, oltre a un figlio sleep) e non
    # deve essere cancellata nemmeno col lock reale acquisito.
    cartella = tmp_path / "exports"
    viva = cartella / ".staging-viva"
    viva.mkdir(parents=True)
    _scrivi_owner(viva, _owner_processo_vivo())
    parte_viva = viva / "offerte-attive-2026-12-17-x.jsonl.gz.part-000.gz"
    parte_viva.write_bytes(b"lavoro in corso")
    figlio = subprocess.Popen(["sleep", "30"])
    try:
        altra_viva = cartella / ".staging-figlio-vivo"
        altra_viva.mkdir()
        _scrivi_owner(altra_viva, _owner_processo_vivo(figlio.pid))
        (altra_viva / "dati.tmp").write_bytes(b"x")
        _invecchia(altra_viva)  # vecchia ma processo ancora vivo: NON si tocca
        tmp_giovane = cartella / "offerte-attive-ultimo.jsonl.gz.tmp"
        tmp_giovane.write_bytes(b"x")
        monkeypatch.setattr(esporta, "CARTELLA", str(cartella))
        fd = _lock_tmp(monkeypatch, tmp_path)
        try:
            esporta._pulisce_resti_orfani(fd)
        finally:
            os.close(fd)
        assert parte_viva.read_bytes() == b"lavoro in corso"
        assert (viva / esporta.OWNER_STAGING).exists()
        assert (altra_viva / "dati.tmp").exists()
        assert tmp_giovane.exists()
    finally:
        figlio.terminate()
        figlio.wait(timeout=10)


def test_pulizia_staging_senza_owner_solo_log_mai_cancellata(monkeypatch, tmp_path, caplog):
    cartella = tmp_path / "exports"
    senza = cartella / ".staging-senza-owner"
    senza.mkdir(parents=True)
    (senza / "vecchio.tmp").write_bytes(b"x")
    _invecchia(senza)
    monkeypatch.setattr(esporta, "CARTELLA", str(cartella))
    fd = _lock_tmp(monkeypatch, tmp_path)
    try:
        with caplog.at_level("INFO", logger="nivult.ats.esporta"):
            esporta._pulisce_resti_orfani(fd)
    finally:
        os.close(fd)
    assert senza.exists() and (senza / "vecchio.tmp").exists()
    assert "manca staging-owner.json" in caplog.text
    assert "NON rimossa" in caplog.text


def test_pulizia_morta_ma_giovane_o_modificata_di_recente(monkeypatch, tmp_path):
    cartella = tmp_path / "exports"
    morto = _owner_processo_morto()

    con_file_giovane = cartella / ".staging-file-giovane"
    con_file_giovane.mkdir(parents=True)
    _scrivi_owner(con_file_giovane, morto)
    _invecchia(con_file_giovane)
    (con_file_giovane / "appena-scritto.gz").write_bytes(b"x")  # mtime = adesso

    dir_toccata = cartella / ".staging-dir-giovane"
    dir_toccata.mkdir()
    _scrivi_owner(dir_toccata, morto)
    for figlio in dir_toccata.iterdir():
        _invecchia(figlio)
    # dir mtime = adesso (appena creata/modificata)

    riciclato = cartella / ".staging-pid-riciclato"
    riciclato.mkdir()
    owner_vivo = _owner_processo_vivo()
    _scrivi_owner(riciclato, {**owner_vivo, "avvio": owner_vivo["avvio"] + 10_000_000})
    _invecchia(riciclato)

    monkeypatch.setattr(esporta, "CARTELLA", str(cartella))
    fd = _lock_tmp(monkeypatch, tmp_path)
    try:
        esporta._pulisce_resti_orfani(fd)
    finally:
        os.close(fd)
    assert con_file_giovane.exists()
    assert dir_toccata.exists()
    assert not riciclato.exists(), "PID riciclato = processo originale morto: orfana"


def test_pulizia_altro_host_owner_invalido_e_symlink_non_toccati(monkeypatch, tmp_path):
    cartella = tmp_path / "exports"
    morto = _owner_processo_morto()

    altro_host = cartella / ".staging-altro-host"
    altro_host.mkdir(parents=True)
    _scrivi_owner(altro_host, {**morto, "host": "n5-operaio"})
    _invecchia(altro_host)

    invalido = cartella / ".staging-owner-invalido"
    invalido.mkdir()
    (invalido / esporta.OWNER_STAGING).write_text('{"pid": -1, "avvio": "boh"}')
    _invecchia(invalido)

    bersaglio = tmp_path / "bersaglio"
    bersaglio.mkdir()
    (bersaglio / "dati.txt").write_text("non toccare")
    link = cartella / ".staging-symlink"
    link.symlink_to(bersaglio, target_is_directory=True)

    monkeypatch.setattr(esporta, "CARTELLA", str(cartella))
    fd = _lock_tmp(monkeypatch, tmp_path)
    try:
        esporta._pulisce_resti_orfani(fd)
    finally:
        os.close(fd)
    assert altro_host.exists()
    assert invalido.exists()
    assert link.is_symlink() and (bersaglio / "dati.txt").read_text() == "non toccare"


def test_pulizia_resti_orfani_cartella_assente(monkeypatch, tmp_path):
    monkeypatch.setattr(esporta, "CARTELLA", str(tmp_path / "mai-esistita"))
    esporta._pulisce_resti_orfani()  # nessuna eccezione
    fd = _lock_tmp(monkeypatch, tmp_path)
    try:
        esporta._pulisce_resti_orfani(fd)  # nessuna eccezione
    finally:
        os.close(fd)


def test_apri_su_staging_sparita_errore_immediato_senza_ricrearla(monkeypatch, tmp_path):
    staging = tmp_path / ".staging-sparita"
    monkeypatch.setattr(esporta, "CARTELLA", str(staging))
    with pytest.raises(esporta.StagingSparitaError, match="staging sparita"):
        esporta._apri("offerte-attive")
    assert not staging.exists(), "non deve ricreare silenziosamente una staging sparita"

    staging.mkdir()  # ricreata vuota, senza staging-owner.json: non e' piu' la nostra
    with pytest.raises(esporta.StagingSparitaError, match="staging sparita"):
        esporta._apri("offerte-attive")
    with pytest.raises(esporta.StagingSparitaError, match="staging sparita"):
        esporta._vetrina_merge({"offerte": 1})
    with pytest.raises(esporta.StagingSparitaError, match="staging sparita"):
        esporta._pubblica_file(str(staging / "offerte-attive-x.jsonl.gz"), 0)


def test_coppia_staging_rimossa_a_meta_errore_chiaro_immediato(banco, monkeypatch):
    _db, radice = banco
    attive_reale = esporta.attive
    aziende_reale = esporta.aziende

    def attive_poi_sparizione(*args, **kwargs):
        risultato = attive_reale(*args, **kwargs)
        shutil.rmtree(esporta.CARTELLA)
        return risultato

    monkeypatch.setattr(esporta, "attive", attive_poi_sparizione)
    with pytest.raises(esporta.StagingSparitaError, match="staging sparita"):
        esporta.esporta_coppia("dsn-finto")
    assert esporta.CARTELLA == str(radice)
    assert not (radice / "manifest-ultimo.json").exists()
    assert not list(radice.glob(".staging-*"))

    monkeypatch.setattr(esporta, "attive", attive_reale)

    def aziende_poi_sparizione(*args, **kwargs):
        risultato = aziende_reale(*args, **kwargs)
        shutil.rmtree(esporta.CARTELLA)
        return risultato

    monkeypatch.setattr(esporta, "aziende", aziende_poi_sparizione)
    with pytest.raises(esporta.StagingSparitaError, match="staging sparita"):
        esporta.esporta_coppia("dsn-finto")
    assert esporta.CARTELLA == str(radice)
    assert not (radice / "manifest-ultimo.json").exists()
    assert not list(radice.glob(".staging-*"))


def test_worker_che_perde_la_propria_parte_fallisce_subito(banco, monkeypatch):
    def worker_cancella_parte(task):
        Path(task["part_path"]).write_bytes(b"parziale")
        os.remove(task["part_path"])
        esporta._verifica_parte(task["part_path"])
        return {"n": 0}

    monkeypatch.setattr(esporta, "_worker_attive", worker_cancella_parte)
    with pytest.raises(WorkerError, match="StagingSparitaError"):
        esporta.attive("dsn-finto", workers=2)


def test_conftest_reindirizza_percorsi_e_blocca_scritture_reali(tmp_path):
    import conftest as guardia

    for chiave in ("NIVULT_EXPORT_DIR", "EXPORT_DIR", "NIVULT_EXPORT_LOCK",
                   "API_CLIENTI_DB", "DUCKDB_TEMP_DIR", "PORTAL_EXPORT_DIR",
                   "NIVULT_VETRINA_SEO_DIR", "NIVULT_TECH_SYNC_LOCK"):
        assert Path(os.environ[chiave]).is_relative_to(tmp_path), chiave
    assert Path(esporta.CARTELLA).is_relative_to(tmp_path)
    assert Path(esporta.LOCK_PATH).is_relative_to(tmp_path)

    def _scrivi_con_open(percorso) -> None:
        with open(percorso, "w") as f:
            f.write("x")

    link = tmp_path / "scorciatoia-exports"
    link.symlink_to("/opt/nivult/exports", target_is_directory=True)
    operazioni = [
        lambda: _scrivi_con_open("/opt/nivult/exports/guardia-test"),
        lambda: Path("/opt/nivult/exports/guardia-test").write_text("x"),
        lambda: Path("/mnt/HC_Volume_106941692/guardia-test").write_bytes(b"x"),
        lambda: os.open("/opt/nivult/exports/guardia-test", os.O_WRONLY | os.O_CREAT),
        lambda: os.remove("/opt/nivult/exports/guardia-test"),
        lambda: shutil.rmtree("/opt/nivult/exports/.staging-viva"),
        lambda: os.makedirs("/mnt/HC_Volume_106941692/duckdb-tmp"),
        lambda: os.replace(tmp_path / "x", "/opt/nivult/exports/x"),
        lambda: os.rename("/opt/nivult/exports/x", tmp_path / "x"),
        lambda: os.symlink(tmp_path / "x", "/opt/nivult/exports/x"),
        lambda: tempfile.mkdtemp(dir="/opt/nivult/exports"),
        lambda: _scrivi_con_open(link / "guardia-test"),
        lambda: subprocess.Popen(
            ["true"], env={**os.environ, "NIVULT_EXPORT_DIR": "/opt/nivult/exports"}),
    ]
    for op in operazioni:
        with pytest.raises(guardia.ScritturaProduzioneVietata):
            op()

    # La sola lettura sotto /opt/nivult resta consentita (nessun blocco della guardia).
    with (pytest.raises((FileNotFoundError, IsADirectoryError)),
          open("/opt/nivult/exports/file-inesistente-guardia", "r")):
        pass


def test_preflight_seriale_invariato_e_parallelo_raddoppia(monkeypatch):
    # il picco parallelo e' il DOPPIO del file attive (~12 GB, oggi ~24 GB
    # con piu' worker): seriale ~12, parallelo ~24. Se CARTELLA sta sullo
    # stesso volume di pgdata i fabbisogni si SOMMANO (10 + 12/24 sul volume).
    uso = shutil.disk_usage
    volume = esporta._VOLUME_PGDATA

    def fallisce(workers, *, libero_vol, libero_export, stesso_volume):
        monkeypatch.setattr(
            shutil, "disk_usage",
            lambda p: (uso(volume)._replace(free=libero_vol) if p == volume
                       else uso(p)._replace(free=libero_export)))
        monkeypatch.setattr(esporta, "_stesso_volume", lambda a, b: stesso_volume)
        try:
            esporta._preflight_spazio(workers)
            return False
        except SystemExit:
            return True

    # dischi separati: volume sempre a posto, export decide
    assert not fallisce(1, libero_vol=100 << 30, libero_export=12 << 30, stesso_volume=False)
    assert fallisce(1, libero_vol=100 << 30, libero_export=11 << 30, stesso_volume=False)
    assert not fallisce(4, libero_vol=100 << 30, libero_export=24 << 30, stesso_volume=False)
    assert fallisce(4, libero_vol=100 << 30, libero_export=23 << 30, stesso_volume=False)
    # stesso volume: si sommano temporanei (10) + export (12/24)
    assert not fallisce(1, libero_vol=22 << 30, libero_export=22 << 30, stesso_volume=True)
    assert fallisce(1, libero_vol=21 << 30, libero_export=21 << 30, stesso_volume=True)
    assert not fallisce(4, libero_vol=34 << 30, libero_export=34 << 30, stesso_volume=True)
    assert fallisce(4, libero_vol=33 << 30, libero_export=33 << 30, stesso_volume=True)
    monkeypatch.setattr(shutil, "disk_usage", uso)
