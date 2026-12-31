"""Bounded OHLC replay; no network, orders or Telegram."""
from collections import Counter
from dataclasses import asdict
import time
import numpy as np
import pandas as pd
from analysis_2027.engine import Config, VERSION, indicators, higher, evaluate_frames, direction_for, bias

MODES=("strict","neutral_h1","m5_only")
WARMUP=1200

def prepare(raw, now):
    f=raw[["datetime","open","high","low","close"]].copy()
    f["datetime"]=pd.to_datetime(f.datetime,utc=True,errors="raise")
    for k in ("open","high","low","close"):
        f[k]=pd.to_numeric(f[k],errors="raise")
    f=f.sort_values("datetime").reset_index(drop=True)
    f=f[f.datetime+pd.Timedelta(minutes=5)<=pd.Timestamp(now)].tail(2400).reset_index(drop=True)
    if len(f)<=WARMUP or f.datetime.duplicated().any() or not (f.datetime==f.datetime.dt.floor("5min")).all():
        raise ValueError("Insufficient or invalid history")
    if not np.isfinite(f[["open","high","low","close"]].to_numpy()).all() or ((f.low<=0)|(f.high<f[["open","close","low"]].max(axis=1))|(f.low>f[["open","close"]].min(axis=1))).any():
        raise ValueError("Invalid historical OHLC")
    return f

def exit_bar(trade,bar,spread,slippage,gap=False):
    d=1 if trade["side"]=="BUY" else -1
    o,h,l=(float(bar[k])-d*spread/2 for k in ("open","high","low"))
    sl,tp=trade["sl"],trade["tp2"]
    if gap:
        # Unknown path during missing/session bars: conservative assumed stop.
        return (min(o,sl) if d==1 else max(o,sl))-d*slippage,"GAP_ASSUMED_STOP"
    if d*(o-sl)<=0:
        return o-d*slippage,"SL_GAP"
    if d*(o-tp)>=0:
        return tp-d*slippage,"TP"
    hit_sl=l<=sl if d==1 else h>=sl
    hit_tp=h>=tp if d==1 else l<=tp
    if hit_sl:
        return sl-d*slippage,"BOTH_SL_FIRST" if hit_tp else "SL"
    if hit_tp:
        return tp-d*slippage,"TP"
    return None

def metrics(trades):
    # Numerical roundoff is not a meaningful profit or loss.
    vals=[0.0 if abs(t["net_r"])<=1e-9 else t["net_r"] for t in trades]
    wins=[x for x in vals if x>0]
    losses=[x for x in vals if x<0]
    equity=peak=dd=0.
    for v in vals:
        equity+=v
        peak=max(peak,equity)
        dd=max(dd,peak-equity)
    return {"trades":len(vals),"wins":len(wins),"losses":len(losses),
            "breakeven":len(vals)-len(wins)-len(losses),
            "win_rate_pct":100*len(wins)/len(vals) if vals else None,
            "net_r":sum(vals),"expectancy_r":sum(vals)/len(vals) if vals else None,
            "profit_factor":sum(wins)/abs(sum(losses)) if losses else None,
            "max_drawdown_r":dd,"net_usd_per_oz":sum(t["net_usd_per_oz"] for t in trades),
            "exit_reasons":dict(Counter(t["exit_reason"] for t in trades)),
            "small_sample":len(vals)<100}

