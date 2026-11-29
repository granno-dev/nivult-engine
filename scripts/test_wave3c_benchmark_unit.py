import pytest

from nivult.ats import benchmark_salari as benchmark


def _cella(n=20, companies=None, currency="EUR", seniority="senior", valore=40000):
    companies = companies if companies is not None else n
    return [
        ("IT", currency, "Software", seniority, f"azienda-{i % companies}", valore)
        for i in range(n)
    ]


def _normalizza(sql):
    return " ".join(sql.lower().split())


def test_sql_valida_range_annualizza_e_usa_la_media_geometrica():
    sql = _normalizza(benchmark.SQL_OSSERVATI)

    assert "j.salary_min <= j.salary_max" in sql
    assert "j.salary_max <= j.salary_min * 4" in sql
    assert "sqrt(min_annuo * max_annuo)" in sql
    assert "coalesce(min_annuo, max_annuo)" in sql
    assert "when 'hour' then j.salary_min * 2080" in sql
    assert "when 'month' then j.salary_max * 12" in sql
    assert "upper(btrim(j.salary_currency)) as currency" in sql
    assert "group by" not in sql


def test_sql_genera_pool_senza_mescolare_le_chiavi_di_partizione():
    sql = _normalizza(benchmark.SQL_OSSERVATI)

    assert "union all" in sql
    assert "select country, currency, family, '' as seniority" in sql
    assert "where seniority <> ''" in sql
    assert "order by country, currency, family, seniority" in sql
    assert "having" not in sql


def test_meno_di_20_annunci_non_produce_cella():
    assert benchmark._cella(_osservati(_cella(19))) is None


def test_meno_di_5_aziende_non_produce_cella_anche_con_20_annunci():
    osservati = [("azienda", 40000)] * 20

    assert benchmark._cella(osservati) is None


def test_soglia_n_applicata_dopo_trimming():
    diciannove_normali_e_outlier = [
        (f"azienda-{i}", 900000 if i == 19 else 40000) for i in range(20)
    ]
    venti_normali_e_outlier = [
        (f"azienda-{i}", 900000 if i == 20 else 40000) for i in range(21)
    ]

    assert benchmark._cella(diciannove_normali_e_outlier) is None
    cella = benchmark._cella(venti_normali_e_outlier)
    assert cella == (40000, 40000, 40000, 20, 20)


def test_soglia_aziende_applicata_dopo_trimming():
    osservati = [(f"azienda-{i % 4}", 40000) for i in range(20)]
    osservati.append(("quinta-azienda-solo-outlier", 900000))

    assert benchmark._cella(osservati) is None


def test_trimming_log_mad_iqr_deterministico():
    osservati = [(f"azienda-{i}", 40000 + i * 100) for i in range(20)]
    osservati.append(("outlier", 900000))

    primo = benchmark._trim_log(osservati)
    secondo = benchmark._trim_log(list(reversed(osservati)))

    assert sorted(primo) == sorted(secondo)
    assert ("outlier", 900000) not in primo
    assert len(primo) == 20


def test_valute_miste_restano_celle_distinte():
    righe = sorted(_cella(currency="EUR") + _cella(currency="USD"))

    celle = list(benchmark._costruisci_celle(righe))

    assert [(riga[1], riga[7]) for riga in celle] == [("EUR", 20), ("USD", 20)]


def _osservati(righe):
    return [(riga[4], riga[5]) for riga in righe]


class _Risultato:
    def __init__(self, riga=None):
        self.riga = riga

    def fetchone(self):
        return self.riga


class _Cursore:
    def __init__(self, conn, name=None):
        self.conn = conn
        self.name = name

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, parametri=None):
        self.conn.operazioni.append(("select" if self.name else "execute", sql))
        return _Risultato()

    def executemany(self, sql, righe):
        righe = list(righe)
        self.conn.operazioni.append(("staging", sql))
        self.conn.staging.extend(righe)

    def __iter__(self):
        yield from self.conn.righe


