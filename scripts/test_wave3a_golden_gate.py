from nivult.ats.domini import normalizza_dominio
from nivult.ats.enums import normalizza_remote, normalizza_seniority
from nivult.ats.golden_gate import GoldenRegressionGate
from nivult.ats.testo import pulito


def distribuzioni_base():
    testi = [
        "Caffè <b>Python</b>",
        "&lt;b&gt;Python&lt;/b&gt;",
        "&amp;lt;p&amp;gt;Ciao&amp;lt;/p&amp;gt;",
        "日本語　テスト。",
        "C++ e C#; x < 5",
    ]
    domini = [
        "https://jobs.lever.co/acme/1",
        "https://www.adp.com/careers",
        "https://workday.com",
        "https://oracle.com",
        "not a domain",
    ]
    return {
        "testo_vuoto": {str(sum(not pulito(x) for x in testi)): 20},
        "dominio_valido": {str(sum(normalizza_dominio(x) is not None for x in domini)): 20},
        "remote_nullo": {str(sum(normalizza_remote(x) is None for x in ("Remote", "", "?"))): 20},
        "seniority_nullo": {str(sum(normalizza_seniority(x) is None for x in ("?", "", None))): 20},
    }


def test_golden_gate_base_accetta_distribuzione_invariata():
    risultato = GoldenRegressionGate(alert=lambda _: None).evaluate(
        distribuzioni_base(), distribuzioni_base())
    assert risultato.passed
    assert len(risultato.deltas) == 4


def test_golden_gate_blocca_salto_e_avvisa_telegram_mockato():
    messaggi = []
    gate = GoldenRegressionGate(alert=messaggi.append)
    risultato = gate.evaluate({"city": {"Napoli": 100}}, {"city": {"Napoli": 90}})
    assert not risultato.passed
    assert "delta -10.00%" in risultato.errors[0]
    assert len(messaggi) == 1


def test_golden_gate_hard_failure_e_alert_rotto_restano_fail_closed():
    def rotto(_):
        raise RuntimeError("offline")

    risultato = GoldenRegressionGate(alert=rotto).evaluate(
        {}, {}, hard_errors=("Reggio Emilia in technology",))
    assert not risultato.passed
    assert risultato.errors[0] == "Reggio Emilia in technology"
    assert "alert Telegram fallito" in risultato.errors[-1]


def test_golden_gate_aggiunte_solo_se_dichiarate():
    gate = GoldenRegressionGate()
    candidato = {"city": {"Naples": 20}}
    assert not gate.evaluate({"city": {}}, candidato).passed
    assert gate.evaluate(
        {"city": {}}, candidato,
        allowed_additions={"city": frozenset({"Naples"})}).passed


def test_golden_gate_supporto_piccolo_non_causa_rumore():
    assert GoldenRegressionGate().evaluate(
        {"remote": {"onsite": 10}}, {"remote": {"onsite": 0}}).passed
