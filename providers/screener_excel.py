"""Screener.in Excel export reader (fundamentals).

Reads Excel files exported from screener.in company pages.
Screener exports ONE Excel file per company with multiple sheets:
  - Profit & Loss
  - Balance Sheet
  - Cash Flows
  - Ratios
  - Shareholding
  - Quarters  (quarterly P&L)

File naming convention (tried in order):
  {screener_dir}/{SYMBOL}.xlsx
  {screener_dir}/{SYMBOL}_screener.xlsx
  {screener_dir}/{SYMBOL}.xls
  {screener_dir}/{symbol}.xlsx          (lowercase)
  {screener_dir}/{symbol}_screener.xlsx

Excel layout:
  - Row 1 (index 0): period labels  e.g. "Mar 2024", "Mar 2023", ...
  - Col A (index 0): metric labels  e.g. "Sales", "Expenses", ...
  - Values in crores (₹ Cr)

Env vars: SIP_SCREENER_DIR
Requires: openpyxl (already in requirements.txt)
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from providers.base import FundamentalsProvider, InstrumentRecord, ProviderError

log = logging.getLogger("sip.screener_excel")

# ---------------------------------------------------------------------------
# Metric label -> internal schema key mappings (same as screener_csv.py)
# ---------------------------------------------------------------------------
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

# Sheet name (as exported by screener.in) -> (statement_type, col_map)
# Both old and new screener export formats are covered.
_SHEET_CONFIGS: dict[str, tuple[str, dict[str, str]]] = {
    # New format sheet names
    "Profit & Loss": ("annual", _PROFIT_LOSS_MAP),
    "Balance Sheet": ("annual", _BALANCE_SHEET_MAP),
    "Cash Flows": ("annual", _CASH_FLOW_MAP),
    "Ratios": ("annual", _RATIOS_MAP),
    "Quarters": ("quarterly", _QUARTERS_MAP),
    # Old / alternate format sheet names
    "P&L": ("annual", _PROFIT_LOSS_MAP),
    "Profit and Loss": ("annual", _PROFIT_LOSS_MAP),
    "Cash Flow": ("annual", _CASH_FLOW_MAP),
    "Cash Flow Statement": ("annual", _CASH_FLOW_MAP),
    "Quarterly": ("quarterly", _QUARTERS_MAP),
    "Quarterly Results": ("quarterly", _QUARTERS_MAP),
}

# Sheets we intentionally skip (no numeric mapping needed)
_SKIP_SHEETS = {"Shareholding", "Shareholding Pattern", "About", "Notes"}


def _candidate_paths(screener_dir: Path, symbol: str) -> list[Path]:
    """Return candidate file paths in priority order."""
    sym_up = symbol.upper()
    sym_lo = symbol.lower()
    return [
        screener_dir / f"{sym_up}.xlsx",
        screener_dir / f"{sym_up}_screener.xlsx",
        screener_dir / f"{sym_up}.xls",
        screener_dir / f"{sym_lo}.xlsx",
        screener_dir / f"{sym_lo}_screener.xlsx",
        screener_dir / f"{sym_lo}.xls",
    ]


def _clean_value(raw: Any) -> float | None:
    """Convert a cell value to float, handling None, strings with commas/%, parens."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    s = str(raw).strip().replace(",", "").replace("%", "").replace("\xa0", "")
    if not s or s in ("-", "—", "N/A", "NA", "#N/A"):
        return None
    # Negative in parentheses: (123) -> -123
    if s.startswith("(") and s.endswith(")"):
        s = "-" + s[1:-1]
    try:
        return float(s)
    except ValueError:
        return None


def _parse_sheet(
    ws: Any,  # openpyxl Worksheet
    col_map: dict[str, str],
    statement_type: str,
    symbol: str,
    sheet_name: str,
) -> list[dict[str, Any]]:
    """Parse one screener Excel sheet into a list of FinancialStatement dicts.

    Layout:
      Row 1 (row index 1 in openpyxl 1-based): period headers
      Col 1 (col index 1): metric labels
      Remaining cells: values
    """
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return []

    # Row 0 = header row: first cell is blank/label, rest are period strings
    header_row = rows[0]
    periods: list[str] = []
    for cell in header_row[1:]:
        if cell is not None:
            s = str(cell).strip()
            if s:
                periods.append(s)

    if not periods:
        log.debug("screener_excel: no period columns in sheet '%s' for %s", sheet_name, symbol)
        return []

    # Build period -> {metric: value}
    period_data: dict[str, dict[str, Any]] = {p: {} for p in periods}

    for row in rows[1:]:
        if not row or row[0] is None:
            continue
        metric_raw = str(row[0]).strip()
        if not metric_raw:
            continue

        # Exact match first, then case-insensitive partial
        internal_key = col_map.get(metric_raw)
        if not internal_key:
            metric_lower = metric_raw.lower()
            for k, v in col_map.items():
                if k.lower() in metric_lower or metric_lower in k.lower():
                    internal_key = v
                    break
        if not internal_key:
            continue

        for i, period in enumerate(periods):
            cell_val = row[i + 1] if (i + 1) < len(row) else None
            period_data[period][internal_key] = _clean_value(cell_val)

    results: list[dict[str, Any]] = []
    for period, metrics in period_data.items():
        if not any(v is not None for v in metrics.values()):
            continue
        results.append({
            "symbol": symbol.upper(),
            "period": period,
            "statement_type": statement_type,
            "file_type": sheet_name,
            "metrics": metrics,
            "source": "screener_excel",
        })
    return results


