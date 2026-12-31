"""Profit opportunity research only; independent M5 replay, no live promotion."""
from collections import Counter
from dataclasses import replace
from itertools import product
import time
import numpy as np
import pandas as pd
from analysis_2027.engine import Config, VERSION, indicators
from analysis_2027.backtest import prepare, exit_bar, WARMUP
from analysis_2027.backtest_m5 import STRATEGIES, candidates, price_candidate, report

SCORES=(70,80,90)
TARGETS=(2.,3.)
ROOM_MODES=("strict","pivot_advisory")

def opportunity_price(c,mid,spread,slippage,cfg,room_mode):
    """Relax historical pivot veto only; never relax risk, spread or range boundary."""
    if room_mode not in ROOM_MODES:
        raise ValueError("Unknown room mode")
    p,reason=price_candidate(c,mid,spread,slippage,cfg)
    if p is not None:
        return {**p,"pivot_veto_overridden":False},None
    if room_mode!="pivot_advisory" or reason!="INSUFFICIENT_ROOM_TO_TARGET" or c["room"] is not None:
        return None,reason
    p,reason=price_candidate({**c,"barriers":[]},mid,spread,slippage,cfg)
    return ({**p,"pivot_veto_overridden":True},None) if p is not None else (None,reason)

def observe_survived_bar(pos,bar,spread,slippage,commission):
    """Observe full bars only when no stop/target was hit; exclude unknown exit-bar path."""
    d=1 if pos["side"]=="BUY" else -1
    favorable=float(bar["high"] if d==1 else bar["low"])
    adverse=float(bar["low"] if d==1 else bar["high"])
    def r(px):
        return (d*(px-pos["fill"])-spread/2-slippage-commission)/pos["risk"]
    pos["mfe_r"]=max(pos["mfe_r"],r(favorable),0.)
    pos["mae_r"]=max(pos["mae_r"],-r(adverse),0.)
    pos["observed_bars"]+=1

def opportunity_report(trades):
    out=report(trades)
    wins=[t["net_r"] for t in trades if t["net_r"]>1e-9]
    losses=[-t["net_r"] for t in trades if t["net_r"]< -1e-9]
    observed=[t for t in trades if t["observed_bars"]>0]
    avg_win=sum(wins)/len(wins) if wins else None
    avg_loss=sum(losses)/len(losses) if losses else None
    return {**out,"avg_win_r":avg_win,"avg_loss_r":avg_loss,
        "payoff_ratio":avg_win/avg_loss if avg_win is not None and avg_loss else None,
        "trades_with_observed_excursion":len(observed),
        "mean_survived_bar_mfe_r":sum(t["mfe_r"] for t in observed)/len(observed) if observed else None,
        "mean_survived_bar_mae_r":sum(t["mae_r"] for t in observed)/len(observed) if observed else None,
        "pivot_override_trades":sum(t["pivot_veto_overridden"] for t in trades),
        "pivot_override_net_r":sum(t["net_r"] for t in trades if t["pivot_veto_overridden"])}