class _Connessione:
    def __init__(self, righe=(), companies_presente=True):
        self.righe = righe
        self.companies_presente = companies_presente
        self.operazioni = []
        self.staging = []
        self.chiusura = None

    def __enter__(self):
        self.operazioni.append(("begin", ""))
        return self

    def __exit__(self, exc_type, exc, tb):
        self.chiusura = "rollback" if exc_type else "commit"
        self.operazioni.append((self.chiusura, ""))
        return False

    def execute(self, sql, parametri=None):
        tipo = "execute_delete" if sql.startswith("DELETE FROM") else "execute"
        self.operazioni.append((tipo, sql))
        if "information_schema.columns" in sql:
            return _Risultato((1,) if self.companies_presente else None)
        return _Risultato()

    def cursor(self, name=None):
        return _Cursore(self, name)


def _installa_connessione(monkeypatch, conn):
    parametri = []

    def connect(dsn, autocommit):
        parametri.append({"dsn": dsn, "autocommit": autocommit})
        return conn

    monkeypatch.setattr(benchmark.psycopg, "connect", connect)
    return parametri


def test_staging_e_swap_sono_una_sola_transazione_senza_truncate(monkeypatch):
    conn = _Connessione(sorted(_cella()))
    parametri = _installa_connessione(monkeypatch, conn)

    assert benchmark.aggiorna("postgresql://test") == {"celle": 1}

    assert parametri == [
        {"dsn": "postgresql://test", "autocommit": False},
        {"dsn": "postgresql://test", "autocommit": True},
    ]
    assert any("ANALYZE stipendi_benchmark" in sql for _, sql in conn.operazioni)
    tipi = [tipo for tipo, _ in conn.operazioni]
    assert tipi.index("staging") < tipi.index("execute_delete")
    assert conn.chiusura == "commit"
    assert len(conn.staging) == 1
    assert all("TRUNCATE" not in sql.upper() for _, sql in conn.operazioni)
    delete = conn.operazioni[tipi.index("execute_delete")][1]
    assert "DELETE FROM stipendi_benchmark" in delete
    swap = conn.operazioni[tipi.index("execute_delete") + 1][1]
    assert "FROM pg_temp.stipendi_benchmark_staging" in swap


def test_ddl_companies_eseguito_solo_se_la_colonna_manca(monkeypatch):
    conn = _Connessione(companies_presente=False)
    _installa_connessione(monkeypatch, conn)

    benchmark.aggiorna("postgresql://test")

    alter = [sql for _, sql in conn.operazioni if "ALTER TABLE stipendi_benchmark" in sql]
    assert len(alter) == 1
    assert "ADD COLUMN companies int NOT NULL DEFAULT 0" in alter[0]


class _CursoreCheFallisce(_Cursore):
    def __iter__(self):
        yield from self.conn.righe
        raise RuntimeError("lettura interrotta")


class _ConnessioneCheFallisce(_Connessione):
    def cursor(self, name=None):
        if name:
            return _CursoreCheFallisce(self, name)
        return _Cursore(self)


def test_errore_prima_dello_swap_lascia_la_tabella_pubblica_intatta(monkeypatch):
    righe = sorted(_cella(currency="EUR") + _cella(currency="USD"))
    conn = _ConnessioneCheFallisce(righe)
    _installa_connessione(monkeypatch, conn)
    monkeypatch.setattr(benchmark, "_BATCH", 1)

    with pytest.raises(RuntimeError, match="lettura interrotta"):
        benchmark.aggiorna("postgresql://test")

    assert len(conn.staging) == 1
    assert conn.chiusura == "rollback"
    assert not any("DELETE FROM stipendi_benchmark" in sql for _, sql in conn.operazioni)
    assert not any(
        "INSERT INTO stipendi_benchmark" in sql for _, sql in conn.operazioni
    )
