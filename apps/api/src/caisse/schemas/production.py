from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from caisse.schemas.common import BaseSchema

# D9 : DRAFT (prévu) → VALIDATED (argent remis, stock inchangé) → COMPLETED (réceptionné)
# D10 : DRAFT → CANCELLED (annulé avant validation, motif obligatoire, jamais supprimé)
MarketPurchaseStatus = Literal["DRAFT", "VALIDATED", "COMPLETED", "CANCELLED"]
# D6 : état d'une sortie cuisine (contrôle sans effet sur le stock)
PreparationStatus = Literal["ESTIMATED", "VALIDATED", "ADJUSTED"]


class MarketPurchaseItemCreate(BaseModel):
    article_id: str | None = Field(None, description="ID de l'article de stock (si existant)")
    custom_article_name: str | None = Field(None, description="Nom si nouvel article créé à la volée par l'économe")
    unit: str | None = Field(None, description="Unité de mesure (kg, litre, pièce...)")
    category: str | None = Field(None, description="Famille/catégorie (PROTEINE, EPICERIE, etc.)")
    quantity: float = Field(..., gt=0, description="Quantité demandée au marché")
    unit_price_xof: int = Field(..., ge=0, description="Prix d'achat unitaire estimé/négocié")

    @field_validator("unit_price_xof", mode="before")
    @classmethod
    def round_unit_price(cls, v: object) -> object:
        if v is not None:
            try:
                return round(float(v))  # type: ignore[arg-type]
            except (ValueError, TypeError):
                pass
        return v


class MarketPurchaseItemOut(BaseSchema):
    id: str
    article_id: str
    article_name: str
    unit: str = Field(description="Unité de stock de l'article (celle de `received_quantity`)")
    purchase_unit: str | None = Field(
        None,
        description=(
            "Unité d'achat de la ligne (D27), celle de `quantity` et `unit_price_xof` "
            "(ex. kg pour le Sosso compté à la pièce) ; null : unité de stock"
        ),
    )
    quantity: float
    unit_price_xof: int
    total_price_xof: int
    received_quantity: float | None = Field(
        None,
        description="Quantité réellement reçue, en unité de stock ; null tant que la ligne attend",
    )
    received_purchase_quantity: float | None = Field(
        None,
        description="Ligne en unité d'achat (D27) : quantité d'achat réellement reçue (ex. kg)",
    )
    stock_date: date | None = Field(None, description="Jour d'entrée en stock de la ligne")
    received_at: datetime | None = Field(None, description="Réception de la ligne")
    received_by_user_name: str | None = None


class MarketPurchaseListCreate(BaseModel):
    business_date: date = Field(..., description="Date des achats")
    notes: str | None = Field(None, max_length=255)
    include_condiments_envelope: bool = Field(
        False, description="Inclure la dotation hebdomadaire de condiments"
    )
    condiments_amount_xof: int | None = Field(
        None,
        ge=0,
        le=10_000_000,
        description="Montant de l'enveloppe condiments (Responsable / Admin, bon en brouillon ; "
        "vide : montant par défaut)",
    )
    items: list[MarketPurchaseItemCreate] = Field(..., min_length=1)


class MarketPurchaseListUpdate(BaseModel):
    notes: str | None = Field(None, max_length=255)
    include_condiments_envelope: bool | None = Field(
        None, description="Inclure la dotation hebdomadaire de condiments"
    )
    condiments_amount_xof: int | None = Field(
        None,
        ge=0,
        le=10_000_000,
        description="Montant de l'enveloppe condiments (Responsable / Admin, bon en brouillon ; "
        "vide : montant par défaut)",
    )
    items: list[MarketPurchaseItemCreate] | None = Field(
        None, description="Liste mise à jour des articles"
    )


class MarketPurchaseListOut(BaseSchema):
    id: str
    business_date: date
    status: str
    created_by_user_id: str
    created_by_user_name: str
    validated_by_user_id: str | None
    validated_by_user_name: str | None
    total_budget_xof: int
    notes: str | None
    include_condiments_envelope: bool = False
    condiments_amount_xof: int | None = Field(
        None, description="Montant de l'enveloppe condiments (masqué pour l'économe)"
    )
    items: list[MarketPurchaseItemOut]
    created_at: datetime
    received_at: datetime | None = None
    stock_date: date | None = Field(
        None, description="Date d'entrée en stock des achats reçus (jour de la réception)"
    )
    received_by_user_name: str | None = None
    cancelled_at: datetime | None = None
    cancelled_by_user_name: str | None = None
    cancel_reason: str | None = None


class MarketPurchaseCancel(BaseModel):
    """Annulation d'un bon pas encore validé (D10)."""

    reason: str = Field(
        ..., min_length=3, max_length=200, description="Motif de l'annulation (obligatoire)"
    )


