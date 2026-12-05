from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy

import pytest

from nivult.ats import seed_tech_catalog as seed_module
from nivult.ats.seed_tech_catalog import CollisioneSemantica, main, seed
from nivult.ats.tech_matcher import Technology


class Risultato:
    def __init__(self, rows=()):
        self.rows = list(rows)

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0] if self.rows else None


class ConnessioneFake:
    def __init__(self):
        self.catalog = []
        self.aliases = []
        self.rules = []
        self.next_ids = {"catalog": 1, "aliases": 1, "rules": 1}
        self.calls = []
        self.transactions = 0
        self.commits = 0
        self.rollbacks = 0

    def aggiungi_tecnologia(self, slug, name, *, aliases=()):
        technology_id = self.next_ids["catalog"]
        self.next_ids["catalog"] += 1
        self.catalog.append({
            "technology_id": technology_id,
            "public_slug": slug,
            "canonical_name": name,
            "category": "static",
            "provenance": [],
            "status": "pending_backfill",
            "source_present": True,
            "published_at": None,
        })
        for alias, fold in aliases:
            alias_id = self.next_ids["aliases"]
            self.next_ids["aliases"] += 1
            self.aliases.append({
                "alias_id": alias_id,
                "technology_id": technology_id,
                "alias": alias,
                "alias_fold": fold,
                "provenance": "test",
            })
        return technology_id

    def _snapshot(self):
        return deepcopy((self.catalog, self.aliases, self.rules, self.next_ids))

    @contextmanager
    def transaction(self):
        self.transactions += 1
        snapshot = self._snapshot()
        try:
            yield
        except Exception:
            self.catalog, self.aliases, self.rules, self.next_ids = snapshot
            self.rollbacks += 1
            raise
        else:
            self.commits += 1

    def execute(self, sql, params=()):
        normalized = " ".join(sql.split())
        self.calls.append((normalized, params))
        if normalized.startswith("SELECT technology_id, public_slug, canonical_name"):
            slug, name = params
            return Risultato([
                row for row in self.catalog
                if row["public_slug"] == slug or row["canonical_name"] == name
            ])
        if normalized.startswith("SELECT a.alias_id"):
            if len(params) == 1:
                selected = [row for row in self.aliases if row["alias_fold"] == params[0]]
            else:
                fold, technology_id, alias = params
                selected = [
                    row for row in self.aliases
                    if row["alias_fold"] == fold
                    or (row["technology_id"] == technology_id and row["alias"] == alias)
                ]
            rows = []
            for row in selected:
                owner = next(
                    c for c in self.catalog if c["technology_id"] == row["technology_id"])
                rows.append({**row, **owner})
            return Risultato(rows)
        if normalized.startswith("SELECT rule_id FROM technology_context_rules"):
            technology_id, rule_name = params
            return Risultato([
                row for row in self.rules
                if row["technology_id"] == technology_id and row["rule_name"] == rule_name
            ])
        if normalized.startswith("INSERT INTO technology_catalog"):
            slug, name, category, provenance = params
            if any(row["public_slug"] == slug or row["canonical_name"] == name
                   for row in self.catalog):
                return Risultato()
            technology_id = self.next_ids["catalog"]
            self.next_ids["catalog"] += 1
            row = {
                "technology_id": technology_id,
                "public_slug": slug,
                "canonical_name": name,
                "category": category,
                "provenance": provenance.obj,
                "status": "pending_backfill",
                "source_present": True,
                "published_at": None,
            }
            self.catalog.append(row)
            return Risultato([row])
        if normalized.startswith("INSERT INTO technology_aliases"):
            technology_id, alias, fold, provenance = params
            if any(row["alias_fold"] == fold
                   or (row["technology_id"] == technology_id and row["alias"] == alias)
                   for row in self.aliases):
                return Risultato()
            alias_id = self.next_ids["aliases"]
            self.next_ids["aliases"] += 1
            row = {
                "alias_id": alias_id,
                "technology_id": technology_id,
                "alias": alias,
                "alias_fold": fold,
                "provenance": provenance,
            }
            self.aliases.append(row)
            return Risultato([row])
        if normalized.startswith("INSERT INTO technology_context_rules"):
            technology_id, rule_name = params
            if any(row["technology_id"] == technology_id and row["rule_name"] == rule_name
                   for row in self.rules):
                return Risultato()
            rule_id = self.next_ids["rules"]
            self.next_ids["rules"] += 1
            row = {
                "rule_id": rule_id,
                "technology_id": technology_id,
                "rule_name": rule_name,
                "positive_pattern": None,
                "negative_pattern": None,
            }
            self.rules.append(row)
            return Risultato([row])
        raise AssertionError(f"SQL non simulato: {normalized}")


