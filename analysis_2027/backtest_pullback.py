"""Research-only M5 trend pullback exit-policy comparison; causal OHLC replay."""
from collections import Counter
from dataclasses import asdict, replace
from itertools import product
import time
import numpy as np
import pandas as pd
from analysis_2027.engine import Config, VERSION, indicators
from analysis_2027.backtest import prepare, exit_bar, WARMUP
from analysis_2027.backtest_m5 import candidates, price_candidate, report

SCORES=(85,90,95,100)
TARGETS=(1.,1.5,2.,2.5,3.)
POLICIES=("fixed","break_even","atr_trail","macd_exit","osma_exit")

def session(stamp):
    """Exclusive entry buckets based on local business hours; NY/London DST aware."""
    london=stamp.tz_convert("Europe/London").hour
    ny=stamp.tz_convert("America/New_York").hour
    tokyo=stamp.tz_convert("Asia/Tokyo").hour
    l=8<=london<17
    n=8<=ny<17
    if l and n:return "london_ny_overlap"
    if n:return "new_york"
    if l:return "london"
    if 9<=tokyo<18:return "asia"
    return "other"

def update_stop(pos,closed,policy,spread,slippage,commission):
    """Use only completed bar to update stop effective NEXT bar; never loosen."""
    d=1 if pos["side"]=="BUY" else -1
    executable=float(closed["close"])-d*spread/2
    if d*(executable-pos["fill"])<pos["risk"]:
        return
    if policy=="break_even":
        proposal=pos["fill"]+d*(slippage+commission)
    elif policy=="atr_trail":
        atr=float(closed["atr"])
        if not np.isfinite(atr) or atr<=0:return
        proposal=executable-d*1.5*atr
    else:
        return
    pos["sl"]=float(max(pos["sl"],proposal) if d==1 else min(pos["sl"],proposal))

def momentum_exit(pos,prev,older,policy):
    """Confirmed prior-bar sign crossing; exit next open, never retrospectively."""
    d=1 if pos["side"]=="BUY" else -1
    if policy=="macd_exit":
        a=prev["macd_fast"]-prev["signal_fast"]
        b=older["macd_fast"]-older["signal_fast"]
    elif policy=="osma_exit":
        a,b=prev["osma"],older["osma"]
    else:return False
    return d*a<0 and d*b>=0

