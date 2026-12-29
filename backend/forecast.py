import calendar
import datetime as dt
from decimal import Decimal, ROUND_HALF_UP
from typing import Literal, Optional

from pydantic import BaseModel

from backend.models import Budget, Transaction

TWO_PLACES = Decimal("0.01")


class BudgetForecastItem(BaseModel):
    """Risultato della previsione mensile su un singolo Budget (FR10)."""
    budget_id: str
    category: str
    month: int
    year: int
    monthly_limit: Decimal
    spent_so_far: Decimal
    ordinary_spent: Decimal
    outlier_amount: Decimal
    outlier_count: int
    projected_total: Decimal
    utilization_pct: float
    projected_pct: float
    alert_level: Literal["OK", "WARNING", "EXCEEDED"]
    message: str


class ForecastEngine:
    """
    Motore di previsione spesa mensile e alert budget (FR10).
    Isola statisticamente eventuali spese straordinarie (outlier) per evitare che
    distorcano il ritmo di spesa giornaliero proiettato a fine mese.
    """

    @staticmethod
    def _percentile(sorted_vals: list[Decimal], p: float) -> Decimal:
        """Calcola il percentile lineare esatto su una lista già ordinata di Decimal."""
        if not sorted_vals:
            return Decimal("0.00")
        if len(sorted_vals) == 1:
            return sorted_vals[0]
        k = (len(sorted_vals) - 1) * p
        low = int(k)
        high = min(low + 1, len(sorted_vals) - 1)
        frac = Decimal(str(k - low))
        return sorted_vals[low] + (sorted_vals[high] - sorted_vals[low]) * frac

    def split_ordinary_and_outliers(
        self, amounts: list[Decimal]
    ) -> tuple[list[Decimal], list[Decimal]]:
        """
        Separa le spese ordinarie dagli outlier:
        - con >= 4 spese usa la soglia IQR (Q3 + 1.5 * IQR), ripiegando su 2.5 * mediana
          se IQR == 0 (es. spese quasi tutte identiche + 1 picco straordinario);
        - con 3 spese usa la soglia robusta 2.5 * mediana;
        - con < 3 spese non esclude nulla per mancanza di base statistica.
        """
        if len(amounts) < 3:
            return list(amounts), []

        sorted_vals = sorted(amounts)
        median = self._percentile(sorted_vals, 0.5)

        if len(sorted_vals) >= 4:
            q1 = self._percentile(sorted_vals, 0.25)
            q3 = self._percentile(sorted_vals, 0.75)
            iqr = q3 - q1
            if iqr > Decimal("0"):
                threshold = q3 + Decimal("1.5") * iqr
            else:
                threshold = median * Decimal("2.5")
        else:
            threshold = median * Decimal("2.5")

        if threshold <= Decimal("0"):
            return list(amounts), []

        ordinary = [a for a in amounts if a <= threshold]
        outliers = [a for a in amounts if a > threshold]
        return ordinary, outliers

    def evaluate_budgets(
        self,
        budgets: list[Budget],
        transactions: list[Transaction],
        month: int,
        year: int,
        reference_date: Optional[dt.date] = None,
    ) -> list[BudgetForecastItem]:
        """Valuta tutti i budget del mese richiesto e genera eventuali alert."""
        ref = reference_date or dt.date.today()
        days_in_month = calendar.monthrange(year, month)[1]

        # Calcola quanti giorni del mese sono già trascorsi
        if (year, month) < (ref.year, ref.month):
            days_elapsed = days_in_month
        elif (year, month) == (ref.year, ref.month):
            days_elapsed = max(1, min(ref.day, days_in_month))
        else:
            days_elapsed = 1

        results: list[BudgetForecastItem] = []

        for budget in budgets:
            cat_txs = [
                tx for tx in transactions
                if tx.category.strip().lower() == budget.category.strip().lower()
                and tx.date.month == month
                and tx.date.year == year
            ]
            amounts = [tx.total_amount for tx in cat_txs]
            ordinary, outliers = self.split_ordinary_and_outliers(amounts)

            spent_so_far = sum(amounts, Decimal("0.00")).quantize(TWO_PLACES)
            ordinary_spent = sum(ordinary, Decimal("0.00")).quantize(TWO_PLACES)
            outlier_amount = sum(outliers, Decimal("0.00")).quantize(TWO_PLACES)

            # Proietta solo il ritmo ordinario sui giorni del mese e somma 1 sola volta l'eventuale outlier
            daily_rate = ordinary_spent / Decimal(days_elapsed)
            projected_total = (daily_rate * Decimal(days_in_month) + outlier_amount).quantize(
                TWO_PLACES, rounding=ROUND_HALF_UP
            )

            limit = budget.monthly_limit.quantize(TWO_PLACES)
            util_pct = float((spent_so_far / limit) * Decimal("100"))
            proj_pct = float((projected_total / limit) * Decimal("100"))

            if spent_so_far > limit:
                alert_level: Literal["OK", "WARNING", "EXCEEDED"] = "EXCEEDED"
                message = (
                    f"Budget {budget.category} superato: spesi {spent_so_far} € "
                    f"su {limit} € ({util_pct:.0f}%)."
                )
            elif projected_total > limit or util_pct >= 80.0:
                alert_level = "WARNING"
                outlier_label = (
                    "1 spesa straordinaria"
                    if len(outliers) == 1
                    else f"{len(outliers)} spese straordinarie"
                )
                outlier_note = (
                    f" (isolata {outlier_label} per {outlier_amount} € dal ritmo giornaliero)"
                    if outliers
                    else ""
                )

                message = (
                    f"Attenzione su {budget.category}: proiezione fine mese {projected_total} € "
                    f"contro un limite di {limit} €{outlier_note}."
                )
            else:
                alert_level = "OK"
                message = (
                    f"{budget.category} in linea: spesi {spent_so_far} € / {limit} € "
                    f"(stima fine mese {projected_total} €)."
                )

            results.append(
                BudgetForecastItem(
                    budget_id=budget.id,
                    category=budget.category,
                    month=month,
                    year=year,
                    monthly_limit=limit,
                    spent_so_far=spent_so_far,
                    ordinary_spent=ordinary_spent,
                    outlier_amount=outlier_amount,
                    outlier_count=len(outliers),
                    projected_total=projected_total,
                    utilization_pct=round(util_pct, 1),
                    projected_pct=round(proj_pct, 1),
                    alert_level=alert_level,
                    message=message,
                )
            )

        return results
