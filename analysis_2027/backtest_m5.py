"""Research-only M5 replay. No higher timeframe data, orders or Telegram."""
from collections import Counter
from dataclasses import asdict
import time
import numpy as np
import pandas as pd
from analysis_2027.engine import Config, VERSION, indicators, pivots
from analysis_2027.backtest import prepare, exit_bar, metrics, WARMUP

STRATEGIES=("trend_pullback","reversal","breakout","sideway")
THRESHOLDS=(70,75,80,85,90)
WEIGHTS={"ma":20,"structure":20,"macd_fast":15,"macd_slow":10,
         "osma":10,"rsi":10,"ac":5,"price_action":10}

def score_checks(checks):
    return sum(w for k,w in WEIGHTS.items() if checks[k])

def trend(a,b,d):
    return d*(a.fast-a.slow)>0 and d*(a.fast-b.fast)>0 and d*(a.slow-b.slow)>0 and d*(a.close-a.slow)>0

def candidates(frame,cfg,modes=STRATEGIES):
    """Only the supplied closed M5 prefix is visible; pivots confirmed before trigger."""
    a,b,c=frame.iloc[-1],frame.iloc[-2],frame.iloc[-3]
    atr=float(a.atr)
    if not np.isfinite(atr) or atr<=0:
        return {},{"all":"ATR_NOT_READY"}
    prior=frame.iloc[-21:-1]
    pull=frame.iloc[-cfg.pullback_bars-1:-1]
    top=float(prior.high.max()); bottom=float(prior.low.min())
    hi,lo=pivots(frame.iloc[-71:-1].reset_index(drop=True))
    flat=abs(b.fast-b.slow)<=.65*atr and abs(b.slow-frame.iloc[-7].slow)<=.45*atr
    diff=frame.macd_fast.tail(4)-frame.signal_fast.tail(4)
    accepted={}; reasons={}
    for mode in modes:
        valid=[]
        for d in (1,-1):
            up=d==1
            structure=len(hi)>=2 and len(lo)>=2 and d*(hi[-1][1]-hi[-2][1])>0 and d*(lo[-1][1]-lo[-2][1])>0
            touched=bool(((pull.low<=pull.fast+.15*atr)&(pull.close>=pull.slow)).any()) if up else bool(((pull.high>=pull.fast-.15*atr)&(pull.close<=pull.slow)).any())
            candle=d*(a.close-a.open)>0
            trigger=candle and (a.close>max(b.high,c.high) if up else a.close<min(b.low,c.low))
            cross=any(d*diff.iloc[i]>0 and d*diff.iloc[i-1]<=0 for i in (-3,-2,-1))
            ma_ok=trend(a,frame.iloc[-4],d)
            stop=float(pull.low.min()-.15*atr if up else pull.high.max()+.15*atr)
            price_ok=trigger
            room=None
            if mode=="trend_pullback":
                gate=ma_ok and touched and trigger
                structure_ok=structure
            elif mode=="reversal":
                old=trend(frame.iloc[-7],frame.iloc[-10],-d)
                level=(hi[-1][1] if hi else None) if up else (lo[-1][1] if lo else None)
                broken=level is not None and d*(a.close-level)>0 and d*(b.close-level)<=0
                gate=old and broken and trigger
                ma_ok=d*(a.close-a.fast)>0 and d*(a.fast-b.fast)>0
                structure_ok=bool(broken)
                stop=float(min(pull.low.min(),a.low)-.15*atr if up else max(pull.high.max(),a.high)+.15*atr)
            elif mode=="breakout":
                broken=a.close>top+.05*atr if up else a.close<bottom-.05*atr
                gate=broken and candle
                structure_ok=bool(broken)
                price_ok=bool(trigger and abs(a.close-a.open)>=.4*atr)
                ma_ok=d*(a.fast-a.slow)>0 and d*(a.close-a.fast)>0
                stop=float(min(a.low,top)-.15*atr if up else max(a.high,bottom)+.15*atr)
            else:
                width=top-bottom
                touch=a.low<=bottom+.3*atr if up else a.high>=top-.3*atr
                reject=candle and (a.close>bottom+.25*atr if up else a.close<top-.25*atr)
                inside=bottom<a.close<top
                gate=flat and 2*atr<=width<=8*atr and touch and reject and inside
                ma_ok=flat
                structure_ok=bool(touch and reject and inside)
                price_ok=bool(reject)
                stop=float(min(a.low,bottom)-.15*atr if up else max(a.high,top)+.15*atr)
                room=top if up else bottom
            if not gate:
                continue
            fast_ok=d*diff.iloc[-1]>0
            slow_ok=d*a.macd_slow>0
            rsi_ok=d*(a.rsi-50)>0
            if mode in ("reversal","sideway"):
                slow_ok=d*(a.macd_slow-b.macd_slow)>0
                rsi_ok=d*(a.rsi-b.rsi)>0 and (b.rsi<=45 if up else b.rsi>=55)
            checks={"ma":bool(ma_ok),"structure":bool(structure_ok),
                    "macd_fast":bool(fast_ok and (cross or d*(diff.iloc[-1]-diff.iloc[-2])>0)),
                    "macd_slow":bool(slow_ok),"osma":bool(d*(a.osma-b.osma)>0 and d*(b.osma-c.osma)>0),
                    "rsi":bool(rsi_ok),"ac":bool(d*(a.ac-b.ac)>0),
                    "price_action":bool(price_ok)}
            # Even a high score cannot override mandatory regime/trigger above.
            valid.append({"strategy":mode,"side":"BUY" if up else "SELL","direction":d,
                          "score":score_checks(checks),"checks":checks,"sl":stop,"atr":atr,
                          "signal_close":float(a.close),"room":room,
                          "barriers":[v for _,v in (hi if up else lo)]})
        if len(valid)==1:
            accepted[mode]=valid[0]
        elif len(valid)>1:
            reasons[mode]="AMBIGUOUS_DIRECTION"
        else:
            reasons[mode]="NO_MANDATORY_SETUP"
    return accepted,reasons

