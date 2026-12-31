"""Separate 2027 Render entrypoint; legacy schedulers are not imported."""
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import pandas as pd
import requests
from flask import Flask, jsonify
from analysis_2027.engine import Config, VERSION, analyze, indicator_profile
from analysis_2027.backtest import run_backtest
from mt5_data import LSEMarketData

app=Flask(__name__)
lock=threading.Lock()
started=False
status={"state":"NOT_STARTED","version":VERSION}
backtest_status={"state":"WAITING_FOR_HISTORY","version":VERSION}
backtest_running=False
backtest_next=0.0
DB=os.getenv("ANALYSIS_2027_DB","/tmp/gold-analysis-2027.sqlite3")

def enabled(name):
    return os.getenv(name,"false").lower()=="true"

def settings():
    return Config(fast=int(os.getenv("ANALYSIS_2027_FAST","14")),
        slow=int(os.getenv("ANALYSIS_2027_SLOW","30")),
        ma_method=os.getenv("ANALYSIS_2027_MA_METHOD","SMA").upper(),
        signal_method=os.getenv("ANALYSIS_2027_MACD_SIGNAL","SMA").upper())

def publish(value):
    global status
    with lock:
        status={**value,"updated_at":datetime.now(timezone.utc).isoformat()}

def market_open(now):
    n=now.astimezone(ZoneInfo("America/New_York"))
    m=n.hour*60+n.minute
    if n.weekday()==5: return False
    if n.weekday()==6: return m>=1080
    if n.weekday()==4: return m<1020
    return not 1020<=m<1080

def claim(slot):
    # Atomic at-most-once reservation, including uncertain HTTP failures.
    # Mount a durable disk for deduplication across redeploys.
    with sqlite3.connect(DB,timeout=10) as db:
        db.execute("CREATE TABLE IF NOT EXISTS alerts (slot TEXT PRIMARY KEY)")
        return db.execute("INSERT OR IGNORE INTO alerts(slot) VALUES (?)",(slot,)).rowcount==1

def send(signal):
    if not enabled("ANALYSIS_2027_TELEGRAM"):
        return "DISABLED"
    # MA settings confirmed from screenshots; demo delivery still requires explicit opt-in.
    if not enabled("ANALYSIS_2027_MA_CONFIRMED"):
        return "MA_SETTINGS_NOT_CONFIRMED"
    token=os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("BOT_TOKEN")
    chat=os.getenv("TELEGRAM_CHAT_ID") or os.getenv("CHAT_ID")
    if not token or not chat:
        return "TELEGRAM_NOT_CONFIGURED"
    if not claim(signal["closed_at"]):
        return "ALREADY_CLAIMED"
    t=pd.Timestamp(signal["closed_at"]).tz_convert("Asia/Bangkok")
    q=pd.Timestamp(signal["quote_at"]).tz_convert("Asia/Bangkok")
    emoji="🟢" if signal["side"]=="BUY" else "🔴"
    message=(f"{emoji} GOLD M5 • {signal['side']} | 2027 DEMO\n"
        f"แท่งปิด: {t:%d/%m/%Y %H:%M} น.\n"
        f"เวลาอ้างอิง Bid/Ask: {q:%H:%M:%S} น.\n"
        f"Entry: {signal['entry']:.2f}\nSL: {signal['sl']:.2f}\n"
        f"TP1 (1R): {signal['tp1']:.2f}\nTP2 (2R): {signal['tp2']:.2f}\nTP3 (3R): {signal['tp3']:.2f}\n"
        f"RSI: {signal['rsi']:.2f} | Spread: {signal['spread']:.2f}\n"
        "H1/M15/M5 ตรงกัน • โครงสร้าง + Pullback + MACD + OsMA + RSI + AC ผ่าน\n"
        "สัญญาณทดสอบเท่านั้น ไม่ใช่ผลที่รับประกัน ตรวจราคาโบรกเกอร์และความเสี่ยงก่อนตัดสินใจ")
    try:
        response=requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id":chat,"text":message},timeout=10)
        return "SENT" if response.ok and response.json().get("ok") else "FAILED_OR_UNCERTAIN"
    except Exception:
        # Do not print request URL/token; do not retry ambiguous deliveries.
        return "FAILED_OR_UNCERTAIN"

