"""Screener.in CSV export reader (free fundamentals).

Reads CSV files exported from screener.in company pages.
Directory structure:
    {SIP_SCREENER_DIR}/
        {SYMBOL}_profit_loss.csv
        {SYMBOL}_balance_sheet.csv
        {SYMBOL}_cash_flow.csv
        {SYMBOL}_ratios.csv
        {SYMBOL}_shareholding.csv
        {SYMBOL}_quarters.csv

Screener CSV format: rows are metrics, columns are years/quarters.
  e.g. first column = metric name, subsequent columns = period labels.

This is a FundamentalsProvider, NOT a MarketDataProvider.
Env vars: SIP_SCREENER_DIR
"""

from __future__ import annotations

import csv
import io
import logging
from pathlib import Path
from typing import Any

from providers.base import FundamentalsProvider, InstrumentRecord, ProviderError

log = logging.getLogger("sip.screener_csv")

# Map screener column names -> internal schema keys
_PROFIT_LOSS_MAP: dict[str, str] = {
    "Sales": "revenue",
    "Revenue": "revenue",
    "Net Sales": "revenue",
    "Expenses": "total_expenses",
    "Total Expenses": "total_expenses",
    "Operating Profit": "ebitda",
    "EBITDA": "ebitda",
    "OPM %": "ebitda_margin_pct",
    "OPM": "ebitda_margin_pct",
    "Other Income": "other_income",
    "Interest": "interest_expense",
    "Depreciation": "depreciation",
    "Profit before tax": "pbt",
    "Tax %": "tax_rate_pct",
    "Net Profit": "net_profit",
    "PAT": "net_profit",
    "EPS in Rs": "eps",
    "EPS": "eps",
    "Dividend Payout %": "dividend_payout_pct",
}

_BALANCE_SHEET_MAP: dict[str, str] = {
    "Share Capital": "share_capital",
    "Reserves": "reserves",
    "Borrowings": "total_debt",
    "Total Liabilities": "total_liabilities",
    "Fixed Assets": "fixed_assets",
    "CWIP": "cwip",
    "Investments": "investments",
    "Total Assets": "total_assets",
    "Other Assets": "other_assets",
    "Cash Equivalents": "cash",
    "Cash": "cash",
    "Receivables": "receivables",
    "Inventory": "inventory",
}

_CASH_FLOW_MAP: dict[str, str] = {
    "Cash from Operating Activity": "cfo",
    "Operating Activity": "cfo",
    "Cash from Investing Activity": "cfi",
    "Investing Activity": "cfi",
    "Cash from Financing Activity": "cff",
    "Financing Activity": "cff",
    "Net Cash Flow": "net_cash_flow",
    "Free Cash Flow": "fcf",
    "FCF": "fcf",
    "Capex": "capex",
}

_RATIOS_MAP: dict[str, str] = {
    "Debtor Days": "debtor_days",
    "Inventory Days": "inventory_days",
    "Days Payable": "payable_days",
    "Cash Conversion Cycle": "cash_conversion_cycle",
    "Working Capital Days": "working_capital_days",
    "ROCE %": "roce_pct",
    "ROE %": "roe_pct",
    "ROA %": "roa_pct",
    "Debt to equity": "debt_to_equity",
    "Interest Coverage Ratio": "interest_coverage",
    "Current Ratio": "current_ratio",
    "Price to Earning": "pe_ratio",
    "Price to Book": "pb_ratio",
    "EV/EBITDA": "ev_ebitda",
}

_QUARTERS_MAP: dict[str, str] = {
    "Sales": "revenue",
    "Revenue": "revenue",
    "Expenses": "total_expenses",
    "Operating Profit": "ebitda",
    "OPM %": "ebitda_margin_pct",
    "Other Income": "other_income",
    "Interest": "interest_expense",
    "Depreciation": "depreciation",
    "Profit before tax": "pbt",
    "Tax %": "tax_rate_pct",
    "Net Profit": "net_profit",
    "EPS in Rs": "eps",
}

_FILE_CONFIGS: dict[str, tuple[str, dict[str, str]]] = {
    "profit_loss": ("annual", _PROFIT_LOSS_MAP),
    "balance_sheet": ("annual", _BALANCE_SHEET_MAP),
    "cash_flow": ("annual", _CASH_FLOW_MAP),
    "ratios": ("annual", _RATIOS_MAP),
    "quarters": ("quarterly", _QUARTERS_MAP),
}