def price_candidate(c,mid,spread,slippage,cfg):
    d=c["direction"]; atr=c["atr"]; sl=c["sl"]
    if spread>cfg.max_spread_atr*atr:
        return None,"SPREAD_TOO_HIGH"
    fill=mid+d*(spread/2+slippage)
    risk=d*(fill-sl)
    if abs(fill-c["signal_close"])>cfg.max_entry_drift_atr*atr or not .5*atr<=risk<=3*atr:
        return None,"ENTRY_DRIFT_OR_STOP_RANGE"
    tp=fill+d*cfg.reward_risk*risk
    barriers=[d*(v-fill) for v in c["barriers"] if d*(v-fill)>0]
    if c["room"] is not None:
        barriers.append(d*(c["room"]-fill))
    if barriers and min(barriers)<cfg.reward_risk*risk:
        return None,"INSUFFICIENT_ROOM_TO_TARGET"
    return {"strategy":c["strategy"],"side":c["side"],"score":c["score"],
            "fill":float(fill),"sl":float(sl),"tp2":float(tp),"risk":float(risk),
            "checks":c["checks"]},None

def report(trades):
    return {**metrics(trades),"buys":sum(t["side"]=="BUY" for t in trades),
            "sells":sum(t["side"]=="SELL" for t in trades)}

