from decimal import Decimal

from caisse.domain.fne import FneLine, aggregate_lines


def test_identical_articles_are_merged_and_keep_their_vat() -> None:
    poulet = FneLine("Poulet", 2, 7000, Decimal("18.00"), "P1", "U")
    jus = FneLine("Jus", 1, 1500, Decimal("9"), None, "U")
    merged = aggregate_lines([poulet, jus, FneLine("Poulet", 1, 7000, Decimal("18"), "P1", "U")])
    assert merged == [FneLine("Poulet", 3, 7000, Decimal("18.00"), "P1", "U"), jus]


def test_another_price_or_rate_stays_on_its_own_line() -> None:
    lines = [
        FneLine("Poulet", 1, 7000, Decimal("18"), None, None),
        FneLine("Poulet", 1, 6000, Decimal("18"), None, None),
        FneLine("Poulet", 1, 7000, Decimal("0"), None, None),
    ]
    assert aggregate_lines(lines) == lines
