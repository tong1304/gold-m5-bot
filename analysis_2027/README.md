# GOLD M5 BOT — 2027.12-preview

This branch preserves the 2026 code but uses a separate runtime entrypoint:
`gunicorn --workers 1 --threads 4 analysis_2027.app:app`.
No legacy engine, scheduler, startup notification or automated order execution is invoked by this entrypoint. The production-v2 branch is unchanged and its starting commit is preserved in archive/production-v2-2026.

## Strategy
GOLD only. H1/M15/M5 closed-bar alignment, confirmed 2-left/2-right swing pivots (no ZigZag repaint), pullback, OsMA(4,9,4), MACD(6,13,5) and MACD(12,26,9), RSI(14), AC, price breakout confirmation, ATR(14), quote freshness/spread, stop distance and nearest pivot barrier for 2R. All checks required; WAIT is normal. First release implements trend pullback only. Reversal and range breakout/retest are separate future strategies, not active.

User-confirmed MT5 MA settings: yellow SMA 14, purple SMA 30, both Close, shift 0, all timeframes. User screenshots also confirm OsMA EMA 4/9, SMA 4, Close; MACD slow EMA 12/26, SMA 9, Close; green SMA 1 Close shift 0 (diagnostic only); RSI 14 Close display levels 30/70; AC standard. MACD fast 6/13/5 visible on earlier chart; its applied price and signal smoothing remain to be confirmed from settings (currently Close/SMA). ZigZag reference depth 12/deviation 5/backstep 3 is recorded, not used as a trading signal; confirmed 2-left/2-right pivots remain in use. No claim of numerical parity across LSE and MT5. H1/M15 built from complete M5 groups. Assumes LSE timestamps refer to bar OPEN times; verify against provider data before activation.

## Runtime
Uses existing LSE REST adapter for OHLC and WebSocket for actual bid/ask (no synthetic tick candles). Checks every 30 seconds by default, computes diagnostics for the latest expected closed M5 bar throughout the five-minute interval, allows entries only in its first 90 seconds, returns AWAITING_NEXT_M5_CLOSE outside the entry window, distinguishes delayed/missing candles from normal waiting, rejects stale quotes (max 15 seconds), missing quote, large spread, recent gaps and invalid data. No guessed price when data missing. Public errors contain a safe stage/code rather than raw exception text or credentials. Provider quote can differ from broker execution price. Session gate uses New York time and is not a holiday calendar; live-data checks also apply. LSE rate limits and Render uptime must be verified.

Run tests: `python -m pytest -q analysis_2027/test_engine.py`.
This is not a backtested profitable strategy; test indicator parity and walk-forward performance after costs.

## Deployment / environment variables
Render service must be switched explicitly to analysis-2027 and the start command above. Do not run the legacy scheduler concurrently. Existing LSE_API_KEY and TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID are environment secrets (legacy aliases supported); never commit credentials.
- ANALYSIS_2027_ENABLED=false by default; true enables scanner on first HTTP request (health check).
- ANALYSIS_2027_TELEGRAM=false by default; true enables live-market manual-review notifications (2027.11).
- ANALYSIS_2027_MA_CONFIRMED=false by default; only true after indicator settings have been verified and alert delivery is approved.
- ANALYSIS_2027_FAST=14, ANALYSIS_2027_SLOW=30, ANALYSIS_2027_MA_METHOD=SMA, ANALYSIS_2027_MACD_SIGNAL=SMA
- ANALYSIS_2027_POLL_SECONDS=30
- ANALYSIS_2027_DB=/tmp/gold-analysis-2027.sqlite3; use a mounted persistent disk for dedup across redeploys. SQLite claim prevents repeat attempts per bar in a single instance, but an uncertain Telegram result is not retried and may lose an alert.
- /health reports effective MA and MACD configuration and Telegram gates, /signal reports latest result with closed-bar H1/M15/M5 indicator values when frames are ready; no route places an order or sends a signal on demand.
- Use one worker and one replica. A sleeping/free service cannot guarantee continuous alert delivery.
- No OpenAI API, no news filter, no live order placement in this preview. Telegram delivery and deployment must be verified in the running service.