def run_m5_backtest(raw,now,cfg=Config(),spread=.30,slippage=.05,commission=.07,
                    max_hold=48,progress=None,time_limit=180):
    if not (np.isfinite([spread,slippage,commission]).all() and min(spread,slippage,commission)>=0 and 1<=max_hold<=288):
        raise ValueError("Invalid costs")
    if not (0<cfg.fast<cfg.slow<=60 and 3<=cfg.pullback_bars<=20 and cfg.reward_risk>=2):
        raise ValueError("Invalid config")
    started=time.monotonic()
    if progress: progress("prepare_m5",0,0)
    f=prepare(raw,now)
    low=indicators(f,cfg)
    count=len(f)-WARMUP
    split=f.datetime.iloc[WARMUP+int(count*.7)]
    total=count*(1+len(STRATEGIES)*len(THRESHOLDS))
    processed=0
    def tick(stage):
        nonlocal processed
        processed+=1
        if time.monotonic()-started>time_limit:
            raise TimeoutError("M5 replay deadline")
        if progress and (processed%25==0 or processed==total):
            progress(stage,processed,total)
    # Generate each setup just once. Only bars before i are passed to candidates.
    cache={}
    gaps=f.datetime.diff().ne(pd.Timedelta(minutes=5)).to_numpy()
    for i in range(WARMUP,len(f)):
        tick("m5_setups")
        if gaps[i-11:i+1].any():
            cache[i]=({}, {k:"RECENT_M5_GAP" for k in STRATEGIES});continue
        setups,reasons=candidates(low.iloc[i-71:i],cfg)
        priced={}
        for mode,c in setups.items():
            p,reason=price_candidate(c,float(f.open.iloc[i]),spread,slippage,cfg)
            if p is not None:
                priced[mode]=p
            else:
                reasons[mode]=reason
        cache[i]=(priced,reasons)
    results={}
    # Independent position and equity for every strategy/threshold; not a portfolio.
    for mode in STRATEGIES:
        results[mode]={}
        for threshold in THRESHOLDS:
            stage=f"{mode}_{threshold}"
            if progress: progress(stage,processed,total)
            trades=[];reasons=Counter();pos=None;opened=0
            def finish(px,reason,stamp):
                d=1 if pos["side"]=="BUY" else -1
                net=d*(px-pos["fill"])-commission
                trades.append({**pos,"exit":float(px),"exit_bar_at":stamp.isoformat(),
                               "exit_reason":reason,"net_usd_per_oz":float(net),"net_r":float(net/pos["risk"])})
            for i in range(WARMUP,len(f)):
                tick(stage)
                bar=f.iloc[i];stamp=bar.datetime
                if pos is not None:
                    hit=exit_bar(pos,bar,spread,slippage,bool(gaps[i]))
                    if hit:
                        finish(*hit,stamp);pos=None
                    elif i-opened+1>=max_hold or i==len(f)-1:
                        d=1 if pos["side"]=="BUY" else -1
                        finish(float(bar.close)-d*(spread/2+slippage),"TIME_EXIT" if i-opened+1>=max_hold else "END_OF_SAMPLE",stamp)
                        pos=None
                    reasons["POSITION_OCCUPIED"]+=1
                    continue
                priced,failed=cache[i]
                p=priced.get(mode)
                if p is None:
                    reasons[failed.get(mode,failed.get("all","NO_MANDATORY_SETUP"))]+=1;continue
                if p["score"]<threshold:
                    reasons["SCORE_BELOW_THRESHOLD"]+=1;continue
                pos={**p,"entry_at":stamp.isoformat(),"signal_close_at":stamp.isoformat()}
                opened=i
                hit=exit_bar(pos,bar,spread,slippage)
                if hit:
                    finish(*hit,stamp);pos=None
                elif max_hold==1 or i==len(f)-1:
                    d=1 if pos["side"]=="BUY" else -1
                    finish(float(bar.close)-d*(spread/2+slippage),"TIME_EXIT" if max_hold==1 else "END_OF_SAMPLE",stamp)
                    pos=None
            train=[t for t in trades if pd.Timestamp(t["entry_at"])<split]
            holdout=[t for t in trades if pd.Timestamp(t["entry_at"])>=split]
            results[mode][str(threshold)]={"all":report(trades),"first_70pct":report(train),
                "last_30pct":report(holdout),"wait_reasons":dict(reasons),"recent_trades":trades[-20:]}
    return {"state":"COMPLETE","version":VERSION,"symbol":"GOLD","timeframe":"M5",
            "higher_timeframes_used":False,"source":"LSE historical M5 OHLC",
            "bars":len(f),"warmup_bars":WARMUP,"evaluation_bars":count,
            "first_evaluated_at":f.datetime.iloc[WARMUP].isoformat(),
            "last_bar_closed_at":(f.datetime.iloc[-1]+pd.Timedelta(minutes=5)).isoformat(),
            "split_at":split.isoformat(),"score_weights":WEIGHTS,"thresholds":list(THRESHOLDS),
            "config":asdict(cfg),"processed_steps":processed,
            "elapsed_seconds":round(time.monotonic()-started,2),
            "assumptions":{"spread_usd_per_oz":spread,"slippage_each_side_usd_per_oz":slippage,
                "roundtrip_commission_usd_per_oz":commission,"max_hold_bars":max_hold,
                "entry":"next contiguous bar open with synthetic spread and adverse slippage",
                "exit":"SL or TP2 from simulated fill, stop first on ambiguity, conservative gap stop, time/end exit",
                "ohlc_treated_as_midpoint":True,"fees_assumed_not_broker_verified":True,
                "one_position_per_variant":True,"variants_independent_not_portfolio":True,
                "split_by_entry_time":True,"exit_time_intrabar_unknown":True,
                "live_tick_latency_not_modeled":True,"no_strategy_promotion":True},
            "strategies":results,"live_orders_allowed":False,"telegram_sent":False}
