from datetime import UTC, datetime

import pytest

from nivult.ponte_ats import _come_rawjob


def _riga(description):
    return {
        "id": "ats-rtx",
        "title": "HR Manager",
        "url": "https://acme.example/jobs/1",
        "country": "IT",
        "city": "Rome",
        "posted_at": datetime.now(UTC),
        "date_posted_declared": True,
        "salary_min": None,
        "salary_max": None,
        "salary_currency": None,
        "salary_period": None,
        "salary_da": None,
        "raw": {"description": description},
        "seniority": None,
        "remote": None,
        "skills": [],
        "lang": "it",
        "family": "Human Resources",
        "company_name": "Acme",
        "site_domain": "acme.example",
        "company_logo": None,
        "valid_through": None,
    }


@pytest.mark.parametrize("description", [
    {"en": "Country: United States of America. Location: US-NY-ROME-104"},
    None,
    "Country: United States of America. Location: US-NY-ROME-104",
])
def test_rtx_description_non_stringa_o_testuale(description):
    riga = _come_rawjob(_riga(description))

    expected = ["IT"] if description is None else ["US"]
    assert riga.countries == expected
