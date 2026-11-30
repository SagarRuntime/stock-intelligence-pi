"""Financial ratio calculator (pure functions, no DB).

All inputs come from a ``FinancialStatement.data`` dict.
Returns a flat dict of ratio names -> Decimal | None.

Rules
-----
* Never divide by zero — return None instead.
* Never mix standalone and consolidated in one calculation.
* Sector-specific ratios (NIM, GNPA, etc.) are only calculated when
  ``sector_template`` is 'bank', 'nbfc' or 'insurer'.
* All monetary inputs are assumed to be in the same unit (cr / lakh / absolute).
  The caller must normalise before passing.
* Piotroski F-score: 9 binary signals, 0-9 integer.
* Altman Z-score: only for manufacturing companies (not banks/NBFCs/insurers).
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

RATIO_VERSION = "ratio-1.0.0"


def _d(v: Any) -> Decimal | None:
    """Safely coerce to Decimal; return None on failure."""
    if v is None:
        return None
    try:
        d = Decimal(str(v))
        return None if not d.is_finite() else d
    except (InvalidOperation, TypeError):
        return None


def _div(a: Any, b: Any) -> Decimal | None:
    da, db = _d(a), _d(b)
    if da is None or db is None or db == 0:
        return None
    return da / db


def _pct(a: Any, b: Any) -> Decimal | None:
    r = _div(a, b)
    return r * 100 if r is not None else None


def compute_ratios(
    data: dict[str, Any],
    price: Decimal | None = None,
    shares_outstanding: Decimal | None = None,
    sector_template: str = "generic",
) -> dict[str, Any]:
    """
    Expected ``data`` keys (all optional; missing → ratio skipped):

    Income statement:
        revenue, other_income, ebitda, ebit, pbt, tax, pat, eps,
        depreciation, interest_expense, exceptional_items

    Balance sheet:
        total_assets, total_liabilities, equity, cash_equivalents,
        investments, short_term_debt, long_term_debt, inventory,
        receivables, payables, total_debt, net_debt,
        gross_block, net_block, capital_employed

    Cash flow:
        cfo, cfi, cff, capex, dividends_paid, free_cash_flow

    Market (passed separately):
        price, shares_outstanding  (→ market_cap, EV)

    Bank/NBFC extras:
        nim, gnpa_pct, nnpa_pct, provision_coverage, car,
        credit_cost, loan_growth_pct, deposit_growth_pct, casa_pct,
        net_interest_income, advances, deposits

    Insurer extras:
        solvency_ratio, gross_premium, net_premium, claims_paid,
        combined_ratio, vnb
    """
    # Normalise: convert every value in data to Decimal so arithmetic is consistent.
    d = {k: _d(v) if not isinstance(v, dict) else v for k, v in data.items()}
    out: dict[str, Any] = {}

    # ---- helpers -------------------------------------------------------
    def put(key: str, val: Any) -> None:
        if val is not None:
            out[key] = round(val, 4)

    revenue = _d(d.get("revenue"))
    pat = _d(d.get("pat"))
    ebitda = _d(d.get("ebitda"))
    ebit = _d(d.get("ebit"))
    equity = _d(d.get("equity"))
    total_assets = _d(d.get("total_assets"))
    total_debt = _d(d.get("total_debt"))
    net_debt = _d(d.get("net_debt"))
    interest = _d(d.get("interest_expense"))
    cfo = _d(d.get("cfo"))
    capex = _d(d.get("capex"))
    fcf = _d(d.get("free_cash_flow")) or (
        (cfo - abs(capex)) if cfo is not None and capex is not None else None
    )
    inventory = _d(d.get("inventory"))
    receivables = _d(d.get("receivables"))
    payables = _d(d.get("payables"))
    cash = _d(d.get("cash_equivalents"))
    long_debt = _d(d.get("long_term_debt"))
    capital_employed = _d(d.get("capital_employed")) or (
        (total_assets - _d(d.get("current_liabilities")))
        if total_assets and d.get("current_liabilities") else None
    )
    eps = _d(d.get("eps"))
    shares = _d(shares_outstanding)
    px = _d(price)

    # ---- market cap / EV -----------------------------------------------
    mktcap = (px * shares) if px and shares else None
    ev = (mktcap + (total_debt or Decimal(0)) - (cash or Decimal(0))) if mktcap else None
    put("market_cap", mktcap)
    put("enterprise_value", ev)

    # ---- valuation -------------------------------------------------------
    put("pe", _div(px, eps))
    put("pb", _div(mktcap, equity) if mktcap else None)
    put("ev_ebitda", _div(ev, ebitda))
    put("ev_sales", _div(ev, revenue))
    put("price_to_sales", _div(mktcap, revenue) if mktcap else None)
    put("price_to_fcf", _div(mktcap, fcf) if mktcap else None)

    # ---- profitability ---------------------------------------------------
    put("gross_margin_pct", _pct(d.get("gross_profit"), revenue))
    put("ebitda_margin_pct", _pct(ebitda, revenue))
    put("ebit_margin_pct", _pct(ebit, revenue))
    put("pat_margin_pct", _pct(pat, revenue))
    put("roe", _pct(pat, equity))
    put("roa", _pct(pat, total_assets))
    put("roce", _pct(ebit, capital_employed))
    put("asset_turnover", _div(revenue, total_assets))

    # ---- leverage --------------------------------------------------------
    put("debt_to_equity", _div(total_debt, equity))
    put("net_debt_to_equity", _div(net_debt, equity))
    put("interest_coverage", _div(ebit, interest))
    put("debt_to_ebitda", _div(total_debt, ebitda))

    # ---- liquidity -------------------------------------------------------
    current_assets = _d(d.get("current_assets"))
    current_liabilities = _d(d.get("current_liabilities"))
    put("current_ratio", _div(current_assets, current_liabilities))
    quick = _div(current_assets - inventory, current_liabilities) if current_assets and inventory else None
    put("quick_ratio", quick)

    # ---- working capital cycle (days) ------------------------------------
    put("debtor_days", _div(receivables * 365, revenue) if receivables else None)
    put("inventory_days", _div(inventory * 365, _d(d.get("cogs"))) if inventory and d.get("cogs") else None)
    put("creditor_days", _div(payables * 365, _d(d.get("cogs"))) if payables and d.get("cogs") else None)

    # ---- cash flow quality -----------------------------------------------
    put("cfo_to_pat", _div(cfo, pat))
    put("fcf_yield_pct", _pct(fcf, mktcap) if mktcap else None)
    put("capex_to_sales_pct", _pct(capex, revenue))

    # ---- dividends -------------------------------------------------------
    divs = _d(d.get("dividends_paid"))
    put("dividend_yield_pct", _pct(divs, mktcap) if mktcap and divs else None)
    put("payout_ratio_pct", _pct(divs, pat) if divs else None)

    # ---- Piotroski F-score (generic; skip for banks) ---------------------
    if sector_template == "generic":
        f = _piotroski(d, pat, cfo, roa=_div(pat, total_assets), equity=equity,
                       total_assets=total_assets, revenue=revenue, long_debt=long_debt,
                       current_assets=current_assets, current_liabilities=current_liabilities,
                       shares=shares)
        if f is not None:
            out["piotroski_f"] = f

    # ---- Altman Z-score (manufacturing only) ----------------------------
    if sector_template == "generic":
        z = _altman(d, equity=equity, total_assets=total_assets, total_debt=total_debt,
                    revenue=revenue, ebit=ebit, mktcap=mktcap)
        if z is not None:
            out["altman_z"] = round(z, 3)

    # ---- Bank / NBFC specific -------------------------------------------
    if sector_template in ("bank", "nbfc", "nbfc_mfi"):
        put("nim", _d(d.get("nim")))
        put("gnpa_pct", _d(d.get("gnpa_pct")))
        put("nnpa_pct", _d(d.get("nnpa_pct")))
        put("provision_coverage", _d(d.get("provision_coverage")))
        put("car", _d(d.get("car")))
        put("credit_cost", _d(d.get("credit_cost")))
        put("loan_growth_pct", _d(d.get("loan_growth_pct")))
        put("deposit_growth_pct", _d(d.get("deposit_growth_pct")))
        put("casa_pct", _d(d.get("casa_pct")))
        put("cost_to_income_pct", _pct(d.get("operating_expenses"), d.get("net_interest_income")))
        put("return_on_assets_bank", _pct(pat, _d(d.get("average_assets")) or total_assets))

    # ---- Insurer specific -----------------------------------------------
    if sector_template == "insurer":
        put("solvency_ratio", _d(d.get("solvency_ratio")))
        put("premium_growth_pct", _d(d.get("premium_growth_pct")))
        put("claim_ratio_pct", _pct(d.get("claims_paid"), d.get("net_premium")))
        put("combined_ratio", _d(d.get("combined_ratio")))
        put("vnb", _d(d.get("vnb")))

    return out


# ---- Piotroski F-score -------------------------------------------------
def _piotroski(d, pat, cfo, roa, equity, total_assets, revenue, long_debt,
               current_assets, current_liabilities, shares) -> int | None:
    prev = d.get("_prev")  # caller may attach previous period data under "_prev"
    if not prev:
        return None  # need two periods
    p = prev
    signals = []

    def _s(cond) -> int:
        return 1 if cond else 0

    # Profitability
    signals.append(_s(pat is not None and pat > 0))
    signals.append(_s(cfo is not None and cfo > 0))
    signals.append(_s(roa is not None and _d(p.get("pat")) is not None and
                      roa > _div(_d(p.get("pat")), _d(p.get("total_assets")))))
    signals.append(_s(cfo is not None and pat is not None and cfo > pat))
    # Leverage / liquidity
    prev_ld = _d(p.get("long_term_debt"))
    prev_ta = _d(p.get("total_assets"))
    cur_lev = _div(long_debt, total_assets)
    prev_lev = _div(prev_ld, prev_ta)
    signals.append(_s(cur_lev is not None and prev_lev is not None and cur_lev < prev_lev))
    cur_cr = _div(current_assets, current_liabilities)
    prev_cr = _div(_d(p.get("current_assets")), _d(p.get("current_liabilities")))
    signals.append(_s(cur_cr is not None and prev_cr is not None and cur_cr > prev_cr))
    prev_sh = _d(p.get("shares_outstanding"))
    signals.append(_s(shares is not None and prev_sh is not None and shares <= prev_sh))
    # Operating efficiency
    gm = _div(_d(d.get("gross_profit")), revenue)
    pgm = _div(_d(p.get("gross_profit")), _d(p.get("revenue")))
    signals.append(_s(gm is not None and pgm is not None and gm > pgm))
    at = _div(revenue, total_assets)
    pat2 = _div(_d(p.get("revenue")), _d(p.get("total_assets")))
    signals.append(_s(at is not None and pat2 is not None and at > pat2))
    return sum(signals)


# ---- Altman Z-score (1968 original, manufacturing) ---------------------
def _altman(d, equity, total_assets, total_debt, revenue, ebit, mktcap) -> Decimal | None:
    if not all(v is not None for v in [equity, total_assets, total_debt, revenue, ebit, mktcap]):
        return None
    wc = _d(d.get("working_capital")) or (
        _d(d.get("current_assets")) - _d(d.get("current_liabilities"))
        if d.get("current_assets") and d.get("current_liabilities") else None
    )
    retained = _d(d.get("retained_earnings"))
    if wc is None or retained is None:
        return None
    x1 = float(wc) / float(total_assets)
    x2 = float(retained) / float(total_assets)
    x3 = float(ebit) / float(total_assets)
    x4 = float(mktcap) / float(total_debt) if total_debt != 0 else None
    x5 = float(revenue) / float(total_assets)
    if x4 is None:
        return None
    return Decimal("1.2")*_d(x1) + Decimal("1.4")*_d(x2) + Decimal("3.3")*_d(x3) + Decimal("0.6")*_d(x4) + Decimal("1.0")*_d(x5)


def compute_growth(periods: list[dict[str, Any]], key: str, n: int = 3) -> Decimal | None:
    """CAGR of ``key`` over the last ``n`` periods (oldest first)."""
    vals = [_d(p.get(key)) for p in periods[-n - 1:] if p.get(key) is not None]
    if len(vals) < 2:
        return None
    first, last = vals[0], vals[-1]
    if first is None or last is None or first <= 0:
        return None
    years = Decimal(len(vals) - 1)
    try:
        return Decimal(str((float(last) / float(first)) ** (1.0 / float(years)) - 1.0))
    except (InvalidOperation, ZeroDivisionError, ValueError):
        return None
