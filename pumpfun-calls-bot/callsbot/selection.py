"""
Qui est un « bon caller » : la règle de sélection, sans rien d'autre.

Un caller du classement est retenu si, sur la période choisie, il a publié assez de calls
et qu'une part suffisante d'entre eux est montée à x2. Il est retiré dès que ce n'est plus vrai.
"""

from __future__ import annotations

from dataclasses import dataclass

from .config import Selection
from .pumpfun import CallerStats


@dataclass(frozen=True)
class Verdict:
    good: bool
    reason: str


def judge(stats: CallerStats | None, rule: Selection) -> Verdict:
    period = rule.window_label
    if stats is None:
        return Verdict(False, "statistiques indisponibles sur pump.fun")
    if stats.calls < rule.min_calls:
        plural = "s" if stats.calls > 1 else ""
        return Verdict(False, f"{stats.calls} call{plural} sur {period} (minimum {rule.min_calls})")
    # Jugé sur le pourcentage arrondi, celui qui est affiché : 49,6 % compte pour 50 %
    pct = round(stats.x2_pct)
    summary = f"x2 sur {pct} % de ses {stats.calls} calls sur {period}"
    if pct < rule.min_x2_pct:
        return Verdict(False, f"{summary} (minimum {rule.min_x2_pct:.0f} %)")
    return Verdict(True, summary)
