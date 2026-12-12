import pytest

from nivult.api_clienti import vivo
from nivult.api_clienti.vivo import _riga_export
from nivult.ats.esporta import _riga_attiva
from test_esporta_v2 import _row


@pytest.fixture(autouse=True)
def nessun_benchmark(monkeypatch):
    monkeypatch.setattr(vivo, "_bench_stipendi", dict)


def _live(r):
    return {
        "id": str(r[0]), "title": r[1], "platform_id": r[2], "slug": r[3],
        "company": r[4], "url": r[5], "country": r[6], "city": r[7],
        "location": r[8], "lang": r[9], "seniority": r[10], "remote": r[11],
        "skills": r[12], "salary_min": r[13], "salary_max": r[14],
        "salary_currency": r[15], "posted_at": r[16], "first_seen": r[17],
        "last_seen": r[18], "description": r[19], "category": r[20],
        "employment_type": r[21], "languages_required": r[22],
        "external_id": r[23], "department": r[24], "orario": r[25],
        "durata": r[26], "salary_period": r[27], "salary_da": r[28],
        "posted_at_estimated": r[29], "tecnologie": r[30], "sintesi": r[31],
        "sintesi_da": r[32], "management_level": r[33],
        "is_decision_maker": r[34], "shift_schedule": r[35], "work_hours": r[36],
        "is_urgently_hiring": r[37], "benefits": r[38], "salary_text": r[39],
        "valid_through": r[40], "state": r[41], "postal_code": r[42],
        "latitude": r[43], "longitude": r[44], "geo_da": r[45],
        "applicants_count": r[46], "is_easy_apply": r[47], "job_sources": r[48],
        "content_updated_at": r[49], "source_type": r[50], "company_domain": r[51],
    }


def _confronta(r):
    bulk = _riga_attiva(r, {})
    live = _riga_export(_live(r))
    campi = (
        "title", "description", "company_domain", "country", "city", "state",
        "seniority", "remote", "employment_type", "category", "source_type",
    )
    assert {campo: bulk.get(campo) for campo in campi} == {
        campo: live.get(campo) for campo in campi}
    return bulk


def test_titolo_descrizione_e_dominio_ats_sono_identici_bulk_live():
    r = _row(site_domain="https://jobs.lever.co/acme/1")
    r[1] = "543"
    r[5] = "https://jobs.example/job/paris/data-engineer/543/"
    r[19] = "&lt;b&gt;Python&lt;/b&gt; &amp; C++"
    record = _confronta(r)
    assert record["title"] == "Data engineer"
    assert record["description"] == "Python & C++"
    assert record["company_domain"] is None


def test_corporate_e_valori_enum_invalidi_sono_identici_bulk_live():
    # dominio corporate non denylist: adp.com e' in _HOSTED_ATS dal 07/12
    # (4b91476) e normalizza a None — non e' piu' un caso «corporate valido»
    r = _row(site_domain="https://www.examplecorp.com/careers")
    r[10], r[11], r[20], r[21] = "unknown", "unknown", "unknown", "unknown"
    record = _confronta(r)
    assert record["company_domain"] == "examplecorp.com"
    for campo in ("seniority", "remote", "employment_type", "category"):
        assert record[campo] is None


def test_remote_placeholder_non_finisce_in_city():
    r = _row(site_domain=None)
    r[6] = None
    r[7] = r[8] = "Remote"
    r[11] = None
    record = _confronta(r)
    assert record["city"] is None
    assert record["remote"] == "remote"
