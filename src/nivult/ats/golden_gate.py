"""Golden Regression Gate locale per gli snapshot della data quality."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class DeltaDistribuzione:
    campo: str
    valore: str
    prima: int
    dopo: int
    relativo: float | None


@dataclass(frozen=True, slots=True)
class GoldenResult:
    passed: bool
    errors: tuple[str, ...] = field(default_factory=tuple)
    deltas: tuple[DeltaDistribuzione, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict:
        return {
            "passed": self.passed,
            "errors": list(self.errors),
            "deltas": [
                {
                    "campo": d.campo,
                    "valore": d.valore,
                    "prima": d.prima,
                    "dopo": d.dopo,
                    "relativo": d.relativo,
                }
                for d in self.deltas
            ],
        }


class GoldenRegressionGate:
    def __init__(
            self, *, soglia: float = 0.05, supporto_minimo: int = 20,
            alert: Callable[[str], None] | None = None):
        if not 0 < soglia <= 1:
            raise ValueError("soglia deve essere in (0, 1]")
        if supporto_minimo < 1:
            raise ValueError("supporto_minimo deve essere positivo")
        self.soglia = soglia
        self.supporto_minimo = supporto_minimo
        self.alert = alert

    def evaluate(
            self,
            baseline: Mapping[str, Mapping[str, int]],
            candidate: Mapping[str, Mapping[str, int]],
            *, hard_errors: tuple[str, ...] = (),
            allowed_additions: Mapping[str, frozenset[str]] | None = None,
    ) -> GoldenResult:
        errors = list(hard_errors)
        deltas: list[DeltaDistribuzione] = []
        additions = allowed_additions or {}
        for campo in sorted(set(baseline) | set(candidate)):
            prima = baseline.get(campo, {})
            dopo = candidate.get(campo, {})
            for valore in sorted(set(prima) | set(dopo)):
                a, b = int(prima.get(valore, 0)), int(dopo.get(valore, 0))
                if a < 0 or b < 0:
                    errors.append(f"{campo}={valore}: conteggio negativo")
                    continue
                relativo = None if a == 0 else (b - a) / a
                deltas.append(DeltaDistribuzione(campo, valore, a, b, relativo))
                if a == b or valore in additions.get(campo, frozenset()):
                    continue
                if max(a, b) < self.supporto_minimo:
                    continue
                if a == 0:
                    errors.append(f"{campo}={valore}: nuovo valore non dichiarato ({b})")
                elif abs((b - a) / a) > self.soglia:
                    errors.append(
                        f"{campo}={valore}: delta {(b - a) / a:+.2%} oltre "
                        f"±{self.soglia:.2%}")
        result = GoldenResult(not errors, tuple(errors), tuple(deltas))
        if not result.passed and self.alert is not None:
            messaggio = "Golden Regression Gate Wave 3A fallito:\n" + "\n".join(errors)
            try:
                self.alert(messaggio)
            except Exception as exc:  # noqa: BLE001
                result = GoldenResult(
                    False, result.errors + (f"alert Telegram fallito: {exc}",), result.deltas)
        return result