class MarketPurchaseReceiveLine(BaseModel):
    item_id: str = Field(..., description="Ligne du bon")
    received_quantity: float = Field(
        ...,
        ge=0,
        description="Quantité réellement reçue, en unité de stock (0 : article non trouvé)",
    )
    received_purchase_quantity: float | None = Field(
        None,
        ge=0,
        description=(
            "Ligne en unité d'achat (D27) : quantité d'achat réellement reçue (ex. kg), qui "
            "fait le coût de chaque pièce ; absente : la quantité commandée (ou celle déjà "
            "enregistrée pour une correction). Ignorée pour les autres lignes"
        ),
    )


class MarketPurchaseReceive(BaseModel):
    """Réception ligne par ligne d'un bon validé (D25), correction de lignes déjà reçues, et
    clôture du bon. Les quantités sont des valeurs cibles : renvoyer la même demande ne change
    rien."""

    lines: list[MarketPurchaseReceiveLine] = Field(
        default_factory=list,
        description=(
            "Lignes à réceptionner ou à corriger ; une ligne absente ne change pas "
            "(elle reste en attente si elle n'a pas été reçue)"
        ),
    )
    reason: str | None = Field(
        None,
        max_length=200,
        description="Motif, obligatoire pour corriger une ligne déjà reçue",
    )
    close: bool = Field(
        False,
        description="Clôturer le bon : les lignes encore en attente passent à 0 (non trouvées)",
    )


class OpeningStockCorrection(BaseModel):
    """Correction du stock de départ d'un article à une date (valeur cible)."""

    article_id: str
    business_date: date = Field(..., description="Journée dont le stock de départ est corrigé")
    quantity: float = Field(..., ge=0, description="Stock de départ réel")
    reason: str = Field(..., min_length=3, max_length=200)


class OpeningStockCorrectionOut(BaseSchema):
    article_id: str
    article_name: str
    unit: str
    business_date: date
    previous_quantity: float
    quantity: float
    delta_quantity: float
    current_stock_quantity: float


class MarketBudgetStatusOut(BaseSchema):
    ratio: float
    percentage: int
    is_exceeded: bool
    level_text: str
    color_class: str
    total_budget_xof: int | None = None
    econome_limit_xof: int | None = None
    total_limit_xof: int | None = None
    other_envelope_xof: int | None = None
    real_disbursement_xof: int | None = None
    remaining_budget_xof: int | None = None
    remaining_econome_xof: int | None = None


class DailyPreparationCreate(BaseModel):
    business_date: date = Field(..., description="Date du jour de préparation")
    article_id: str = Field(..., description="ID de l'article protéine")
    prepared_quantity: float = Field(..., ge=0, description="Quantité sortie en cuisine (0 pour annuler/effacer)")
    yield_portions_per_unit: float = Field(
        ..., gt=0, description="Rendement en plats par unité de matière (ex: 4 plats/poulet)"
    )
    notes: str | None = Field(None, max_length=255)


class DailyPreparationOut(BaseSchema):
    id: str
    business_date: date
    article_id: str
    article_name: str
    unit: str
    prepared_quantity: float
    yield_portions_per_unit: float
    theoretical_dishes: int
    user_id: str
    user_name: str
    notes: str | None
    created_at: datetime
    status: PreparationStatus = "VALIDATED"
    estimated_quantity: float | None = Field(
        None, description="Dernière estimation calculée d'après les ventes de la journée"
    )


class DailyPreparationValidateDay(BaseModel):
    business_date: date = Field(..., description="Journée dont on valide les estimations")


class DailyPreparationValidateDayOut(BaseSchema):
    business_date: date
    validated_count: int
    preparations: list[DailyPreparationOut]


# Schémas pour la Matrice Hebdomadaire (Tableau Blanc du Patron)


class WeeklyDayData(BaseSchema):
    business_date: date
    day_name: str  # Lundi, Mardi, Mercredi...
    remaining_quantity: float = 0.0
    prepared_quantity: float
    suggested_quantity: float = 0.0
    yield_portions_per_unit: float
    theoretical_dishes: int
    sold_dishes: int
    normal_dishes_sold: int = 0
    foufou_dishes_sold: int = 0
    foutou_dishes_sold: int = 0
    foufou_price_xof: int = 0
    variance_dishes: int
    dish_price_xof: int
    expected_revenue_xof: int = 0
    actual_revenue_xof: int = 0
    revenue_variance_xof: int = 0
    financial_impact_xof: int
    notes: str | None = None
    # --- Grand livre du jour (D6) : identique au stock ---
    # remaining_quantity = disponible du jour (ouverture + achats du jour)
    opening_quantity: float = 0.0
    purchased_quantity: float = 0.0
    stock_sold_quantity: float = 0.0  # sorti du stock par les ventes, retours déduits
    loss_quantity: float = 0.0
    inventory_variance_quantity: float = 0.0  # écart d'inventaire signé
    correction_quantity: float = 0.0  # ajustements et rattrapages (migrations 024/025)
    closing_quantity: float = 0.0  # restant en fin de journée = stock à cette date
    # --- Contrôle de la sortie cuisine ---
    preparation_status: PreparationStatus | None = None
    estimated_quantity: float | None = None
    # sorti cuisine − besoin des plats encaissés (0 si aucune sortie saisie ce jour)
    preparation_gap_quantity: float = 0.0
    non_destocked_dishes: int = 0  # plats encaissés sans sortie de stock de cette protéine