def _parse_screener_csv(
    content: str,
    col_map: dict[str, str],
    statement_type: str,
    symbol: str,
    file_type: str,
) -> list[dict[str, Any]]:
    """Parse a screener.in CSV into a list of FinancialStatement dicts.

    Screener format: first row = header (metric name + period columns).
    Each subsequent row: metric_name, value_period1, value_period2, ...
    We pivot: one dict per period, with mapped metric keys as fields.
    """
    reader = csv.reader(io.StringIO(content))
    rows = list(reader)
    if not rows:
        return []

    # First row is header: ["", "Mar 2024", "Mar 2023", ...]
    header = rows[0]
    periods = [h.strip() for h in header[1:] if h.strip()]
    if not periods:
        return []

    # Build period -> {metric: value} mapping
    period_data: dict[str, dict[str, Any]] = {p: {} for p in periods}

    for row in rows[1:]:
        if not row:
            continue
        metric_raw = row[0].strip()
        internal_key = col_map.get(metric_raw)
        if not internal_key:
            # Try partial match
            for k, v in col_map.items():
                if k.lower() in metric_raw.lower():
                    internal_key = v
                    break
        if not internal_key:
            continue
        for i, period in enumerate(periods):
            raw_val = row[i + 1].strip() if i + 1 < len(row) else ""
            # Clean numeric: remove commas, %, handle negatives in parens
            val_str = raw_val.replace(",", "").replace("%", "").strip()
            if val_str.startswith("(") and val_str.endswith(")"):
                val_str = "-" + val_str[1:-1]
            try:
                period_data[period][internal_key] = float(val_str) if val_str else None
            except ValueError:
                period_data[period][internal_key] = raw_val or None

    results: list[dict[str, Any]] = []
    for period, metrics in period_data.items():
        if not any(v is not None for v in metrics.values()):
            continue
        results.append({
            "symbol": symbol,
            "period": period,
            "statement_type": statement_type,
            "file_type": file_type,
            "metrics": metrics,
            "source": "screener_csv",
        })
    return results


class ScreenerCsvProvider(FundamentalsProvider):
    """Reads Screener.in CSV exports from a local directory."""

    name = "screener_csv"

    def __init__(self, screener_dir: Path | str) -> None:
        self.screener_dir = Path(screener_dir)
        if not self.screener_dir.exists():
            log.warning("screener_csv: directory does not exist: %s", self.screener_dir)

    def list_instruments(self) -> list[InstrumentRecord]:
        """Scan directory for available symbols (any *_profit_loss.csv file)."""
        if not self.screener_dir.exists():
            return []
        symbols: set[str] = set()
        for f in self.screener_dir.glob("*_profit_loss.csv"):
            sym = f.stem.replace("_profit_loss", "").upper()
            if sym:
                symbols.add(sym)
        return [
            InstrumentRecord(exchange="NSE", symbol=sym, name=sym)
            for sym in sorted(symbols)
        ]

    def fetch_fundamentals(self, symbol: str) -> list[dict[str, Any]]:
        """Return all available financial statement records for symbol."""
        if not self.screener_dir.exists():
            raise ProviderError(f"screener_csv: directory not found: {self.screener_dir}")

        results: list[dict[str, Any]] = []
        sym_upper = symbol.upper()

        for file_type, (stmt_type, col_map) in _FILE_CONFIGS.items():
            path = self.screener_dir / f"{sym_upper}_{file_type}.csv"
            if not path.exists():
                # Try lowercase symbol
                path = self.screener_dir / f"{symbol.lower()}_{file_type}.csv"
            if not path.exists():
                log.debug("screener_csv: missing %s for %s", file_type, symbol)
                continue
            try:
                content = path.read_text(encoding="utf-8", errors="replace")
                parsed = _parse_screener_csv(content, col_map, stmt_type, sym_upper, file_type)
                results.extend(parsed)
                log.debug("screener_csv: parsed %d records from %s", len(parsed), path.name)
            except Exception as exc:
                log.warning("screener_csv: error parsing %s: %s", path, exc)

        return results
