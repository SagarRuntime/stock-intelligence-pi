# Algorithms (version `sr-1.0.0`, `ind-1.0.0`)

**Indicators** (`analytics/indicators.py`): Wilder RSI/ATR (tested against the published StockCharts RSI example), EMA seeded with SMA, causal everywhere (test: adding future bars never changes past values). Relative volume divides by the *previous* 20-day average so a spike does not dilute its own baseline.

**Pivots** need `pivot_right` bars after them to be *confirmed*; zones "as of bar i" only use pivots confirmed <= i. Flat tops/bottoms yield one pivot.

**Candidate levels:** confirmed pivots, role-reversal (old resistance below price => support), 20 EMA, 50/100/200 SMA, anchored VWAP (from window low/high), Fib 0.382/0.5/0.618, high-volume nodes, unfilled gap boundaries.

**Clustering:** width-bounded (a cluster may not exceed 2x tolerance; plain single-linkage chained unrelated levels into one huge zone - found and fixed during testing). Tolerance = max(configured % [0.5-1.5], 0.25 ATR if enabled). Minimum zone width 0.3% of the zone level.

**Strength (0-100)** = tests 30 + recency 10 + reaction magnitude (ATR-normalised) 15 + volume at tests 10 + MA confluence 15 (5 per MA) + anchored-VWAP 5 + bullish reversal evidence 10 + sector 5 (neutral 2.5 until Phase 3 provides sector RS) - break penalty (8 per close-through, cap 30). Full breakdown is stored per zone and shown in the dashboard. **The weights are a transparent heuristic, not a statistically validated model; Phase 4 backtesting is meant to calibrate them.**

**Alerts:** fire on state transitions with per-type cooldowns and a deterministic dedupe key (`instrument:type:zone:date`). Default approach condition: `distance <= max(1% of price, 0.5 ATR)` AND strength >= 65 AND data current AND instrument active/not suspended.
