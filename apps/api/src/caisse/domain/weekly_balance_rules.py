"""Bilan hebdomadaire vente / achat (Gestion financière, 2026-12-23).

Demande du patron (réunion du 23/12) : chaque vendredi, un bilan de la semaine avec le chiffre
d'affaires, les achats, la marge (CA - achats), les versements et les décaissements, puis les
semaines du mois et leur total.

Règles retenues avec Abdell :
- une semaine va du lundi au vendredi ; le samedi et le dimanche ne sont dans aucune semaine
  (ils sont rendus à part, « hors semaine », pour que rien ne disparaisse) ;
- une semaine appartient au mois de son lundi : le mois va du premier lundi au dimanche qui
  suit son dernier lundi ;
- achats = bons d'achat marché réceptionnés (montant réellement payé), au jour de réception ;
- versements = versements bancaires saisis ;
- décaissements = argent remis sur les bons marché validés (budget + enveloppe condiments).
"""

from dataclasses import dataclass, field
from datetime import date, timedelta

FIGURES = ("revenue_xof", "purchases_xof", "bank_deposits_xof", "disbursements_xof")


@dataclass
class Bucket:
    revenue_xof: int = 0
    purchases_xof: int = 0
    bank_deposits_xof: int = 0
    disbursements_xof: int = 0

    @property
    def margin_xof(self) -> int:
        return self.revenue_xof - self.purchases_xof

    def add(self, other: "Bucket") -> None:
        for name in FIGURES:
            setattr(self, name, getattr(self, name) + getattr(other, name))


@dataclass
class Week:
    index: int
    date_from: date  # lundi
    date_to: date  # vendredi
    figures: Bucket = field(default_factory=Bucket)


def month_start(day: date) -> date:
    return day.replace(day=1)


def mondays_of_month(month: date) -> list[date]:
    first = month_start(month)
    monday = first + timedelta(days=(7 - first.weekday()) % 7)
    out: list[date] = []
    while monday.month == first.month:
        out.append(monday)
        monday += timedelta(days=7)
    return out


def period_of_month(month: date) -> tuple[date, date]:
    """Du premier lundi au dimanche qui suit le dernier lundi du mois."""
    mondays = mondays_of_month(month)
    return mondays[0], mondays[-1] + timedelta(days=6)


def build(
    month: date, daily: dict[str, dict[date, int]]
) -> tuple[list[Week], Bucket, Bucket]:
    """`daily[figure][jour]` → (semaines, total des semaines, hors semaine = samedis et
    dimanches de la période)."""
    weeks = [
        Week(index=i + 1, date_from=m, date_to=m + timedelta(days=4))
        for i, m in enumerate(mondays_of_month(month))
    ]
    start, end = period_of_month(month)
    total = Bucket()
    weekend = Bucket()
    for name in FIGURES:
        for day, amount in daily.get(name, {}).items():
            if not start <= day <= end:
                continue
            if day.weekday() >= 5:
                setattr(weekend, name, getattr(weekend, name) + amount)
                continue
            week = weeks[(day - start).days // 7]
            setattr(week.figures, name, getattr(week.figures, name) + amount)
    for week in weeks:
        total.add(week.figures)
    return weeks, total, weekend