def run_opportunity(raw,now,cfg=Config(),spread=.30,slippage=.05,commission=.07,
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
    variants=[(s,t,r,m) for s,t,r,m in product(STRATEGIES,SCORES,TARGETS,ROOM_MODES)
              if s!="sideway" or m=="strict"]
    total=count*(1+len(variants))
    processed=0
    def tick(stage):
        nonlocal processed
        processed+=1
        if time.monotonic()-started>time_limit:
            raise TimeoutError("Opportunity replay deadline")
        if progress and (processed%250==0 or processed==total):
            progress(stage,processed,total)
    gaps=f.datetime.diff().ne(pd.Timedelta(minutes=5)).to_numpy()
    priced={}
    failures={s:Counter() for s in STRATEGIES}
    setup_counts=Counter()
    for i in range(WARMUP,len(f)):
        tick("opportunity_setups")
        if gaps[i-11:i+1].any():
            for s in STRATEGIES:failures[s]["RECENT_M5_GAP"]+=1
            continue
        setups,reasons=candidates(low.iloc[i-71:i],cfg)
        for s in STRATEGIES:
            c=setups.get(s)
            if c is None:
                failures[s][reasons.get(s,reasons.get("all","NO_MANDATORY_SETUP"))]+=1
                continue
            setup_counts[s]+=1
            for rr in TARGETS:
                for mode in ROOM_MODES if s!="sideway" else ("strict",):
                    p,reason=opportunity_price(c,float(bars[i]["open"]),spread,slippage,replace(cfg,reward_risk=rr),mode)
                    if p is not None:priced[i,s,rr,mode]=p
                    else:failures[s][f"{rr:g}R_{mode}_{reason}"]+=1
    results=[]
    for s,threshold,rr,mode in variants:
        stage=f"{s}_{threshold}_{rr:g}R_{mode}"
        if progress:progress(stage,processed,total)
        trades=[];pos=None;opened=0;eligible=0;occupied=0
        def finish(px,reason,stamp):
            d=1 if pos["side"]=="BUY" else -1
            net=d*(px-pos["fill"])-commission
            trades.append({**pos,"exit_reason":reason,"exit_bar_at":stamp.isoformat(),
                "net_r":float(net/pos["risk"]),"net_usd_per_oz":float(net)})
        for i in range(WARMUP,len(bars)):
            tick(stage)
            bar=bars[i];stamp=bar["datetime"]
            p=priced.get((i,s,rr,mode))
            qualifies=p is not None and p["score"]>=threshold
            eligible+=int(qualifies)
            if pos is not None:
                occupied+=int(qualifies)
                hit=exit_bar(pos,bar,spread,slippage,bool(gaps[i]))
                if hit:
                    finish(*hit,stamp);pos=None
                else:
                    observe_survived_bar(pos,bar,spread,slippage,commission)
                    if i-opened+1>=max_hold or i==len(bars)-1:
                        d=1 if pos["side"]=="BUY" else -1
                        finish(float(bar["close"])-d*(spread/2+slippage),"TIME_EXIT" if i-opened+1>=max_hold else "END_OF_SAMPLE",stamp)
                        pos=None
                continue
            if not qualifies:continue
            pos={**p,"entry_at":stamp.isoformat(),"mfe_r":0.,"mae_r":0.,"observed_bars":0}
            opened=i
            hit=exit_bar(pos,bar,spread,slippage)
            if hit:
                finish(*hit,stamp);pos=None
            else:
                observe_survived_bar(pos,bar,spread,slippage,commission)
                if max_hold==1 or i==len(bars)-1:
                    d=1 if pos["side"]=="BUY" else -1
                    finish(float(bar["close"])-d*(spread/2+slippage),"TIME_EXIT" if max_hold==1 else "END_OF_SAMPLE",stamp)
                    pos=None
        train=[t for t in trades if pd.Timestamp(t["entry_at"])<split]
        holdout=[t for t in trades if pd.Timestamp(t["entry_at"])>=split]
        results.append({"strategy":s,"score":threshold,"target_r":rr,"room_mode":mode,
            "eligible_setups":eligible,"occupied_setups":occupied,"all":opportunity_report(trades),
            "first_70pct":opportunity_report(train),"last_30pct":opportunity_report(holdout)})
    ranked=sorted((r for r in results if r["first_70pct"]["trades"]),
                  key=lambda r:(r["first_70pct"]["net_r"],r["first_70pct"]["expectancy_r"]),reverse=True)
    return {"state":"COMPLETE","version":VERSION,"symbol":"GOLD","timeframe":"M5",
        "objective":"net_r_and_expectancy_not_win_rate","higher_timeframes_used":False,
        "source":"LSE historical M5 OHLC","bars":len(f),"evaluation_bars":count,"warmup_bars":WARMUP,
        "first_evaluated_at":f.datetime.iloc[WARMUP].isoformat(),
        "last_bar_closed_at":(f.datetime.iloc[-1]+pd.Timedelta(minutes=5)).isoformat(),
        "split_at":split.isoformat(),"variant_count":len(variants),"processed_steps":processed,
        "elapsed_seconds":round(time.monotonic()-started,2),"mandatory_setup_counts":dict(setup_counts),
        "setup_failures_by_strategy":{s:dict(v) for s,v in failures.items()},
        "training_ranked_top5":ranked[:5],"variants":results,
        "assumptions":{"spread_usd_per_oz":spread,"slippage_each_side_usd_per_oz":slippage,
            "roundtrip_commission_usd_per_oz":commission,"max_hold_bars":max_hold,
            "entry":"next contiguous M5 open, synthetic bid/ask",
            "exit":"fixed structural SL/2R or 3R TP; conservative gap and stop-first",
            "pivot_advisory":"historical pivot veto only removed; explicit range boundary and risk checks retained",
            "excursion":"net-cost-adjusted MFE/MAE lower-bound observation of survived full bars; intrabar exit bars excluded",
            "training_rank_exploratory_only":True,"holdout_not_independent_after_prior_experiments":True,
            "fees_assumed_not_broker_verified":True,"one_position_per_variant":True,
            "variants_independent_not_portfolio":True,"no_strategy_promotion":True},
        "live_orders_allowed":False,"telegram_sent":False}