class ScreenerExcelProvider(FundamentalsProvider):
    """Reads Excel files exported from screener.in.

    Place files as:
      {screener_dir}/{SYMBOL}.xlsx          <- preferred
      {screener_dir}/{SYMBOL}_screener.xlsx
      {screener_dir}/{SYMBOL}.xls
    """

    name = "screener_excel"

    def __init__(self, screener_dir: Path | str) -> None:
        self.screener_dir = Path(screener_dir)
        if not self.screener_dir.exists():
            log.warning("screener_excel: directory does not exist: %s", self.screener_dir)

    # ------------------------------------------------------------------ helpers
    def _find_file(self, symbol: str) -> Path | None:
        for p in _candidate_paths(self.screener_dir, symbol):
            if p.exists():
                return p
        return None

    def _open_workbook(self, path: Path):  # type: ignore[return]
        """Open workbook with openpyxl; supports both .xlsx and .xls (via xlrd fallback)."""
        try:
            import openpyxl
        except ImportError as exc:
            raise ProviderError("screener_excel: openpyxl not installed. Run: pip install openpyxl") from exc

        suffix = path.suffix.lower()
        if suffix == ".xls":
            # openpyxl cannot read .xls; try xlrd
            try:
                import xlrd  # type: ignore[import]
                return xlrd.open_workbook(str(path))
            except ImportError as exc:
                raise ProviderError(
                    f"screener_excel: .xls file requires xlrd. Run: pip install xlrd  (file: {path})"
                ) from exc
        return openpyxl.load_workbook(str(path), read_only=True, data_only=True)

    # ------------------------------------------------------------------ FundamentalsProvider
    def list_instruments(self) -> list[InstrumentRecord]:
        """Scan directory for available symbols (any .xlsx / .xls file)."""
        if not self.screener_dir.exists():
            return []
        symbols: set[str] = set()
        for ext in ("*.xlsx", "*.xls"):
            for f in self.screener_dir.glob(ext):
                # Strip _screener suffix if present
                stem = f.stem.upper().replace("_SCREENER", "")
                if stem:
                    symbols.add(stem)
        return [
            InstrumentRecord(exchange="NSE", symbol=sym, name=sym)
            for sym in sorted(symbols)
        ]

    def fetch_fundamentals(self, symbol: str) -> list[dict[str, Any]]:
        """Return all available financial statement records for symbol."""
        if not self.screener_dir.exists():
            raise ProviderError(f"screener_excel: directory not found: {self.screener_dir}")

        path = self._find_file(symbol)
        if path is None:
            raise ProviderError(
                f"screener_excel: no Excel file found for '{symbol}' in {self.screener_dir}"
            )

        log.debug("screener_excel: reading %s", path)
        try:
            wb = self._open_workbook(path)
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(f"screener_excel: cannot open {path}: {exc}") from exc

        results: list[dict[str, Any]] = []
        sheet_names = wb.sheetnames if hasattr(wb, "sheetnames") else wb.sheet_names()

        for sheet_name in sheet_names:
            if sheet_name in _SKIP_SHEETS:
                log.debug("screener_excel: skipping sheet '%s'", sheet_name)
                continue

            config = _SHEET_CONFIGS.get(sheet_name)
            if config is None:
                log.debug("screener_excel: unknown sheet '%s', skipping", sheet_name)
                continue

            statement_type, col_map = config
            try:
                if hasattr(wb, "__getitem__"):
                    ws = wb[sheet_name]
                else:
                    ws = wb.sheet_by_name(sheet_name)
                parsed = _parse_sheet(ws, col_map, statement_type, symbol, sheet_name)
                results.extend(parsed)
                log.debug(
                    "screener_excel: parsed %d records from sheet '%s' for %s",
                    len(parsed), sheet_name, symbol,
                )
            except Exception as exc:
                log.warning(
                    "screener_excel: error parsing sheet '%s' for %s: %s",
                    sheet_name, symbol, exc,
                )

        if hasattr(wb, "close"):
            try:
                wb.close()
            except Exception:
                pass

        log.info(
            "screener_excel: %d total records for %s from %s",
            len(results), symbol, path.name,
        )
        return results
