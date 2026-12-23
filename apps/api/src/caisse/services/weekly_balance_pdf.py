"""Bilan hebdomadaire vente / achat en PDF A4 (Gestion financière) : le tableau du patron,
semaines du lundi au vendredi du mois, total, samedis et dimanches à part, et la semaine
du bilan mise en avant. Même style que le rapport de ventes du jour."""

from datetime import date, datetime

from caisse.schemas.reports import WeeklyBalanceFigures, WeeklyBalanceOut, WeeklyBalanceWeek
from caisse.services.daily_report_pdf import (
    INK,
    LINE,
    LOGO_PATH,
    MONTHS,
    MUTED,
    SHADE,
    TZ,
    _ReportPdf,
    format_xof,
)

AMBER_FILL = (254, 243, 199)
RED = (185, 28, 28)
COLUMNS = ["Semaine", "Achats", "Chiffre d'affaires", "Marge", "Versements", "Décaissements"]
WIDTHS = [46.0, 28.0, 30.0, 28.0, 27.0, 27.0]
ROW_H = 7.0


def month_label(month: str) -> str:
    year, mon = (int(x) for x in month.split("-"))
    return f"{MONTHS[mon - 1]} {year}"


def week_label(week: WeeklyBalanceWeek) -> str:
    return f"Semaine {week.index} ({week.date_from:%d/%m} – {week.date_to:%d/%m})"


def figures_row(label: str, f: WeeklyBalanceFigures) -> list[str]:
    return [
        label,
        format_xof(f.purchases_xof),
        format_xof(f.revenue_xof),
        format_xof(f.margin_xof),
        format_xof(f.bank_deposits_xof),
        format_xof(f.disbursements_xof),
    ]


class _BalancePdf(_ReportPdf):
    def __init__(self, balance: WeeklyBalanceOut, edited: str) -> None:
        super().__init__(balance.date_from, ("BILAN HEBDO", INK), edited)
        self.balance = balance

    def header(self) -> None:
        top = 12
        if LOGO_PATH.exists():
            self.image(str(LOGO_PATH), x=12, y=top, h=14)
        self.set_xy(32, top)
        self.set_text_color(*INK)
        self.set_font("Helvetica", "B", 13)
        self.cell(150, 6, "BILAN VENTE / ACHAT")
        self.set_xy(32, top + 6)
        self.set_font("Helvetica", "B", 7.5)
        self.set_text_color(63, 63, 70)
        self.cell(150, 4, "MYK RESTAURANT • ABIDJAN — GESTION FINANCIÈRE")
        self.set_xy(32, top + 10)
        self.set_font("Helvetica", "B", 9)
        self.set_text_color(*INK)
        self.cell(150, 4, month_label(self.balance.month).capitalize())
        self.set_draw_color(*INK)
        self.set_line_width(0.6)
        self.line(12, top + 17, 198, top + 17)
        self.set_line_width(0.2)
        self.set_y(top + 22)

    def footer(self) -> None:
        self.set_draw_color(*LINE)
        self.line(12, 284, 198, 284)
        self.set_xy(12, 285)
        self.set_font("Helvetica", "", 6.5)
        self.set_text_color(*MUTED)
        self.cell(150, 4, f"Édité le {self.edited} — Document de gestion interne")
        self.set_font("Helvetica", "B", 6.5)
        self.cell(36, 4, f"Page {self.page_no()} / {{nb}}", align="R")

    def row(self, values: list[str], *, bold: bool = False, fill: tuple[int, int, int] | None = None,
            muted: bool = False, margin: int | None = None) -> None:
        y = self.get_y()
        if fill:
            self.set_fill_color(*fill)
            self.rect(12, y, sum(WIDTHS), ROW_H, style="F")
        self.set_x(12)
        for i, (w, value) in enumerate(zip(WIDTHS, values, strict=True)):
            self.set_font("Helvetica", "B" if bold or i == 3 else "", 8)
            color = MUTED if muted else INK
            if i == 3 and margin is not None and margin < 0:
                color = RED
            self.set_text_color(*color)
            self.cell(w, ROW_H, value, align="L" if i == 0 else "R")
        self.set_draw_color(*LINE)
        self.line(12, y + ROW_H, 198, y + ROW_H)
        self.set_xy(12, y + ROW_H)


def build_weekly_balance_pdf(
    balance: WeeklyBalanceOut, *, focus: date | None = None, edited_at: datetime | None = None
) -> bytes:
    """Le tableau du mois ; `focus` (un jour de la semaine du bilan) met sa ligne en avant."""
    edited = (edited_at or datetime.now(TZ)).astimezone(TZ)
    pdf = _BalancePdf(balance, f"{edited:%d/%m/%Y à %H:%M}")
    pdf.add_page()

    focus_week = next(
        (w for w in balance.weeks if focus is not None and w.date_from <= focus <= w.date_to),
        None,
    )
    if focus_week is not None:
        pdf.section_title(f"Bilan de la semaine du {focus_week.date_from:%d/%m} au "
                          f"{focus_week.date_to:%d/%m/%Y}")
        y = pdf.get_y() + 1
        w = (186 - 4 * 2) / 5
        cards = [
            ("Chiffre d'affaires", focus_week.revenue_xof),
            ("Achats", focus_week.purchases_xof),
            ("Marge", focus_week.margin_xof),
            ("Versements", focus_week.bank_deposits_xof),
            ("Décaissements", focus_week.disbursements_xof),
        ]
        for i, (label, amount) in enumerate(cards):
            pdf.kpi(12 + i * (w + 2), y, w, label, format_xof(amount), "Du lundi au vendredi")
        pdf.set_y(y + 21)

    pdf.section_title("Semaines du mois")
    pdf.set_x(12)
    pdf.set_font("Helvetica", "B", 6.5)
    pdf.set_text_color(*MUTED)
    for w, h in zip(WIDTHS, COLUMNS, strict=True):
        pdf.cell(w, 5, h.upper(), align="L" if h == "Semaine" else "R")
    y = pdf.get_y() + 5
    pdf.set_draw_color(*INK)
    pdf.line(12, y, 198, y)
    pdf.set_xy(12, y)
    for week in balance.weeks:
        pdf.row(
            figures_row(week_label(week), week),
            fill=AMBER_FILL if week is focus_week else None,
            margin=week.margin_xof,
        )
    y = pdf.get_y()
    pdf.set_draw_color(*INK)
    pdf.set_line_width(0.6)
    pdf.line(12, y, 198, y)
    pdf.set_line_width(0.2)
    pdf.row(figures_row("TOTAL", balance.total), bold=True, fill=SHADE,
            margin=balance.total.margin_xof)
    if any(getattr(balance.weekend, f) for f in ("revenue_xof", "purchases_xof",
                                                  "bank_deposits_xof", "disbursements_xof")):
        pdf.row(figures_row("Samedis et dimanches", balance.weekend), muted=True)

    pdf.set_xy(12, pdf.get_y() + 4)
    pdf.set_font("Helvetica", "", 6.5)
    pdf.set_text_color(*MUTED)
    notes = [
        "Semaine = du lundi au vendredi ; une semaine appartient au mois de son lundi. "
        "Les samedis et dimanches ne sont comptés dans aucune semaine.",
        "Achats = bons d'achat marché réceptionnés (montant payé, kit condiments compris). "
        "Marge = chiffre d'affaires - achats.",
        "Versements = versements bancaires saisis. "
        "Décaissements = argent remis sur les bons marché validés (budget + enveloppe condiments).",
    ]
    for note in notes:
        pdf.set_x(12)
        pdf.multi_cell(186, 3.6, note)
    return bytes(pdf.output())