CATALOGO_TEST = (
    Technology("python", "Python", ("Py",), rule="python"),
    Technology("nuova", "Nuova", published=False),
)


def test_dry_run_esegue_solo_select_e_non_consuma_sequence():
    conn = ConnessioneFake()

    stats = seed(conn, catalogo=CATALOGO_TEST)

    assert stats == {
        "dry_run": True,
        "catalog_missing": 2,
        "aliases_missing": 3,
        "rules_missing": 1,
        "catalog_inserted": 0,
        "aliases_inserted": 0,
        "rules_inserted": 0,
    }
    assert all(sql.startswith("SELECT") for sql, _params in conn.calls)
    assert conn.catalog == conn.aliases == conn.rules == []
    assert conn.next_ids == {"catalog": 1, "aliases": 1, "rules": 1}
    assert conn.transactions == 0


def test_apply_inserisce_una_sola_transazione_e_seconda_apply_e_idempotente():
    conn = ConnessioneFake()

    primo = seed(conn, apply=True, catalogo=CATALOGO_TEST)
    secondo = seed(conn, apply=True, catalogo=CATALOGO_TEST)

    assert primo["catalog_inserted"] == 2
    assert primo["aliases_inserted"] == 3
    assert primo["rules_inserted"] == 1
    assert secondo["catalog_missing"] == 0
    assert secondo["aliases_missing"] == 0
    assert secondo["rules_missing"] == 0
    assert secondo["catalog_inserted"] == 0
    assert secondo["aliases_inserted"] == 0
    assert secondo["rules_inserted"] == 0
    assert conn.transactions == conn.commits == 2
    assert all(row["status"] == "pending_backfill" and row["published_at"] is None
               for row in conn.catalog)
    assert all(row["category"] == "static" for row in conn.catalog)
    assert all(row["provenance"] == ["tech_matcher.CATALOGO"] for row in conn.catalog)
    assert all(row["provenance"] == "tech_matcher.CATALOGO" for row in conn.aliases)
    assert conn.rules[0]["rule_name"] == "python"
    assert conn.rules[0]["positive_pattern"] is None
    assert conn.rules[0]["negative_pattern"] is None


@pytest.mark.parametrize(("slug", "name"), [("python", "Altro"), ("altro", "Python")])
def test_collisione_slug_o_nome_canonico_fallisce_esplicitamente(slug, name):
    conn = ConnessioneFake()
    conn.aggiungi_tecnologia(slug, name)

    with pytest.raises(CollisioneSemantica, match="conflitto tecnologia"):
        seed(conn, catalogo=(Technology("python", "Python"),))

    assert len(conn.catalog) == 1
    assert all(sql.startswith("SELECT") for sql, _params in conn.calls)


def test_alias_fold_di_un_altra_tecnologia_fallisce_anche_in_dry_run():
    conn = ConnessioneFake()
    conn.aggiungi_tecnologia("python", "Python")
    conn.aggiungi_tecnologia("altra", "Altra", aliases=(("Py", "py"),))

    with pytest.raises(CollisioneSemantica, match="alias_fold 'py'"):
        seed(conn, catalogo=(Technology("python", "Python", ("Py",)),))


def test_collisione_durante_apply_annulla_intera_transazione():
    conn = ConnessioneFake()
    conn.aggiungi_tecnologia("altra", "Altra", aliases=(("Py", "py"),))
    catalogo = (
        Technology("prima", "Prima"),
        Technology("python", "Python", ("Py",)),
    )

    with pytest.raises(CollisioneSemantica, match="alias_fold 'py'"):
        seed(conn, apply=True, catalogo=catalogo)

    assert [row["public_slug"] for row in conn.catalog] == ["altra"]
    assert [(row["alias"], row["alias_fold"]) for row in conn.aliases] == [("Py", "py")]
    assert conn.rules == []
    assert conn.transactions == 1
    assert conn.commits == 0
    assert conn.rollbacks == 1


def test_collisioni_interne_alla_sorgente_non_vengono_nascoste():
    conn = ConnessioneFake()
    catalogo = (Technology("uno", "Uno", ("Shared",)),
                Technology("due", "Due", ("shared",)))

    with pytest.raises(CollisioneSemantica, match="condiviso"):
        seed(conn, catalogo=catalogo)
    assert conn.calls == []


def test_cli_default_dry_run_e_dsn_da_ambiente(monkeypatch):
    catturato = {}

    def esegui_fake(dsn, *, apply=False):
        catturato.update(dsn=dsn, apply=apply)
        return {"dry_run": not apply}

    monkeypatch.setenv("ATS_DATABASE_URL", "postgresql://unit-test.invalid/nivult")
    monkeypatch.setattr(seed_module, "esegui", esegui_fake)

    assert main([]) == 0
    assert catturato == {"dsn": "postgresql://unit-test.invalid/nivult", "apply": False}
