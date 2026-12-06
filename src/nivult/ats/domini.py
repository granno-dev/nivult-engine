"""Compatibilità con il normalizzatore condiviso dei domini aziendali."""
from __future__ import annotations

from nivult.domain_guard import normalize_company_domain


def normalizza_dominio(valore: object) -> str | None:
    """Restituisce l'eTLD+1 ASCII di un URL o dominio aziendale, altrimenti None."""
    return normalize_company_domain(valore)


__all__ = ["normalizza_dominio"]
