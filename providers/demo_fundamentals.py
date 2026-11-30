"""Demo fundamentals provider: generates deterministic synthetic financial data.

Every value is clearly synthetic:
- Company names already carry "(DEMO DATA)" from the instrument master.
- All financial statements are flagged ``is_demo=True``.
- Numbers are plausible but NOT real — do not use for any investment decision.

Seeding: same symbol always produces the same numbers (deterministic RNG).
"""

from __future__ import annotations

import hashlib
from datetime import date
from decimal import Decimal
from typing import Any

import numpy as np


def _seed(symbol: str) -> int:
    return int(hashlib.sha256(symbol.encode()).hexdigest()[:8], 16)


def _d(v: float, dp: int = 2) -> Decimal:
    return Decimal(str(round(v, dp)))


def _sector_template(sector: str | None) -> str:
    s = (sector or "").lower()
    if "bank" in s or "private bank" in s or "public bank" in s:
        return "bank"
    if "insurance" in s or "insur" in s:
        return "insurer"
    if "nbfc" in s or "finance" in s:
        return "nbfc"
    return "generic"


def generate_annual_statements(
    symbol: str,
    sector: str | None,
    years: int = 10,
    base_date: date | None = None,
) -> list[dict[str, Any]]:
    """Return a list of annual statement dicts (newest first), each ready to be stored
    in ``FinancialStatement.data``."""
    rng = np.random.default_rng(_seed(symbol))
    tmpl = _sector_template(sector)
    end_year = (base_date or date(2024, 3, 31)).year
    # Base financials (INR crore)
    base_rev = 500 + (_seed(symbol) % 50000) / 10.0
    rev_growth = 0.10 + rng.normal(0, 0.04)
    results = []
    rev = base_rev
    for i in range(years):
        yr = end_year - (years - 1 - i)
        period_end = date(yr, 3, 31)
        rev = rev * (1 + rev_growth + rng.normal(0, 0.02))
        ebitda_m = 0.18 + rng.normal(0, 0.02)
        ebitda = rev * ebitda_m
        dep = rev * 0.04
        ebit = ebitda - dep
        interest = rev * (0.02 + rng.normal(0, 0.005))
        pbt = ebit - interest
        tax = pbt * 0.25
        pat = pbt - tax
        equity = rev * (0.6 + rng.normal(0, 0.05))
        total_debt = rev * (0.3 + rng.normal(0, 0.05))
        total_assets = equity + total_debt + rev * 0.1
        cfo = pat * (0.9 + rng.normal(0, 0.1))
        capex = rev * (0.05 + rng.normal(0, 0.01))
        fcf = cfo - capex
        inventory = rev * 0.08
        receivables = rev * 0.12
        payables = rev * 0.10
        cash = rev * 0.05
        current_assets = inventory + receivables + cash
        current_liabilities = payables + rev * 0.08
        working_capital = current_assets - current_liabilities
        retained = equity * 0.4
        gross_profit = rev * (ebitda_m + 0.05)
        cogs = rev - gross_profit
        eps = pat / max(rev / 100, 1)  # synthetic EPS
        divs = pat * 0.3
        row: dict[str, Any] = dict(
            revenue=_d(rev), gross_profit=_d(gross_profit), cogs=_d(cogs),
            ebitda=_d(ebitda), depreciation=_d(dep), ebit=_d(ebit),
            interest_expense=_d(interest), pbt=_d(pbt), tax=_d(tax), pat=_d(pat),
            eps=_d(eps, 2), equity=_d(equity), total_assets=_d(total_assets),
            total_debt=_d(total_debt), net_debt=_d(total_debt - cash),
            short_term_debt=_d(total_debt * 0.3), long_term_debt=_d(total_debt * 0.7),
            cash_equivalents=_d(cash), inventory=_d(inventory), receivables=_d(receivables),
            payables=_d(payables), current_assets=_d(current_assets),
            current_liabilities=_d(current_liabilities), working_capital=_d(working_capital),
            retained_earnings=_d(retained), capital_employed=_d(equity + total_debt),
            cfo=_d(cfo), capex=_d(capex), free_cash_flow=_d(fcf),
            cfi=_d(-capex), cff=_d(-divs), dividends_paid=_d(divs),
            shares_outstanding=_d(rev / 100 * 10),
        )
        if tmpl in ("bank", "nbfc"):
            row.update(
                nim=_d(3.0 + rng.normal(0, 0.3), 2),
                gnpa_pct=_d(2.5 + rng.normal(0, 0.5), 2),
                nnpa_pct=_d(0.8 + rng.normal(0, 0.2), 2),
                provision_coverage=_d(70 + rng.normal(0, 5), 1),
                car=_d(15 + rng.normal(0, 1), 1),
                credit_cost=_d(1.2 + rng.normal(0, 0.2), 2),
                loan_growth_pct=_d(12 + rng.normal(0, 3), 1),
                deposit_growth_pct=_d(10 + rng.normal(0, 3), 1),
                casa_pct=_d(40 + rng.normal(0, 5), 1),
                advances=_d(rev * 8), deposits=_d(rev * 10),
                net_interest_income=_d(rev * 0.03),
                operating_expenses=_d(rev * 0.015),
            )
        if tmpl == "insurer":
            row.update(
                solvency_ratio=_d(2.0 + rng.normal(0, 0.2), 2),
                gross_premium=_d(rev * 0.9), net_premium=_d(rev * 0.8),
                claims_paid=_d(rev * 0.55), combined_ratio=_d(98 + rng.normal(0, 3), 1),
                vnb=_d(rev * 0.05),
            )
        results.append({
            "period_end": period_end,
            "period_type": "annual",
            "standalone": True,
            "sector_template": tmpl,
            "data": row,
            "source": "DEMO_SYNTHETIC",
            "confidence": "low",
        })
    return results


