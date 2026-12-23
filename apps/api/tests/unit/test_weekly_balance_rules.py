"""Bilan hebdomadaire : semaines du lundi au vendredi, une semaine appartient au mois de son
lundi, samedis et dimanches à part."""

from datetime import date

from caisse.domain import weekly_balance_rules as rules


def test_semaines_du_mois_de_leur_lundi() -> None:
    # décembre 2026 commence un mardi : la semaine du 30/11 est celle de novembre
    assert rules.mondays_of_month(date(2026, 12, 1)) == [
        date(2026, 12, 7),
        date(2026, 12, 14),
        date(2026, 12, 21),
        date(2026, 12, 28),
    ]
    assert rules.period_of_month(date(2026, 12, 15)) == (date(2026, 12, 7), date(2027, 1, 3))
    # mars 2027 commence un lundi : 5 semaines
    assert len(rules.mondays_of_month(date(2027, 3, 1))) == 5


def test_repartition_semaines_et_week_end() -> None:
    weeks, total, weekend = rules.build(
        date(2026, 12, 1),
        {
            "revenue_xof": {
                date(2026, 12, 7): 400,
                date(2026, 12, 11): 41,  # vendredi : semaine 1
                date(2026, 12, 12): 7,  # samedi : hors semaine
                date(2027, 1, 1): 9,  # vendredi de la semaine du 28/12
                date(2026, 12, 4): 1000,  # semaine de novembre : ignoré
            },
            "purchases_xof": {date(2026, 12, 8): 200},
        },
    )
    assert [w.figures.revenue_xof for w in weeks] == [441, 0, 0, 9]
    assert weeks[0].figures.margin_xof == 241
    assert (weeks[3].date_from, weeks[3].date_to) == (date(2026, 12, 28), date(2027, 1, 1))
    assert total.revenue_xof == 450 and total.margin_xof == 250
    assert weekend.revenue_xof == 7
