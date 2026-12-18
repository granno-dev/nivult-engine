"""Senza DB: la scelta «coppia riparata -> salta» di consolida_slug_caso."""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from consolida_slug_caso import e_riparata, fondi


class ConnFinta:
    def __init__(self, righe):
        self.righe, self.scritture = righe, []

    def execute(self, q, p=None):
        if q.lstrip().startswith(("DELETE", "UPDATE")):
            self.scritture.append(q)
        righe = self.righe
        return type("R", (), {"fetchall": lambda s: righe})()


def test_coppia_riparata_salta():
    assert e_riparata("ripara:nomi", None)
    assert e_riparata(None, "ripara:x")
    assert not e_riparata(None, "gleif", "")
    c = ConnFinta([("A", "ripara:nomi", None), ("a", None, None)])
    st = fondi(c, "p", "a", "A", True)
    assert st["saltato"] and not c.scritture, st