## Historical replay 2027.5
GET /backtest returns cached JSON; bounded worker uses the existing scanner's history, then repeats every six hours while market data is available. No extra historical fetch. Latest up to 2400 closed M5 bars, first 1200 warm-up. Causal H1/M15/M5 indicators and shared live decision. Tests strict MTF (unchanged live), M15/M5 aligned with H1 neutral or aligned, and M5 only (research only). Next contiguous bar open, fixed TP2/SL, conservative stop-first and gap policy, 48-bar max holding. Assumes midpoint candles, spread 0.30 USD/oz, slippage 0.05 per side and commission 0.07 round trip per oz; not broker verified. Reports chronological 70/30 subsets grouped by entry, R, win rate, expectancy, profit factor, drawdown and exit reasons. No actual historical bid/ask or tick fills. Small sample, no optimization or automatic strategy promotion, no Telegram. If market is closed at startup, no replay until scanner receives history. Build tests include replay smoke tests.


## Replay performance 2027.6
Vectorized confirmed pivots and Wilder smoothing, reuse identical M5 setup decisions across independent simulation modes, omit diagnostics during replay only. Live strategy conditions are unchanged. /backtest exposes stage, processed, total, progress_pct, timestamps and heartbeat age; a cooperative 180-second replay deadline returns BACKTEST_TIMEOUT and retry is scheduled by the existing scanner. A heartbeat older than 180 seconds is reported as STALLED; it does not start duplicate workers. These are safeguards, not a measured Render runtime guarantee.


## Pure M5 research replay 2027.7
GET /backtest/m5 returns the new replay. GET /backtest retains the 3-mode legacy replay; jobs execute sequentially, new M5 first, with separate progress and 180-second cooperative deadline per job. No additional LSE requests. Same latest up to 2400 closed M5 bars, first 1200 warm-up for comparison; no H1/M15 construction or readiness gate in new replay. Four independently tested setups: trend pullback (aligned M5 SMA, pullback, trigger), reversal (prior opposite trend, confirmed swing break, trigger), breakout (prior 20-bar range break), sideway (flat MA, bounded range, rejection). The modes may overlap; not a combined portfolio. Score weights 20/20/15/10/10/10/5/10 for MA/structure/MACD fast/MACD slow/OsMA/RSI/AC/price action. Test 70/75/80/85/90, 20 independent variants. All must pass mandatory setup, spread, fill drift, stop range and barrier filters; scores are not probabilities. TP2 is set to 2R from simulated fill; same cost assumptions as legacy but target placement differs slightly due to slippage. Results include buys/sells, entry-defined 70/30 splits, after-cost metrics, wait reasons and recent trades. OHLC only, no actual bid/ask or tick sequencing. Live strict strategy, Telegram gates and old replay retained. No optimization or automatic promotion. Real performance requires much more history and broker-specific costs.


## Pullback exit research 2027.8
GET /backtest/pullback tests 100 independent M5 variants: 4 scores (85/90/95/100), 5 targets (1/1.5/2/2.5/3R), 5 exit policies (fixed, cost-adjusted break-even, 1.5 ATR trail, MACD-fast adverse crossing, OsMA adverse zero crossing). BE/trail activate after a completed bar's executable close reaches 1R, with stop updates effective next bar; momentum exits at next open. Initial risk is retained for R accounting. Existing gap/stop-first rule, costs and 48-bar cap retained. Each target has its own room-to-target filter, so trade sets may differ. Entry session buckets use Tokyo/London/New York local hours with overlap separate. All 100 results and training-only exploratory top 5, no automatic promotion; prior experiments on overlapping data mean the last 30% is not independent validation. Same existing LSE limit (up to 2400 closed M5, first 1200 warmup); 90–180 day history not yet available/verified. Jobs run sequentially (pullback first), no extra provider requests. /backtest/m5 and /backtest remain. Live strategy and Telegram settings unchanged.


