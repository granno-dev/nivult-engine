"""Fonti escluse dalla raccolta e dalla distribuzione pubblica (16/12/2026).

Decisione di Giuseppe del 16/12/2026 (report `.kimi-logs/gennaio/compliance-fonti-20261216.md`):
- Bundesagentur (`bundesanstellung`, slug pubblico `bundesagentur`): credenziali
  non autorizzate alla redistribuzione (CLAUDE.md) e nessun accordo partner;
- MyCareersFuture (`mycareersfuture`): Terms §5, §15-16 vietano riproduzione e
  distribuzione senza permesso scritto SWDA;
- ePraca (`epraca`): backend JSON non ufficiale senza licenza aperta verificata.

Le righe storiche restano in `ats_jobs` (nessuna cancellazione), ma non si
raccolgono piu' e non escono verso i clienti. Modulo volutamente leggero:
nessun import di rete o database, cosi' lo possono leggere export, API, ponte
e generatore SEO senza effetti collaterali.
"""
from __future__ import annotations

PIATTAFORME_ESCLUSE_PUBBLICO = frozenset({
    "bundesanstellung", "mycareersfuture", "epraca",
})

SLUG_PUBBLICI_ESCLUSI = frozenset({
    "bundesanstellung", "bundesagentur", "mycareersfuture", "epraca",
})


def escludi_sql(colonna: str = "platform_id") -> str:
    """Predicato SQL statico (nessun input esterno) per escludere le tre fonti.

    Conserva le righe con fonte NULL (es. eventi storici senza `ats`)."""
    valori = ", ".join(f"'{p}'" for p in sorted(PIATTAFORME_ESCLUSE_PUBBLICO))
    return f"({colonna} IS NULL OR {colonna} NOT IN ({valori}))"