def maybe_backtest(raw,now,cfg):
    global backtest_running,backtest_next,backtest_status
    with lock:
        if backtest_running or time.monotonic()<backtest_next:
            return
        backtest_running=True
        started_at=datetime.now(timezone.utc).isoformat()
        start_clock=time.monotonic()
        backtest_status={"state":"RUNNING","version":VERSION,"stage":"prepare","processed":0,
                         "total":None,"progress_pct":0,"started_at":started_at,"updated_at":started_at}
    def progress(stage,processed,total):
        with lock:
            backtest_status.update(stage=stage,processed=processed,total=total or None,
                progress_pct=round(100*processed/total,2) if total else 0,
                elapsed_seconds=round(time.monotonic()-start_clock,2),
                updated_at=datetime.now(timezone.utc).isoformat())
    def work():
        global backtest_running,backtest_next,backtest_status
        try:
            result=run_backtest(raw,now,cfg,progress=progress,time_limit=180)
            delay=21600
        except Exception as exc:
            with lock:
                last_progress=dict(backtest_status)
            result={**last_progress,"state":"ERROR","version":VERSION,"error_type":type(exc).__name__,
                    "reason":"BACKTEST_TIMEOUT" if isinstance(exc,TimeoutError) else "BACKTEST_FAILED"}
            delay=600
        with lock:
            backtest_status={**result,"started_at":started_at,"updated_at":datetime.now(timezone.utc).isoformat(),
                             "elapsed_seconds":round(time.monotonic()-start_clock,2)}
            backtest_running=False
            backtest_next=time.monotonic()+delay
    threading.Thread(target=work,daemon=True,name="analysis-2027-backtest").start()

def run():
    provider=None
    next_attempt=0.0
    while True:
        stage="SESSION_CHECK"
        try:
            now=datetime.now(timezone.utc)
            if not market_open(now):
                publish({"state":"MARKET_CLOSED","version":VERSION})
            elif time.monotonic()>=next_attempt:
                next_attempt=time.monotonic()+max(15,int(os.getenv("ANALYSIS_2027_POLL_SECONDS","30")))
                stage="LSE_INITIALIZATION"
                if provider is None:
                    provider=LSEMarketData()
                symbol=provider.market_symbol("GOLD")
                # REST-only OHLC: never use synthetic WebSocket forming candles.
                stage="LSE_REST_FETCH"
                payload=provider._request("/candles",{"symbol":symbol,"timeframe":"5m","limit":2400,"order":"desc"})
                stage="LSE_CANDLE_NORMALIZATION"
                raw=provider._normalize_candles(payload)
                stage="LIVE_QUOTE"
                tick=provider._live.latest(symbol)
                quote=None
                if tick and tick.get("timestamp") is not None:
                    ts=tick["timestamp"]
                    if isinstance(ts,(int,float)):
                        ts=pd.to_datetime(ts,unit="ms" if abs(ts)>1e11 else "s",utc=True)
                    quote={"bid":tick.get("bid"),"ask":tick.get("ask"),"timestamp":ts}
                stage="CONFIGURATION"
                cfg=settings()
                maybe_backtest(raw.copy(),datetime.now(timezone.utc),cfg)
                stage="ANALYSIS"
                decision=analyze(raw,datetime.now(timezone.utc),cfg,quote)
                decision["provider"]="LSE"
                decision["raw_candle_count"]=len(raw)
                if decision["state"]=="PAPER_SIGNAL":
                    stage="TELEGRAM"
                    decision["telegram"]=send(decision)
                publish(decision)
        except Exception as exc:
            publish({"state":"WAIT","reason":"DATA_OR_CONFIGURATION_ERROR","stage":stage,"error_type":type(exc).__name__,"version":VERSION})
            next_attempt=time.monotonic()+60
        time.sleep(5)

@app.before_request
def start():
    global started
    if not enabled("ANALYSIS_2027_ENABLED"):
        return
    with lock:
        if not started:
            started=True
            threading.Thread(target=run,daemon=True,name="analysis-2027").start()

@app.get("/health")
def health():
    cfg=settings()
    return jsonify(service="gold-m5-bot",version=VERSION,enabled=enabled("ANALYSIS_2027_ENABLED"),live_orders_allowed=False,telegram_enabled=enabled("ANALYSIS_2027_TELEGRAM"),ma_confirmed_gate=enabled("ANALYSIS_2027_MA_CONFIRMED"),ma={"fast":cfg.fast,"slow":cfg.slow,"method":cfg.ma_method,"applied_to":"Close","shift":0},macd_signal_method=cfg.signal_method,indicators=indicator_profile(cfg))

@app.get("/")
@app.get("/signal")
def signal():
    with lock:
        snapshot=dict(status)
    return jsonify(**snapshot,live_orders_allowed=False) if "live_orders_allowed" not in snapshot else jsonify(snapshot)


@app.get("/backtest")
def backtest():
    with lock:
        result=dict(backtest_status)
    if result.get("state")=="RUNNING" and result.get("updated_at"):
        age=(datetime.now(timezone.utc)-datetime.fromisoformat(result["updated_at"])).total_seconds()
        result["heartbeat_age_seconds"]=round(age,2)
        if age>180:
            result["state"]="STALLED"
            result["reason"]="NO_PROGRESS_HEARTBEAT"
    return jsonify(result)