### 2027.9 profit opportunity research
GET /backtest/opportunity compares 42 independent fixed-exit M5 variants: trend pullback, reversal, breakout and sideway; minimum score 70/80/90; target 2R/3R; strict historical pivot room versus advisory (not for sideway, and explicit range room remains mandatory). Existing entry-risk, spread, gap and trigger checks stay unchanged. Rank only on first-70% net R then expectancy; win rate is diagnostic. Reports payoff, extra pivot-override trades and P&L, and cost-adjusted MFE/MAE observed only on survived full bars (exit-bar path unknown). All results exploratory, reused holdout, small sample and assumed costs; no live signal changes or automatic promotion. Existing replay endpoints remain. Break-even classification uses 1e-9 R tolerance.


## 2027.10 — M5 opportunity DEMO alerts

The scanner now uses the same M5 candidates and opportunity pricing as the
2027.9 opportunity replay, not the legacy H1/M15/M5 agreement filter.
Frozen exploratory profiles (not optimized dynamically):

| Strategy | Minimum score | Target | Room mode |
|---|---:|---:|---|
| trend_pullback | 90 | 3R | strict |
| reversal | 90 | 2R | pivot_advisory |
| breakout | 90 | 3R | strict |
| sideway | 70 | 2R | strict |

All are demo observations. The supplied Dec 31 replay had very small samples,
mixed reversal performance and negative breakout net R. No strategy is validated
for actual trading. Alerts explicitly label these limitations. A single message
per closed bar combines qualifying independent setups and flags direction conflicts.
No manual-position tracking: unlike replay, alerts can occur on consecutive bars
while a prior trade might still be open. No automatic position management or execution.
Live quotes replace replay's synthetic midpoint/spread; same .05 assumed adverse
entry slippage, target and structural risk rules, quote freshness <=15s and entry
window <=90s. The tested maximum holding period is 48 bars, advisory only.
The /signal response includes signals, per-strategy wait reasons and profiles;
 /health exposes strategy_mode, alert_profiles and telegram_configured (boolean only).
Existing explicit Telegram and MA confirmation environment gates remain required.
Legacy replay endpoints unchanged; historical replay itself never sends Telegram.


## 2027.11 — LIVE MARKET manual alerts
User opted in to live-market signal alerts. The existing 2027.10 frozen profiles, evidence warnings, candle/quote checks, pricing, deduplication and environment gates are unchanged. The opportunity runtime returns LIVE_SIGNAL instead of PAPER_SIGNAL, with alert_mode LIVE_MARKET; legacy research engine retains PAPER_SIGNAL. Telegram heading is LIVE SIGNAL, meaning actual LSE market data rather than historical replay, not validated profitability or order execution. Negative-net-R breakout remains observation only. No automatic order placement, no manual position tracking, no strategy promotion. /health exposes live_alerts_enabled for the combined configured gates; it does not prove successful delivery. /signal reports Telegram delivery status when an eligible live signal occurs. No new environment keys required.


## 2027.12 — half-hour Telegram heartbeat
Separate heartbeat worker starts with the scanner on first HTTP request. At Thai local minute 00 or 30, checks every five seconds and attempts once per slot within a 120-second grace window. No catch-up after missed slots. Uses existing ENABLED and TELEGRAM gates and credentials, not the MA gate; no new env required. Uses the last valid actual LSE bid/ask sampled by the scanner, with timestamp and explicit stale label after 60 seconds; never manufactures prices. During scheduled market closure or missing data it sends a status message even without a current price. Scanner health is reported separately, including last decision and potential staleness; a heartbeat alone is not proof the scanner or provider is healthy. Separate SQLite slot prefix heartbeat: avoids collision with entry alerts. One process/replica assumed; durable disk needed for dedup across redeploys. Failed/uncertain Telegram delivery not retried. /heartbeat exposes last attempt, price status and next slot, /health exposes configuration. Render sleep/outage may prevent delivery entirely. Strategy rules and live entry alerts unchanged.
