# whale-tracking

Local read-only Hyperliquid wallet research. Python 3.10+, standard library only. SQLite cache, no Neon, no trading execution, no paid requests.

## Quick start (PowerShell)

```powershell
git clone https://github.com/algichi-hub/whale-tracking.git
cd whale-tracking
python -m whale_tracking plan
python -m unittest discover -s tests -v
```

Create data/wallets.txt with one public address per line, then:

```powershell
python -m whale_tracking collect --file data/wallets.txt --allow-network
python -m whale_tracking report
```

Alternatively import an authorized screener export (JSON array or data/rows array):
```powershell
python -m whale_tracking import-screen data/screener.json
```

The plan command prints a proposed Hyperdash MCP query, never executes it. Network collection is explicitly opt-in and only contacts the free Hyperliquid info endpoint. SQLite stores raw responses. Reports are CSV and JSON in reports/. Do not commit data or reports.

## V1 scope
Round-trip reconstruction, partial closes, flips, adverse adds, win rate, profit factor, concentration and trimmed profit factor, active closing days and weeks. Funding excluded from trade PnL. History coverage is unverified by design due to public API retention. No automatic candidate approval or numerical ranking yet. Drawdown and capital history are collected but not scored. No copy simulation or anticipation analysis yet. Screener import registers addresses, does not rank or filter imported rows. All thresholds are research hypotheses. No inference of insider information or common ownership from trading patterns alone.

## Reconstruction fix
Existing SQLite caches can be reprocessed offline with `python -m whale_tracking report`. Same-timestamp fills are chained by exact position sizes, not trade IDs. Ambiguous groups are discarded conservatively. Adverse additions are counted per order, not per partial fill. Reports include native fill count, unique orders, active fill days, first/last timestamps, client cap and pagination warnings, and realized fill PnL excluding funding. A last-fill gap alone does not prove missing data; the client cap does indicate collection stopped early. Coverage remains unverified. No paid queries.

## Advanced offline report
Run `python -m whale_tracking advanced` to write reports/advanced.json from existing SQLite. Reports include closing-order PnL, payoff, break-even hit rate, concentration, side/asset breakdown, 30-day blocks, sampled portfolio PnL drawdown and current native perp exposure. Closing-order PnL excludes opening fees and funding. Orders within one position are correlated; Wilson bounds are descriptive only. No fixed minimum win rate in screener or legacy report. No claim of predictive skill or privileged information without independent forward price data and a controlled test. No copy simulation yet. No network calls.

## BTC anticipation (hourly)
```powershell
python -m whale_tracking market-data --coin BTC --interval 1h --days 120 --allow-network
python -m whale_tracking anticipation
```
The first command downloads only missing closed BTC perpetual hourly candles from the free Hyperliquid API. Without --allow-network it only reports coverage. The second runs offline, with optional repeatable --wallet ADDRESS, and writes reports/anticipation.json. Horizons are 1,2,4,8,12,24,48,72,168,336 hours. Execution uses the next hourly boundary plus 0/1/2/4 extra hours; actual rounding delay is reported. Cost assumption 19 bps configurable via --cost-bps. Reports include directional hit rates, net returns, MFE/MAE, nonoverlapping samples and historical controls. No Binance fallback implemented; missing data is reported. No paid queries. No inference of insider information.

## BTC exposure expansions
The existing anticipation command also produces a separate expansion study. Default thresholds: at least 25% increase in absolute BTC position size and at least USD 100,000 added execution notional, both required. Override with `python -m whale_tracking anticipation --min-add-pct 15 --min-add-usd 50000`. Contiguous same-hour increases are grouped across fills/orders, with reductions, flips, gaps and hour changes breaking bursts. Opening-order partial fills are excluded. At most one qualifying burst per hour is retained; opposite-side qualifying bursts are excluded. Signals are confirmed at hour end. The report retains the original entry study and adds observed_expansions, expansions and expansion_study_by_extra_delay_hours. No new downloads required. Expansion signals are not independent if they belong to the same position; overlap filtering applies separately to each horizon and study. Unknown entry basis is not treated as a winning or losing addition. Thresholds are research assumptions, not optimized.

## Evaluation V2: seven configurable filters and qualitative labels

`python -m whale_tracking evaluate` writes evaluation.json plus six semicolon-delimited CSV tables in reports/evaluation_tables. CSV numeric values use decimal points for machine parsing. Use --wallet ADDRESS repeatedly to evaluate only selected cached addresses. To add new addresses without refreshing existing snapshots: `python -m whale_tracking collect --file data/new_wallets.txt --only-new --allow-network`. Explicit selection restricts collection to that list. --only-new skips existing cached snapshots, even stale ones. Omit it to refresh selected addresses. All addresses remain local. Evaluation is offline. Edit config/evaluation.json and config/classification.json for filters and ranges. Capital defaults to 1000 USDC. Classification is provisional on unverified data. Directional time-weighted exposure, verified portfolio risk/PnL and proportional copy execution are not yet available; these metrics remain unknown, not zero. Signal replication remains a separate experiment. Predictive labels cover the configured horizon and signal family, not yet direction-specific or latency labels. The six CSV tables are intended for a future Streamlit interface; no Streamlit dependency or deployment added.

## Evaluation V4: portfolio and fill coverage
Run `python -m whale_tracking evaluate` to reuse cached portfolio series. The perpAllTime series supplies interpolated 90-day PnL, sampled flow-adjusted drawdown and three 30-day blocks where the boundaries are bracketed and gaps do not exceed eight days. End may use the last sample within 24 hours of snapshot. Values remain ESTIMATED, not verified admission evidence. The drawdown assumes implied flows at interval end and cannot capture intraperiod losses. `collect --file data/wallets.txt --allow-network` re-queries the available window and preserves prior fills in a local deduplicated archive; evaluation uses only its rolling window. It does not certify complete fills or recover history already outside public API retention. New CSV tables: coverage.csv and portfolio_blocks.csv. No paid calls required. Back up data/cache.sqlite before refreshing.

## Rate-limited bulk collection
The local REST limiter reserves conservative maximum weights (900/minute by default) and retries 429, temporary server/network errors, respecting Retry-After. Settings in config/screening.json: network.budget, network.retries, network.base_delay, overlap_hours. Run one collector at a time; the limiter is process-local, not shared across other clients on the IP. Use `python -m whale_tracking collect --file data/wallets.txt --allow-network` for initial and incremental sweeps. Legacy or incomplete snapshots receive a full available-window sweep. Completed sweeps use the previous end minus 24 hours by default; --full-refresh forces backfill, --overlap-hours changes overlap. Pages persist in SQLite before advancing; same-window restart resumes checkpoints, other windows reuse archived fills but may repeat queries. Public retention and timestamp boundary limitations remain; no complete-coverage guarantee. Market-data uses the same limiter. --only-new skips already cached wallets even if stale. Offline tests: python -m unittest discover -s tests -v.