def run_backtest(raw,now,cfg=Config(),spread=.30,slippage=.05,commission=.07,max_hold=48,progress=None,time_limit=180):
    """Next contiguous M5 open; synthetic bid/ask. Costs USD/oz."""
    if not (np.isfinite([spread,slippage,commission]).all() and min(spread,slippage,commission)>=0 and 1<=max_hold<=288):
        raise ValueError("Invalid costs")
    started=time.monotonic()
    if progress: progress("prepare",0,0)
    f=prepare(raw,now)
    h,m,low=[indicators(x,cfg) for x in (higher(f,60,now),higher(f,15,now),f)]
    # Use explicit nanosecond epoch conversion, independent of pandas resolution.
    times=[np.array([t.value for t in x.datetime+pd.Timedelta(minutes=n)],dtype=np.int64) for x,n in ((h,60),(m,15))]
    split=f.datetime.iloc[WARMUP+int((len(f)-WARMUP)*.7)]
    results={}
    cache={}
    total=(len(f)-WARMUP)*len(MODES)
    processed=0
    for mode in MODES:
        if progress: progress(mode,processed,total)
        trades=[]; reasons=Counter(); pos=None; opened_i=None
        def finish(px,reason,stamp):
            d=1 if pos["side"]=="BUY" else -1
            net=d*(px-pos["fill"])-commission
            trades.append({**pos,"exit":float(px),"exit_at":stamp.isoformat(),"exit_reason":reason,
                           "net_usd_per_oz":float(net),"net_r":float(net/pos["risk"])})
        for i in range(WARMUP,len(f)):
            processed+=1
            if time.monotonic()-started>time_limit:
                raise TimeoutError("Replay exceeded cooperative time limit")
            if progress and (processed%25==0 or processed==total): progress(mode,processed,total)
            bar=f.iloc[i]; stamp=bar.datetime
            gap=stamp-f.datetime.iloc[i-1]!=pd.Timedelta(minutes=5)
            if pos is not None:
                hit=exit_bar(pos,bar,spread,slippage,gap)
                if hit:
                    finish(*hit,stamp);pos=None
                elif i-opened_i+1>=max_hold or i==len(f)-1:
                    d=1 if pos["side"]=="BUY" else -1
                    finish(float(bar.close)-d*(spread/2+slippage),"TIME_EXIT" if i-opened_i+1>=max_hold else "END_OF_SAMPLE",stamp+pd.Timedelta(minutes=5))
                    pos=None
                continue
            if gap or not (f.datetime.iloc[i-12:i].diff().dropna()==pd.Timedelta(minutes=5)).all():
                reasons["RECENT_M5_GAP"]+=1;continue
            j,k=[int(np.searchsorted(x,stamp.value,side="right")) for x in times]
            if min(j,k)<100 or stamp-(h.datetime.iloc[j-1]+pd.Timedelta(hours=1))>=pd.Timedelta(hours=1) or stamp-(m.datetime.iloc[k-1]+pd.Timedelta(minutes=15))>=pd.Timedelta(minutes=15):
                reasons["HIGHER_TIMEFRAME_NOT_READY"]+=1;continue
            frames=(h.iloc[:j],m.iloc[:k],low.iloc[:i])
            if not direction_for([bias(x) for x in frames],mode):
                reasons["MTF_NOT_ALIGNED"]+=1;continue
            mid=float(bar.open)
            quote={"bid":mid-spread/2,"ask":mid+spread/2,"timestamp":stamp}
            # All passing modes have the same M5 direction and non-MTF rules.
            # Each mode still maintains its own independent position/exit history.
            if i not in cache:
                cache[i]=evaluate_frames(frames,stamp,cfg,quote,"m5_only",diagnostics=False)
            signal=cache[i]
            if signal["state"]!="PAPER_SIGNAL":
                reasons[signal["reason"]]+=1;continue
            d=1 if signal["side"]=="BUY" else -1
            fill=signal["entry"]+d*slippage
            risk=d*(fill-signal["sl"])
            if risk<=0:
                reasons["INVALID_FILL"]+=1;continue
            pos={"side":signal["side"],"entry_at":stamp.isoformat(),"signal_close_at":signal["closed_at"],
                 "fill":float(fill),"sl":float(signal["sl"]),"tp2":float(signal["tp2"]),"risk":float(risk)}
            opened_i=i
            hit=exit_bar(pos,bar,spread,slippage)
            if hit:
                finish(*hit,stamp);pos=None
            elif i==len(f)-1 or max_hold==1:
                finish(float(bar.close)-d*(spread/2+slippage),"TIME_EXIT" if max_hold==1 else "END_OF_SAMPLE",stamp+pd.Timedelta(minutes=5));pos=None
        train=[t for t in trades if pd.Timestamp(t["entry_at"])<split]
        holdout=[t for t in trades if pd.Timestamp(t["entry_at"])>=split]
        results[mode]={"all":metrics(trades),"first_70pct":metrics(train),"last_30pct":metrics(holdout),
                       "wait_reasons":dict(reasons),"recent_trades":trades[-40:]}
    return {"state":"COMPLETE","version":VERSION,"symbol":"GOLD","source":"LSE historical M5 OHLC",
            "bars":len(f),"warmup_bars":WARMUP,"evaluation_bars":len(f)-WARMUP,
            "first_evaluated_at":f.datetime.iloc[WARMUP].isoformat(),
            "last_bar_closed_at":(f.datetime.iloc[-1]+pd.Timedelta(minutes=5)).isoformat(),
            "split_at":split.isoformat(),"config":asdict(cfg),"processed_steps":processed,
            "elapsed_seconds":round(time.monotonic()-started,2),
            "assumptions":{"spread_usd_per_oz":spread,"slippage_each_side_usd_per_oz":slippage,
                "roundtrip_commission_usd_per_oz":commission,"max_hold_bars":max_hold,
                "entry":"next contiguous bar open; midpoint OHLC; synthetic quote",
                "exit":"fixed SL/TP2, stop first on ambiguity, conservative gap stop, time/end exit",
                "one_position_per_mode":True,"fees_assumed_not_broker_verified":True,
                "live_tick_latency_not_modeled":True,"no_strategy_promotion":True},
            "modes":results,"live_orders_allowed":False,"telegram_sent":False}
