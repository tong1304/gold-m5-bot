# GOLD M5 BOT — 2027.1-preview

This branch preserves the 2026 code but uses a separate runtime entrypoint:
`gunicorn --workers 1 --threads 4 analysis_2027.app:app`.
No legacy engine, scheduler, startup notification or automated order execution is invoked by this entrypoint. The production-v2 branch is unchanged and its starting commit is preserved in archive/production-v2-2026.

## Strategy
GOLD only. H1/M15/M5 closed-bar alignment, confirmed 2-left/2-right swing pivots (no ZigZag repaint), pullback, OsMA(4,9,4), MACD(6,13,5) and MACD(12,26,9), RSI(14), AC, price breakout confirmation, ATR(14), quote freshness/spread, stop distance and nearest pivot barrier for 2R. All checks required; WAIT is normal. First release implements trend pullback only. Reversal and range breakout/retest are separate future strategies, not active.

EMA 10/20 of Close is a provisional default, not inferred from the screenshots. Confirm actual periods, method, applied price and MACD signal smoothing in MT5. Engine currently uses Close only; do not enable if the user's settings differ. Signal line defaults to SMA (MT5 convention). H1/M15 built from complete M5 groups. Assumes LSE timestamps refer to bar OPEN times; verify against provider data before activation.

## Runtime
Uses existing LSE REST adapter for OHLC and WebSocket for actual bid/ask (no synthetic tick candles). Checks every 30 seconds by default, only considers freshly closed M5 bars (max 90 seconds), rejects stale quotes (max 15 seconds), missing quote, large spread, recent gaps and invalid data. No guessed price when data missing. Provider quote can differ from broker execution price. Session gate uses New York time and is not a holiday calendar; live-data checks also apply. LSE rate limits and Render uptime must be verified.

Run tests: `python -m pytest -q analysis_2027/test_engine.py`.
This is not a backtested profitable strategy; test indicator parity and walk-forward performance after costs.

## Deployment / environment variables
Render service must be switched explicitly to analysis-2027 and the start command above. Do not run the legacy scheduler concurrently. Existing LSE_API_KEY and TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID are environment secrets (legacy aliases supported); never commit credentials.
- ANALYSIS_2027_ENABLED=false by default; true enables scanner on first HTTP request (health check).
- ANALYSIS_2027_TELEGRAM=false by default; true enables DEMO notification only.
- ANALYSIS_2027_MA_CONFIRMED=false by default; only true after indicator settings have been verified and demo test is approved.
- ANALYSIS_2027_FAST=10, ANALYSIS_2027_SLOW=20, ANALYSIS_2027_MA_METHOD=EMA, ANALYSIS_2027_MACD_SIGNAL=SMA
- ANALYSIS_2027_POLL_SECONDS=30
- ANALYSIS_2027_DB=/tmp/gold-analysis-2027.sqlite3; use a mounted persistent disk for dedup across redeploys. SQLite claim prevents repeat attempts per bar in a single instance, but an uncertain Telegram result is not retried and may lose an alert.
- /health reports configuration, /signal reports latest result; no route places an order or sends a signal on demand.
- Use one worker and one replica. A sleeping/free service cannot guarantee continuous alert delivery.
- No OpenAI API, no news filter, no live order placement in this preview. No actual Telegram send/deployment verified.