class WeeklyProductRow(BaseSchema):
    article_id: str
    article_name: str
    unit: str
    opening_stock_qty: float = 0.0
    weekly_purchased_qty: float
    total_available_qty: float = 0.0
    purchase_unit_price_xof: int = 0
    weekly_purchased_cost_xof: int
    total_available_cost_xof: int = 0
    default_yield_portions: float
    weekly_potential_dishes: int
    dish_selling_price_xof: int = 0
    weekly_expected_revenue_xof: int = 0
    expected_margin_pct: float = 0.0
    days: list[WeeklyDayData]
    total_prepared_qty: float
    total_theoretical_dishes: int
    total_sold_dishes: int
    total_variance_dishes: int
    total_financial_impact_xof: int
    actual_revenue_xof: int = 0
    actual_gross_margin_xof: int = 0  # vente réelle − coût matière consommée (CMP)
    actual_gross_margin_pct: float = 0.0
    quantity_variance: float = 0.0  # somme des écarts des jours avec sortie saisie
    dishes_variance: int = 0  # plats vendus − plats possibles (> 0 : vendu plus que le stock)
    # --- Grand livre de la période (D6) ---
    total_stock_sold_qty: float = 0.0
    total_loss_qty: float = 0.0
    total_inventory_variance_qty: float = 0.0
    total_correction_qty: float = 0.0
    closing_stock_qty: float = 0.0  # restant de fin de période = stock à cette date
    current_stock_qty: float = 0.0  # stock actuel de l'article
    total_non_destocked_dishes: int = 0


class WeeklyMatrixReportOut(BaseSchema):
    date_from: date
    date_to: date
    daily_revenues: dict[str, int]  # ex: {"2026-10-19": 248500}
    total_weekly_revenue_xof: int
    total_weekly_purchases_xof: int
    total_variance_impact_xof: int
    gross_margin_estimate_xof: int
    rows: list[WeeklyProductRow]


# Comparatif & Écarts des 9 Protéines Marché vs Ventes Hebdomadaires


class ProteinComparisonRow(BaseSchema):
    article_id: str
    article_name: str
    unit: str
    requested_quantity: float
    unit_price_xof: int
    line_total_xof: int
    current_stock_quantity: float
    weekly_purchased_quantity: float
    weekly_prepared_quantity: float
    weekly_sold_dishes: int
    estimated_remaining_quantity: float
    recommended_quantity: float
    recommended_total_xof: int
    potential_savings_xof: int
    status_alert: str  # EXHAUSTED, PARTIAL, SURPLUS


class MarketProteinAnalysisOut(BaseSchema):
    purchase_id: str
    business_date: date
    week_start: date
    week_end: date
    proteins: list[ProteinComparisonRow]
    total_requested_proteins_cost_xof: int
    total_recommended_proteins_cost_xof: int
    total_potential_savings_xof: int



# Matrice hebdomadaire des boissons (eau, jus, sucreries, canettes) : vendues à l'unité


class DrinkDayData(BaseSchema):
    business_date: date
    day_name: str
    opening_quantity: float = Field(description="Restant de la veille")
    purchased_quantity: float = Field(description="Achats du jour")
    sold_units: int = Field(description="Unités vendues à la caisse (commandes soldées)")
    stock_sold_quantity: float = Field(description="Sorties du stock par les ventes")
    loss_quantity: float = Field(description="Pertes (casse, périmé…)")
    inventory_variance_quantity: float = Field(description="Écart d'inventaire signé")
    correction_quantity: float = Field(description="Corrections signées")
    closing_quantity: float = Field(description="Restant en fin de journée")
    revenue_xof: int = Field(description="CA des boissons vendues ce jour")


class DrinkRow(BaseSchema):
    article_id: str
    article_name: str
    unit: str
    selling_price_xof: int = Field(description="Prix de vente à la carte")
    avg_cost_xof: int = Field(description="Coût moyen d'achat (CMP)")
    opening_stock_qty: float
    weekly_purchased_qty: float
    weekly_purchased_cost_xof: int
    total_sold_units: int
    total_stock_sold_qty: float
    total_loss_qty: float
    total_inventory_variance_qty: float
    total_correction_qty: float
    closing_stock_qty: float
    current_stock_qty: float
    revenue_xof: int
    consumed_cost_xof: int
    gross_margin_xof: int
    days: list[DrinkDayData]


class WeeklyDrinksMatrixOut(BaseSchema):
    date_from: date
    date_to: date
    total_sold_units: int
    total_revenue_xof: int
    total_purchases_xof: int
    total_consumed_cost_xof: int
    total_gross_margin_xof: int
    rows: list[DrinkRow]