def run_pullback(raw,now,cfg=Config(),spread=.30,slippage=.05,commission=.07,
                 max_hold=48,progress=None,time_limit=180):
    if not (np.isfinite([spread,slippage,commission]).all() and min(spread,slippage,commission)>=0 and 1<=max_hold<=288):
        raise ValueError("Invalid costs")
    if not (0<cfg.fast<cfg.slow<=60 and 3<=cfg.pullback_bars<=20):
        raise ValueError("Invalid config")
    started=time.monotonic()
    if progress:progress("prepare",0,0)
    f=prepare(raw,now)
    low=indicators(f,cfg)
    bars=low.to_dict("records")
    count=len(f)-WARMUP
    split=f.datetime.iloc[WARMUP+int(count*.7)]
    variants=list(product(SCORES,TARGETS,POLICIES))
    total=count*(1+len(variants))
    processed=0
    def tick(stage,amount=1):
        nonlocal processed
        before=processed
        processed+=amount
        if time.monotonic()-started>time_limit:
            raise TimeoutError("Pullback replay deadline")
        if progress and (before//250!=processed//250 or processed==total):
            progress(stage,processed,total)
    gaps=f.datetime.diff().ne(pd.Timedelta(minutes=5)).to_numpy()
    priced={}
    failures=Counter()
    for i in range(WARMUP,len(f)):
        tick("pullback_setups")
        if gaps[i-11:i+1].any():
            failures["RECENT_M5_GAP"]+=1;continue
        setups,reasons=candidates(low.iloc[i-71:i],cfg,modes=("trend_pullback",))
        c=setups.get("trend_pullback")
        if c is None:
            failures[reasons.get("trend_pullback",reasons.get("all","NO_MANDATORY_SETUP"))]+=1
            continue
        for rr in TARGETS:
            p,reason=price_candidate(c,float(bars[i]["open"]),spread,slippage,replace(cfg,reward_risk=rr))
            if p is not None:
                priced[i,rr]=p
            else:
                failures[f"{rr:g}R_{reason}"]+=1
    results=[]
    for threshold,rr,policy in variants:
        stage=f"{threshold}_{rr:g}R_{policy}"
        if progress:progress(stage,processed,total)
        trades=[]; pos=None; opened=0
        def finish(px,reason,stamp):
            d=1 if pos["side"]=="BUY" else -1
            net=d*(px-pos["fill"])-commission
            trades.append({**pos,"exit":float(px),"exit_bar_at":stamp.isoformat(),"exit_reason":reason,
                           "net_usd_per_oz":float(net),"net_r":float(net/pos["risk"])})
        for i in range(WARMUP,len(bars)):
            tick(stage)
            bar=bars[i];stamp=bar["datetime"]
            if pos is not None:
                # Gap takes priority; for a contiguous bar, first resolve any
                # already-crossed stop/target at open before momentum exit.
                opening={**bar,"high":bar["open"],"low":bar["open"]}
                hit=exit_bar(pos,opening,spread,slippage,bool(gaps[i]))
                if hit:
                    finish(*hit,stamp);pos=None
                elif momentum_exit(pos,bars[i-1],bars[i-2],policy):
                    d=1 if pos["side"]=="BUY" else -1
                    finish(float(bar["open"])-d*(spread/2+slippage),policy.upper(),stamp);pos=None
                else:
                    hit=exit_bar(pos,bar,spread,slippage)
                    if hit:
                        finish(*hit,stamp);pos=None
                    elif i-opened+1>=max_hold or i==len(bars)-1:
                        d=1 if pos["side"]=="BUY" else -1
                        finish(float(bar["close"])-d*(spread/2+slippage),"TIME_EXIT" if i-opened+1>=max_hold else "END_OF_SAMPLE",stamp)
                        pos=None
                    else:
                        update_stop(pos,bar,policy,spread,slippage,commission)
                continue
            p=priced.get((i,rr))
            if p is None or p["score"]<threshold:continue
            pos={**p,"initial_sl":p["sl"],"entry_at":stamp.isoformat(),"session":session(stamp)}
            opened=i
            hit=exit_bar(pos,bar,spread,slippage)
            if hit:
                finish(*hit,stamp);pos=None
            elif max_hold==1 or i==len(bars)-1:
                d=1 if pos["side"]=="BUY" else -1
                finish(float(bar["close"])-d*(spread/2+slippage),"TIME_EXIT" if max_hold==1 else "END_OF_SAMPLE",stamp);pos=None
            else:
                update_stop(pos,bar,policy,spread,slippage,commission)
        train=[t for t in trades if pd.Timestamp(t["entry_at"])<split]
        holdout=[t for t in trades if pd.Timestamp(t["entry_at"])>=split]
        results.append({"score":threshold,"target_r":rr,"exit_policy":policy,
             "all":report(trades),"first_70pct":report(train),"last_30pct":report(holdout),
             "sessions":{s:report([t for t in trades if t["session"]==s]) for s in
                ("asia","london","new_york","london_ny_overlap","other")}})
    # No winning configuration selected by the holdout. Rank training only
    # for exploration; compact output retains all 100 rows.
    ranked=sorted((r for r in results if r["first_70pct"]["trades"]>0),
                  key=lambda r:r["first_70pct"]["net_r"],reverse=True)
    return {"state":"COMPLETE","version":VERSION,"symbol":"GOLD","timeframe":"M5",
        "strategy":"trend_pullback","higher_timeframes_used":False,
        "source":"LSE historical M5 OHLC","bars":len(f),"warmup_bars":WARMUP,"evaluation_bars":count,
        "first_evaluated_at":f.datetime.iloc[WARMUP].isoformat(),
        "last_bar_closed_at":(f.datetime.iloc[-1]+pd.Timedelta(minutes=5)).isoformat(),
        "split_at":split.isoformat(),"config":asdict(cfg),"variant_count":len(variants),
        "processed_steps":processed,"elapsed_seconds":round(time.monotonic()-started,2),
        "setup_failures":dict(failures),"variants":results,
        "training_ranked_top5":[{k:r[k] for k in ("score","target_r","exit_policy","all","first_70pct","last_30pct")} for r in ranked[:5]],
        "assumptions":{"spread_usd_per_oz":spread,"slippage_each_side_usd_per_oz":slippage,
            "roundtrip_commission_usd_per_oz":commission,"max_hold_bars":max_hold,
            "entry":"next contiguous M5 open, synthetic bid/ask; same 2027.7 setup",
            "target":"each variant applies its own target-room filter and target from simulated fill",
            "break_even":"after closed executable price reaches 1R, stop moves to entry plus modeled exit costs, next bar only",
            "atr_trail":"after closed executable price reaches 1R, tighten stop to close-side price minus/plus 1.5 ATR, next bar only",
            "momentum":"MACD fast main/signal or OsMA zero crossing against position; next open exit",
            "gap_and_ambiguity":"conservative gap stop and stop-first on same-bar ambiguity",
            "session":"exclusive Tokyo/London/New York local business-hour buckets; overlap separate",
            "fees_assumed_not_broker_verified":True,"ohlc_treated_as_midpoint":True,
            "one_position_per_variant":True,"split_by_entry_time":True,"variants_independent_not_portfolio":True,
            "training_rank_exploratory_only":True,"holdout_not_independent_after_prior_experiments":True,
            "no_strategy_promotion":True},"live_orders_allowed":False,"telegram_sent":False}
