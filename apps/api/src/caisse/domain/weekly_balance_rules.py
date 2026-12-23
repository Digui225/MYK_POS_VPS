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
TREND_MONTHS = 6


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


def _week(monday: date) -> Week:
    return Week(
        index=(monday.day - 1) // 7 + 1, date_from=monday, date_to=monday + timedelta(days=4)
    )


def _fill(weeks: list[Week], daily: dict[str, dict[date, int]]) -> Bucket:
    """Range chaque jour dans sa semaine (semaines consécutives) ; renvoie les samedis et
    dimanches, qui ne sont dans aucune semaine."""
    start, end = weeks[0].date_from, weeks[-1].date_from + timedelta(days=6)
    weekend = Bucket()
    for name in FIGURES:
        for day, amount in daily.get(name, {}).items():
            if not start <= day <= end:
                continue
            target = weekend if day.weekday() >= 5 else weeks[(day - start).days // 7].figures
            setattr(target, name, getattr(target, name) + amount)
    return weekend


def build(
    month: date, daily: dict[str, dict[date, int]]
) -> tuple[list[Week], Bucket, Bucket]:
    """`daily[figure][jour]` → (semaines, total des semaines, hors semaine = samedis et
    dimanches de la période)."""
    weeks = [_week(monday) for monday in mondays_of_month(month)]
    weekend = _fill(weeks, daily)
    total = Bucket()
    for week in weeks:
        total.add(week.figures)
    return weeks, total, weekend


def trend_period(month: date, months: int = TREND_MONTHS) -> tuple[date, date]:
    """Les `months` mois qui finissent par `month`, en semaines entières."""
    index = month.year * 12 + month.month - months  # mois de départ, compté depuis l'an 0
    first = date(index // 12, index % 12 + 1, 1)
    return period_of_month(first)[0], period_of_month(month)[1]


def build_trend(
    month: date, today: date, daily: dict[str, dict[date, int]], months: int = TREND_MONTHS
) -> list[Week]:
    """Semaines successives jusqu'à celle d'aujourd'hui, à partir de la première qui a une vente
    ou un achat (avant, l'application n'était pas utilisée : ce ne sont pas de vrais zéros)."""
    start, end = trend_period(month, months)
    weeks = [_week(start + timedelta(days=d)) for d in range(0, (end - start).days, 7)]
    _fill(weeks, daily)
    weeks = [w for w in weeks if w.date_from <= today]
    while weeks and not (weeks[0].figures.revenue_xof or weeks[0].figures.purchases_xof):
        weeks.pop(0)
    return weeks
