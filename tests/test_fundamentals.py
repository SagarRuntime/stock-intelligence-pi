"""Phase 2: financial ratios, statements, shareholding, dividends, sector snapshot."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text

from analytics.fundamentals import (
    RATIO_VERSION,
    compute_growth,
    compute_ratios,
)
from backend.services.fundamentals import (
    get_dividends,
    get_latest_ratios,
    get_ratios,
    get_shareholding,
    get_statements,
    ingest_dividends,
    ingest_shareholding,
    ingest_statements,
    upcoming_dividends,
)
from providers.demo_fundamentals import (
    generate_annual_statements,
    generate_dividends,
    generate_shareholding,
)


# ── ratio calculator unit tests ───────────────────────────────────────────────
def _sample_data(**overrides):
    base = dict(
        revenue=1000, gross_profit=300, cogs=700, ebitda=180, depreciation=40,
        ebit=140, interest_expense=20, pbt=120, tax=30, pat=90,
        eps=9, equity=500, total_assets=900, total_debt=200, net_debt=150,
        short_term_debt=60, long_term_debt=140, cash_equivalents=50,
        inventory=80, receivables=120, payables=100, current_assets=280,
        current_liabilities=180, working_capital=100, retained_earnings=200,
        capital_employed=700, cfo=100, capex=50, free_cash_flow=50,
        cfi=-50, cff=-27, dividends_paid=27, shares_outstanding=100,
    )
    base.update(overrides)
    return base


def test_basic_ratios_computed():
    r = compute_ratios(_sample_data(), price=Decimal("100"), shares_outstanding=Decimal("100"))
    assert float(r["pe"]) == pytest.approx(100 / 9, rel=1e-3)
    assert float(r["roe"]) == pytest.approx(90 / 500 * 100, rel=1e-3)
    assert float(r["roa"]) == pytest.approx(90 / 900 * 100, rel=1e-3)
    assert float(r["ebitda_margin_pct"]) == pytest.approx(18.0, rel=1e-3)
    assert float(r["pat_margin_pct"]) == pytest.approx(9.0, rel=1e-3)
    assert float(r["debt_to_equity"]) == pytest.approx(200 / 500, rel=1e-3)
    assert float(r["interest_coverage"]) == pytest.approx(140 / 20, rel=1e-3)
    assert float(r["current_ratio"]) == pytest.approx(280 / 180, rel=1e-3)
    assert float(r["cfo_to_pat"]) == pytest.approx(100 / 90, rel=1e-3)


def test_no_division_by_zero():
    r = compute_ratios(_sample_data(equity=0, total_debt=0, interest_expense=0,
                                    current_liabilities=0, revenue=0))
    for v in r.values():
        assert v is None or (isinstance(v, (int, float, Decimal)) and Decimal(str(v)).is_finite())


def test_bank_template_adds_nim_gnpa():
    data = {**_sample_data(), "nim": 3.5, "gnpa_pct": 2.1, "nnpa_pct": 0.7,
            "provision_coverage": 72, "car": 16, "credit_cost": 1.1,
            "loan_growth_pct": 14, "deposit_growth_pct": 11, "casa_pct": 42,
            "net_interest_income": 30, "operating_expenses": 15}
    r = compute_ratios(data, sector_template="bank")
    assert float(r["nim"]) == pytest.approx(3.5)
    assert float(r["gnpa_pct"]) == pytest.approx(2.1)
    assert float(r["cost_to_income_pct"]) == pytest.approx(50.0, rel=1e-3)
    assert "pe" not in r or r.get("pe") is None  # no price passed


def test_insurer_template():
    data = {**_sample_data(), "solvency_ratio": 2.1, "gross_premium": 900,
            "net_premium": 800, "claims_paid": 440, "combined_ratio": 97, "vnb": 50}
    r = compute_ratios(data, sector_template="insurer")
    assert float(r["solvency_ratio"]) == pytest.approx(2.1)
    assert float(r["claim_ratio_pct"]) == pytest.approx(440 / 800 * 100, rel=1e-3)


def test_piotroski_needs_prev_period():
    r = compute_ratios(_sample_data())
    assert "piotroski_f" not in r  # no _prev attached


def test_piotroski_with_prev():
    prev = _sample_data(pat=70, cfo=60, total_assets=850, equity=450,
                        long_term_debt=160, current_assets=260, current_liabilities=190,
                        revenue=900, gross_profit=250, shares_outstanding=100)
    data = {**_sample_data(), "_prev": prev}
    r = compute_ratios(data)
    assert "piotroski_f" in r
    assert 0 <= r["piotroski_f"] <= 9


def test_altman_z_computed():
    # Altman Z requires market cap (price × shares); without price it is skipped
    r = compute_ratios(_sample_data(), price=Decimal("100"), shares_outstanding=Decimal("100"))
    assert "altman_z" in r
    assert float(r["altman_z"]) > 0


def test_compute_growth_cagr():
    periods = [{"revenue": 100}, {"revenue": 110}, {"revenue": 121}, {"revenue": 133.1}]
    g = compute_growth(periods, "revenue", n=3)
    assert float(g) == pytest.approx(0.10, rel=1e-2)


def test_compute_growth_insufficient_data():
    assert compute_growth([{"revenue": 100}], "revenue") is None
    assert compute_growth([{"x": 1}], "revenue") is None


# ── demo provider ─────────────────────────────────────────────────────────────
def test_demo_annual_deterministic():
    a = generate_annual_statements("TCS", "Information Technology", years=5)
    b = generate_annual_statements("TCS", "Information Technology", years=5)
    assert len(a) == 5
    assert [r["period_end"] for r in a] == [r["period_end"] for r in b]
    assert all(r["data"]["revenue"] == b[i]["data"]["revenue"] for i, r in enumerate(a))


def test_demo_bank_template():
    rows = generate_annual_statements("HDFCBANK", "Private Bank", years=3)
    assert all(r["sector_template"] == "bank" for r in rows)
    assert all("nim" in r["data"] for r in rows)


def test_demo_shareholding_trend():
    rows = generate_shareholding("TCS", quarters=8)
    assert len(rows) == 8
    for r in rows:
        total = sum(float(r[k] or 0) for k in ["promoter_pct", "fii_fpi_pct", "dii_pct", "public_pct"])
        assert 95 <= total <= 105  # roughly sums to 100


def test_demo_dividends_plausible():
    rows = generate_dividends("ITC", years=10)
    assert len(rows) >= 5  # 85% chance each year
    assert all(r["amount_per_share"] > 0 for r in rows)


# ── DB integration ────────────────────────────────────────────────────────────
@pytest.fixture()
def inst_id(session):
    session.execute(
        text("INSERT INTO companies (name, primary_isin) VALUES ('Test Co','INTEST00001') RETURNING id")
    )
    cid = session.execute(text("SELECT id FROM companies WHERE primary_isin='INTEST00001'")).scalar()
    session.execute(
        text("INSERT INTO instruments (company_id, exchange, symbol, name, priority, is_demo) "
             "VALUES (:c,'NSE','TESTCO','Test Co',6,true)"), {"c": cid}
    )
    session.commit()
    return session.execute(text("SELECT id FROM instruments WHERE symbol='TESTCO'")).scalar()


def test_ingest_statements_idempotent(session, inst_id):
    stmts = generate_annual_statements("TESTCO", "generic", years=5)
    r1 = ingest_statements(session, inst_id, stmts, is_demo=True)
    session.commit()
    ingest_statements(session, inst_id, stmts, is_demo=True)
    session.commit()
    assert r1["stored"] == 5
    n = session.execute(
        text("SELECT count(*) FROM financial_statements WHERE instrument_id=:i"), {"i": inst_id}
    ).scalar()
    assert n == 5  # no duplicates


def test_ratios_stored_and_retrievable(session, inst_id):
    stmts = generate_annual_statements("TESTCO", "generic", years=3)
    ingest_statements(session, inst_id, stmts, is_demo=True)
    session.commit()
    rats = get_ratios(session, inst_id, "annual", True, 10)
    assert len(rats) == 3
    assert all("roe" in r["ratios"] for r in rats)
    assert all(r["algo_version"] == RATIO_VERSION for r in rats)
    latest = get_latest_ratios(session, inst_id)
    assert latest and "roe" in latest["ratios"]


def test_shareholding_ingest_and_query(session, inst_id):
    rows = generate_shareholding("TESTCO", quarters=6)
    n = ingest_shareholding(session, inst_id, rows, is_demo=True)
    session.commit()
    assert n == 6
    sh = get_shareholding(session, inst_id, limit=10)
    assert len(sh) == 6
    # idempotent
    ingest_shareholding(session, inst_id, rows, is_demo=True)
    session.commit()
    assert session.execute(
        text("SELECT count(*) FROM shareholding_patterns WHERE instrument_id=:i"), {"i": inst_id}
    ).scalar() == 6


def test_dividend_ingest_and_upcoming(session, inst_id):
    rows = generate_dividends("TESTCO", years=5)
    n = ingest_dividends(session, inst_id, rows, is_demo=True)
    session.commit()
    assert n == len(rows)
    divs = get_dividends(session, inst_id, limit=20)
    assert len(divs) == len(rows)
    # upcoming: inject a future dividend
    from datetime import timedelta
    future = date.today() + timedelta(days=10)
    session.execute(
        text("INSERT INTO dividend_events (instrument_id, dividend_type, amount_per_share, ex_date, status, is_demo) "
             "VALUES (:i,'INTERIM',2.5,:ex,'BOARD_APPROVED',true)"),
        {"i": inst_id, "ex": future},
    )
    session.commit()
    up = upcoming_dividends(session, days=30)
    assert any(r["symbol"] == "TESTCO" for r in up)


def test_statements_standalone_consolidated_separate(session, inst_id):
    sa = generate_annual_statements("TESTCO", "generic", years=2)
    co = [dict(r, standalone=False) for r in sa]
    ingest_statements(session, inst_id, sa, is_demo=True)
    ingest_statements(session, inst_id, co, is_demo=True)
    session.commit()
    assert get_statements(session, inst_id, "annual", True) != []
    assert get_statements(session, inst_id, "annual", False) != []
    assert session.execute(
        text("SELECT count(*) FROM financial_statements WHERE instrument_id=:i"), {"i": inst_id}
    ).scalar() == 4  # 2 standalone + 2 consolidated