def generate_quarterly_statements(
    symbol: str,
    sector: str | None,
    quarters: int = 12,
    base_date: date | None = None,
) -> list[dict[str, Any]]:
    rng = np.random.default_rng(_seed(symbol) + 1)
    tmpl = _sector_template(sector)
    end = base_date or date(2024, 3, 31)
    # quarterly end dates: Mar, Jun, Sep, Dec
    ends = []
    d = end
    for _ in range(quarters):
        ends.append(d)
        m = d.month - 3
        y = d.year
        if m <= 0:
            m += 12
            y -= 1
        d = date(y, m, 28 if m == 2 else 30)
    ends = list(reversed(ends))
    base_rev_q = 200 + (_seed(symbol) % 10000) / 10.0
    results = []
    rev = base_rev_q
    for period_end in ends:
        rev = rev * (1 + 0.025 + rng.normal(0, 0.015))
        pat = rev * (0.08 + rng.normal(0, 0.02))
        ebitda = rev * (0.18 + rng.normal(0, 0.02))
        row: dict[str, Any] = dict(
            revenue=_d(rev), ebitda=_d(ebitda), pat=_d(pat),
            eps=_d(pat / max(rev / 100, 1), 2),
        )
        results.append({
            "period_end": period_end,
            "period_type": "quarterly",
            "standalone": True,
            "sector_template": tmpl,
            "data": row,
            "source": "DEMO_SYNTHETIC",
            "confidence": "low",
        })
    return results


def generate_shareholding(
    symbol: str,
    quarters: int = 12,
    base_date: date | None = None,
) -> list[dict[str, Any]]:
    rng = np.random.default_rng(_seed(symbol) + 2)
    end = base_date or date(2024, 3, 31)
    ends = []
    d = end
    for _ in range(quarters):
        ends.append(d)
        m = d.month - 3
        y = d.year
        if m <= 0:
            m += 12
            y -= 1
        d = date(y, m, 28 if m == 2 else 30)
    ends = list(reversed(ends))
    promoter = 50 + rng.normal(0, 5)
    results = []
    for qe in ends:
        promoter = max(25, min(75, promoter + rng.normal(0, 0.5)))
        pledged = max(0, rng.normal(5, 3))
        fii = max(0, 20 + rng.normal(0, 3))
        dii = max(0, 10 + rng.normal(0, 2))
        mf = max(0, dii * 0.6)
        public = max(0, 100 - promoter - fii - dii)
        results.append(dict(
            quarter_end=qe,
            promoter_pct=_d(promoter, 2),
            promoter_pledged_pct=_d(pledged, 2),
            fii_fpi_pct=_d(fii, 2),
            dii_pct=_d(dii, 2),
            mutual_fund_pct=_d(mf, 2),
            public_pct=_d(public, 2),
            source="DEMO_SYNTHETIC",
        ))
    return results


def generate_dividends(
    symbol: str,
    years: int = 10,
    base_date: date | None = None,
) -> list[dict[str, Any]]:
    rng = np.random.default_rng(_seed(symbol) + 3)
    end_year = (base_date or date(2024, 3, 31)).year
    results = []
    for i in range(years):
        yr = end_year - (years - 1 - i)
        if rng.random() > 0.15:  # 85% chance of dividend each year
            amount = _d(0.5 + rng.random() * 10, 2)
            ex = date(yr, 6, 15)
            results.append(dict(
                dividend_type="FINAL",
                amount_per_share=amount,
                ex_date=ex,
                record_date=date(yr, 6, 17),
                payment_date=date(yr, 7, 1),
                announcement_date=date(yr, 5, 20),
                status="COMPLETED",
                fiscal_year=f"FY{yr}",
                source="DEMO_SYNTHETIC",
            ))
    return results
